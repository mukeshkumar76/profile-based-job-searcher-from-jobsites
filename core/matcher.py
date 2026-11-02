"""Semantic matching & scoring layer.

Sends each verified job description alongside the candidate profile to the Groq
LLM and collects a 0-100 score plus a one-sentence justification. Results are
sorted descending by score. Failures degrade gracefully (score 0, neutral
justification) so the UI never crashes.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, List, Optional

from config import (
    HIGH_PROBABILITY_THRESHOLD,
    MEDIUM_PROBABILITY_THRESHOLD,
    MIN_MATCH_SCORE,
    MATCH_WEIGHTS,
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

# Minimum interval (seconds) between successive Groq match-scoring calls.
# The free tier has a low tokens-per-minute cap, so spacing calls out
# dramatically reduces the chance of tripping the 429 rate limit.
MATCH_SCORE_INTERVAL = 1.0


class JobMatcher:
    """Scores jobs against a profile using the Groq LLM.

    Uses a multi-dimensional, senior-hiring-manager-style evaluation that
    considers the candidate's projects, skill proficiency levels, seniority,
    domain expertise, and soft/leadership skills — not just keyword matches.
    """

    def __init__(self, client: GroqClient) -> None:
        self._client = client
        # Number of jobs whose scoring failed in the last ``match`` call, so the
        # UI can explain why jobs are missing instead of silently hiding them.
        self.failed_count = 0

    def match(
        self,
        profile: UserProfile,
        jobs: List[JobPosting],
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> List[MatchResult]:
        profile_context = profile.to_prompt_context()
        results: List[MatchResult] = []
        self.failed_count = 0
        for idx, job in enumerate(jobs):
            # Space out LLM calls to stay under the Groq free-tier rate limit.
            if idx > 0:
                time.sleep(MATCH_SCORE_INTERVAL)
            results.append(self._score_one(profile_context, job))
            if progress_cb is not None:
                progress_cb(idx + 1, len(jobs))
        # Only keep jobs that meet the minimum match score. This excludes
        # 0-scoring fallbacks (e.g. LLM failures) and weak matches.
        results = [r for r in results if r.score_percent >= MIN_MATCH_SCORE]
        results.sort(key=lambda r: r.score_percent, reverse=True)
        return results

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
        self.failed_count += 1
        return MatchResult(
            job=job,
            score=0,
            justification=message,
            selection_probability="Low",
            confidence="Low",
            gap_analysis=GapAnalysis(),
        )