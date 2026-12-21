"""Semantic matching & scoring layer.

Sends each verified job description alongside the candidate profile to the Groq
LLM and collects a 0-100 score plus a one-sentence justification. Jobs are
scored with bounded parallelism (``MATCH_CONCURRENCY``) and rate-limited call
starts; results are sorted descending by score. Failures degrade gracefully (score 0, neutral
justification) so the UI never crashes.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, List, Optional

from config import (
    HIGH_PROBABILITY_THRESHOLD,
    MATCH_CONCURRENCY,
    MATCH_SCORE_INTERVAL,
    MATCH_WEIGHTS,
    MEDIUM_PROBABILITY_THRESHOLD,
    MIN_MATCH_SCORE,
)
from core.llm_client import GroqClient, LLMError
from core.models import (
    DimensionScore,
    GapAnalysis,
    JobPosting,
    MatchResult,
    UserProfile,
)

logger = logging.getLogger(__name__)



_COUNTER_LOCK = threading.Lock()


class _StartRateLimiter:
    """Spaces out call *starts* by ``interval`` seconds across threads.

    Calls still overlap (that is the point of running them in parallel), but
    they never burst, which keeps Groq's per-minute token limit from tripping.
    """

    def __init__(self, interval: float) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self._interval
        if start > now:
            time.sleep(start - now)


class JobMatcher:
    """Scores jobs against a profile using the Groq LLM.

    Uses a multi-dimensional, senior-hiring-manager-style evaluation that
    considers the candidate's projects, skill proficiency levels, seniority,
    domain expertise, and soft/leadership skills — not just keyword matches.
    """

    def __init__(self, client: GroqClient, concurrency: int = MATCH_CONCURRENCY) -> None:
        self._client = client
        self._concurrency = max(1, concurrency)
        # Jobs whose scoring failed in the last ``match`` call (e.g. AI rate
        # limit), so the UI can still list them instead of silently hiding them.
        self.failed_count = 0
        self.failed_jobs: List[JobPosting] = []

    def match(
        self,
        profile: UserProfile,
        jobs: List[JobPosting],
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> List[MatchResult]:
        """Score ``jobs`` in parallel; return those above ``MIN_MATCH_SCORE``, best first.

        ``progress_cb`` is always invoked on the calling thread, so it may
        safely update Streamlit elements.
        """
        profile_context = profile.to_prompt_context()
        self.failed_count = 0
        self.failed_jobs = []
        limiter = _StartRateLimiter(MATCH_SCORE_INTERVAL)

        def task(job: JobPosting) -> MatchResult:
            limiter.wait()
            return self._score_one(profile_context, job)

        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            futures = [pool.submit(task, job) for job in jobs]
            for done, future in enumerate(as_completed(futures), start=1):
                if progress_cb is not None:
                    progress_cb(done, len(jobs))
        # Input order, so equal scores always sort the same way.
        results = [future.result() for future in futures]
        # Only keep jobs that meet the minimum match score. This excludes
        # 0-scoring fallbacks (e.g. LLM failures) and weak matches.
        results = [r for r in results if r.score_percent >= MIN_MATCH_SCORE]
        results.sort(key=lambda r: r.score_percent, reverse=True)
        return results

    def score(self, profile: UserProfile, job: JobPosting) -> MatchResult:
        """Score a single job and return the result whatever the score.

        Used for jobs the user brings themselves, where a low score is still
        the answer they want.
        """
        return self._score_one(profile.to_prompt_context(), job)

    # ------------------------------------------------------------------
    def _score_one(self, profile_context: str, job: JobPosting) -> MatchResult:
        job_context = job.to_prompt_context()
        try:
            data = self._client.smart_score_match(profile_context, job_context)
            return self._build_result(job, data)
        except LLMError as exc:
            logger.warning("Match scoring failed for '%s': %s", job.title, exc)
            return self._fallback_result(job, f"Scoring unavailable: {exc}")
        except Exception as exc:  # noqa: BLE001 - never crash the UI
            logger.warning("Unexpected match error for '%s': %s", job.title, exc)
            return self._fallback_result(
                job, "Scoring unavailable due to an unexpected error."
            )

    # ------------------------------------------------------------------
    def _build_result(self, job: JobPosting, data: dict) -> MatchResult:
        """Assemble a rich ``MatchResult`` from the LLM's smart evaluation."""
        dims = data.get("dimensions", {}) or {}

        # Build dimension scores in the canonical weight order.
        dimension_scores: List[DimensionScore] = []
        total = 0.0
        for name, weight in MATCH_WEIGHTS.items():
            entry = dims.get(name, {}) or {}
            if not isinstance(entry, dict):
                entry = {}
            score = int(entry.get("score", 0) or 0)
            detail = str(entry.get("detail", "") or "").strip()
            dimension_scores.append(
                DimensionScore(name=name, score=score, weight=weight, detail=detail)
            )
            total += (score * weight) / 100.0

        final_score = max(0, min(100, int(round(total))))

        # Selection probability from the final score.
        if final_score >= HIGH_PROBABILITY_THRESHOLD:
            probability = "High"
        elif final_score >= MEDIUM_PROBABILITY_THRESHOLD:
            probability = "Medium"
        else:
            probability = "Low"

        confidence = str(data.get("confidence", "") or "").strip().capitalize()
        if confidence not in {"High", "Medium", "Low"}:
            confidence = "Medium"

        key_strengths = data.get("key_strengths", []) or []
        verdict = str(data.get("verdict", "") or "").strip()

        gap_data = data.get("gap_analysis", {}) or {}
        if not isinstance(gap_data, dict):
            gap_data = {}
        gap_analysis = GapAnalysis(
            critical_skill_gaps=gap_data.get("critical_skill_gaps", []) or [],
            proficiency_gaps=gap_data.get("proficiency_gaps", []) or [],
            project_gaps=gap_data.get("project_gaps", []) or [],
            experience_gaps=gap_data.get("experience_gaps", []) or [],
            domain_gaps=gap_data.get("domain_gaps", []) or [],
            soft_skill_gaps=gap_data.get("soft_skill_gaps", []) or [],
            improvement_suggestions=gap_data.get("improvement_suggestions", []) or [],
        )

        # Justification: prefer the verdict, fall back to a compact summary.
        justification = verdict or self._compact_justification(dimension_scores)

        return MatchResult(
            job=job,
            score=final_score,
            justification=justification,
            dimension_scores=dimension_scores,
            selection_probability=probability,
            confidence=confidence,
            key_strengths=key_strengths,
            verdict=verdict,
            gap_analysis=gap_analysis,
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _compact_justification(dimension_scores: List[DimensionScore]) -> str:
        """Build a one-line justification from dimension scores as a fallback."""
        if not dimension_scores:
            return "No detailed assessment available."
        top = max(dimension_scores, key=lambda d: d.score)
        weak = min(dimension_scores, key=lambda d: d.score)
        return (
            f"Strongest in {top.name.replace('_', ' ')} ({top.score}/100); "
            f"weakest in {weak.name.replace('_', ' ')} ({weak.score}/100)."
        )

    # ------------------------------------------------------------------
    def _fallback_result(self, job: JobPosting, message: str) -> MatchResult:
        """Return a degraded result when the LLM call fails."""
        with _COUNTER_LOCK:
            self.failed_count += 1
            self.failed_jobs.append(job)
        return MatchResult(
            job=job,
            score=0,
            justification=message,
            selection_probability="Low",
            confidence="Low",
            gap_analysis=GapAnalysis(),
        )