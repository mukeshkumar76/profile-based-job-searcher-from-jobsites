"""Anti-ghost-job engine.

Implements the five ghost-job detection rules:
1. Posted/updated within the last ~2 weeks (``MAX_JOB_AGE_DAYS`` = 14).
2. Confirmed live on the company's own careers page (ATS cross-check).
3. Named recruiter / hiring manager / clear team context.
4. Specific, coherent requirements (not a 3-in-1 wish list).
5. Salary range and clear next steps stated.

Jobs are partitioned into ``clean`` and ``ghost`` lists with structured reasons.
"""

from __future__ import annotations

import logging
import re
from typing import Callable, List, Optional, Tuple

from config import (
    AGENCY_FILTER_ALL_PLATFORMS,
    AGENCY_FILTER_PLATFORMS,
    AGENCY_KEYWORDS,
    EVERGREEN_KEYWORDS,
    GHOST_CONTENT_MISSING_THRESHOLD,
    GHOST_UNKNOWN_DATE_DEFAULT_DAYS,
    MIN_REQUIREMENT_BULLETS,
    NEXT_STEPS_KEYWORDS,
    RECRUITER_CONTEXT_KEYWORDS,
    RECRUITER_EMAIL_PATTERN,
    SALARY_PATTERNS,
    VAGUE_REQUIREMENT_KEYWORDS,
    AppConfig,
)
from core.ats_verifier import ATSVerifier
from core.models import GhostFlag, JobPosting

logger = logging.getLogger(__name__)


class GhostJobFilter:
    """Partitions scraped jobs into verified and likely-ghost buckets."""

    def __init__(self, config: AppConfig, ats_verifier: ATSVerifier | None = None) -> None:
        self.config = config
        self._ats = ats_verifier or ATSVerifier()

    def filter(
        self,
        jobs: List[JobPosting],
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Tuple[List[JobPosting], List[JobPosting]]:
        """Return ``(clean_jobs, ghost_jobs)`` with flags populated.

        ``progress_cb(processed, total)`` is invoked after each job is evaluated
        so the UI can show live progress (essential during the slow ATS
        cross-check phase) instead of appearing frozen.
        """
        clean: List[JobPosting] = []
        ghost: List[JobPosting] = []
        total = len(jobs)

        for idx, job in enumerate(jobs, start=1):
            flags = self._evaluate(job)
            if flags:
                job.raw_metadata["ghost_reasons"] = [f.reason for f in flags]
                ghost.append(job)
                logger.info(
                    "Ghost flag: '%s' @ %s — reasons: %s",
                    job.title,
                    job.company,
                    ", ".join(f.reason for f in flags),
                )
            else:
                clean.append(job)
                logger.debug(
                    "Clean: '%s' @ %s (platform=%s, age=%s, ats=%s)",
                    job.title,
                    job.company,
                    job.platform,
                    job.age_days,
                    job.ats_verified,
                )
            if progress_cb is not None:
                progress_cb(idx, total)

        logger.info(
            "Ghost filter: %d clean, %d ghost (of %d)", len(clean), len(ghost), total
        )
        return clean, ghost

    def evaluate(self, job: JobPosting) -> List[GhostFlag]:
        """Return the ghost-job warning signs for a single job (empty if none)."""
        return self._evaluate(job)

    # ------------------------------------------------------------------
    def _evaluate(self, job: JobPosting) -> List[GhostFlag]:
        flags: List[GhostFlag] = []

        # 1) Evergreen keyword scan (description + metadata).
        if self._is_evergreen(job):
            flags.append(
                GhostFlag(
                    reason="Evergreen / permanently reposted",
                    detail="Listing text indicates an evergreen requisition.",
                )
            )

        # 2) Age filter.
        age = job.age_days
        if age is None:
            # Date could not be parsed — use a conservative default so the
            # age filter still applies instead of silently skipping it.
            age = self.config.ghost_unknown_date_default_days
            logger.debug(
                "Ghost filter: '%s' has unparseable date; assuming %d days old.",
                job.title,
                age,
            )
        # A job live on the employer's own ATS is a real open requisition, so
        # only a much older one is treated as stale.
        employer_verified = job.source_type == "employer" and job.ats_verified is True
        max_age = (
            self.config.verified_max_job_age_days
            if employer_verified
            else self.config.max_job_age_days
        )
        # Strictly greater-than: matches the "Older than N days" label and lets
        # unknown-date jobs (assumed to be exactly the default age) through.
        if age > max_age:
            flags.append(
                GhostFlag(
                    reason=f"Older than {max_age} days",
                    detail=f"Posted ~{age} days ago.",
                )
            )

        # 3) Agency filter.
        # Apply to all platforms when AGENCY_FILTER_ALL_PLATFORMS is True,
        # otherwise only to the platforms listed in AGENCY_FILTER_PLATFORMS.
        apply_agency = (
            self.config.agency_filter_all_platforms
            or job.platform in AGENCY_FILTER_PLATFORMS
        )
        if apply_agency and self._is_agency(job):
            flags.append(
                GhostFlag(
                    reason="Posted by recruitment agency (not direct employer)",
                    detail=job.agency_name or job.company,
                )
            )

        # 4) ATS cross-check (only when enabled and no prior hard ghost signal).
        if self.config.enable_ats_cross_check and job.ats_verified is None:
            ats_result = self._ats.verify(job)
            job.ats_verified = ats_result
            if ats_result is False:
                flags.append(
                    GhostFlag(
                        reason="Not found on corporate careers page",
                        detail="Employer ATS page reachable but role absent.",
                    )
                )
            elif ats_result is True:
                job.ats_note = "Verified on corporate careers page."

        # 5-7) Content-quality signals: recruiter / team context, requirement
        # specificity, and salary & next steps. These are deliberately treated
        # as *soft* signals rather than hard flags. Legitimate listings often
        # omit a named recruiter or an explicit salary band (salary is usually
        # shown in a side panel the scraper cannot read), and scraped
        # descriptions are frequently truncated. Failing any ONE or even TWO of
        # these checks is NOT conclusive evidence of a ghost job - only a
        # listing with a substantive description that fails the configured
        # threshold of content checks is demonstrably content-free and worthy
        # of a ghost flag.
        # (The age / evergreen / agency / ATS rules above remain the hard,
        # independently-sufficient ghost signals.)
        # Skipped for employer-verified jobs (hard proof beats heuristics) and
        # for API snippets, which are truncated by design.
        judge_content = not employer_verified and not job.raw_metadata.get(
            "description_is_snippet"
        )
        if judge_content and self._has_substantive_description(job):
            missing_content = 0
            if not self._has_recruiter_context(job):
                missing_content += 1
            if not self._has_specific_requirements(job):
                missing_content += 1
            if not self._has_salary_and_next_steps(job):
                missing_content += 1
            if missing_content >= self.config.ghost_content_missing_threshold:
                flags.append(GhostFlag(
                    reason="Thin / low-quality job description",
                    detail=(
                        f"Description failed {missing_content} of 3 content checks "
                        f"(recruiter context, specific requirements, salary & next steps). "
                        f"Threshold: {self.config.ghost_content_missing_threshold}."
                    ),
                ))

        return flags

    # ------------------------------------------------------------------
    @staticmethod
    def _has_substantive_description(job: JobPosting) -> bool:
        """Whether a description is long enough to judge content quality.

        Scrapers frequently capture only the job title (when the description
        selector changed or the detail page is blocked). Judging recruiter
        context / requirements / salary against a title-only string would flag
        every listing as a ghost, so the content heuristics are skipped for
        such data-quality shortfalls and the listing is judged purely on the
        hard signals (age, evergreen, agency, ATS).
        """
        desc = (job.description or "").strip()
        if len(desc) < 80:
            return False
        return desc.lower() != (job.title or "").strip().lower()

    @staticmethod
    def _is_evergreen(job: JobPosting) -> bool:
        haystack = f"{job.title} {job.description} {job.raw_metadata.get('posted_text', '')}".lower()
        return any(kw in haystack for kw in EVERGREEN_KEYWORDS)

    @staticmethod
    def _is_agency(job: JobPosting) -> bool:
        """Check if the job was posted by a recruitment agency.

        Uses the comprehensive ``AGENCY_KEYWORDS`` list from config (which
        includes major staffing firms like Adecco, Randstad, Kelly Services,
        Teksystems, Allegis, etc.) instead of a small hardcoded subset.
        """
        if job.is_agency:
            return True
        company = (job.company or "").lower()
        if not company:
            return False
        return any(kw in company for kw in AGENCY_KEYWORDS)

    # ------------------------------------------------------------------
    @staticmethod
    def _has_salary_and_next_steps(job: JobPosting) -> bool:
        """Check that a salary range and clear next steps are stated."""
        description = job.description or ""
        if not description:
            return False
        lowered = description.lower()
        has_salary = bool(job.salary) or any(
            re.search(p, description, re.IGNORECASE) for p in SALARY_PATTERNS
        )
        has_next_steps = any(kw in lowered for kw in NEXT_STEPS_KEYWORDS)
        return has_salary and has_next_steps

    # ------------------------------------------------------------------
    @staticmethod
    def _has_recruiter_context(job: JobPosting) -> bool:
        """Check for a named recruiter, hiring manager, or clear team context."""
        text = f"{job.description} {job.raw_metadata.get('posted_text', '')}".lower()

        # Named email address (e.g. john@company.com) indicates a real contact.
        if re.search(RECRUITER_EMAIL_PATTERN, text, re.IGNORECASE):
            return True

        # Any recruiter / team-context phrase.
        return any(kw in text for kw in RECRUITER_CONTEXT_KEYWORDS)

    @staticmethod
    def _has_specific_requirements(job: JobPosting) -> bool:
        description = job.description or ""
        if not description:
            return False
        bullets = re.findall(r"(?:^|\n)\s*(?:[-*•]|\d+[.)])\s+([^\n]+)", description, flags=re.MULTILINE)
        if len(bullets) < MIN_REQUIREMENT_BULLETS:
            sentences = re.split(r"[.!?]\s+", description)
            req_sentences = [s for s in sentences if re.search(r"\b(?:must|should|will|need|require|experience|knowledge|ability|proficiency|expertise)\b", s, re.IGNORECASE)]
            if len(req_sentences) < MIN_REQUIREMENT_BULLETS:
                return False
        lowered = description.lower()
        vague_count = sum(1 for kw in VAGUE_REQUIREMENT_KEYWORDS if kw in lowered)
        if bullets and vague_count >= max(2, len(bullets) // 2):
            return False
        return True
