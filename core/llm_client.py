"""Thin, robust wrapper around the Groq chat-completions API.

The wrapper enforces strict JSON-object responses (Groq's JSON mode) and
validates the returned payload against the expected schema for each call.
All network errors are caught and re-raised as ``LLMError`` so the UI can
surface a friendly message instead of crashing.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional

import requests

from config import (
    GROQ_API_URL,
    GROQ_DEFAULT_MODEL,
    GROQ_MAX_TOKENS_KIT,
    GROQ_MAX_TOKENS_MATCH,
    GROQ_MAX_TOKENS_PROFILE,
    GROQ_MAX_WAIT_SECONDS,
    GROQ_OUTPUT_TOKENS_PER_MINUTE,
    GROQ_REQUEST_TIMEOUT,
    GROQ_TEMPERATURE,
    MATCH_WEIGHTS,
)

logger = logging.getLogger(__name__)

# Retries for network errors and 5xx responses.
GROQ_MAX_RETRIES = 3
GROQ_RETRY_BACKOFF = 2.0
# Rate-limit (429) retries. These are expected on the free tier and are paced
# by the shared governor, so more attempts are allowed within the wait budget.
GROQ_MAX_RATE_LIMIT_RETRIES = 8

_RETRY_IN = re.compile(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", re.I)
_OTPM_LIMIT = re.compile(r"output tokens per minute[^:]*:\s*Limit (\d+)", re.I)


# "[Your Name]" and similar blanks that models leave in letters.
_PLACEHOLDER = re.compile(
    r"\[(?:your|my|candidate|applicant|insert|name|full name|date|phone|email|address|contact)\b[^\]\n]*\]", re.I
)


def _without_placeholders(value: Any) -> str:
    text = _PLACEHOLDER.sub("", str(value or ""))
    return re.sub(r" +(?=[,.!])", "", text).strip()  # "Hi [Name]," leaves "Hi ,"


class LLMError(RuntimeError):
    """Raised when the Groq API call fails or returns an invalid payload."""


def parse_retry_delay(body: str, header: Optional[str]) -> Optional[float]:
    """Seconds to wait after a 429, from ``Retry-After`` or Groq's message."""
    try:
        if header:
            return float(header)
    except ValueError:
        pass
    match = _RETRY_IN.search(body or "")
    if not match:
        return None
    minutes, amount, unit = match.groups()
    seconds = float(amount) / (1000 if unit.lower() == "ms" else 1)
    return seconds + 60 * int(minutes or 0)


class RateGovernor:
    """Shares one Groq organization's output-token budget across threads.

    Groq limits output tokens per minute (1,000 on the free tier) and counts a
    request's expected output up front. Without coordination, parallel scoring
    calls all fire, all get HTTP 429, and all retry in lock-step. The governor
    keeps a sliding one-minute window of output tokens, holds each call until
    its estimated output fits, and on a 429 pauses *every* caller until the
    time Groq names. The limit is learned from Groq's 429 message when not
    configured.
    """

    def __init__(
        self,
        tokens_per_minute: int = 0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tokens_per_minute = tokens_per_minute
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._window: Deque[List[float]] = deque()  # [timestamp, tokens]
        self._cooldown_until = 0.0

    def acquire(self, expected_tokens: int, deadline: float) -> List[float]:
        """Block until a call expecting ``expected_tokens`` may start.

        Returns a reservation to pass to ``settle``; raises ``LLMError`` if the
        wait would pass ``deadline``.
        """
        while True:
            with self._lock:
                now = self._clock()
                while self._window and self._window[0][0] <= now - 60:
                    self._window.popleft()
                wait = self._cooldown_until - now
                limit = self.tokens_per_minute
                if limit and self._window:
                    used = sum(tokens for _, tokens in self._window)
                    if used + min(expected_tokens, limit) > limit:
                        wait = max(wait, self._window[0][0] + 60 - now)
                if wait <= 0:
                    reservation = [now, float(expected_tokens)]
                    self._window.append(reservation)
                    return reservation
            if now + wait > deadline:
                raise LLMError(
                    "The AI service's rate limit is saturated; please try again in a minute."
                )
            self._sleep(min(wait, 5.0))

    def settle(self, reservation: List[float], actual_tokens: Optional[int]) -> None:
        """Replace a reservation's estimate with the tokens actually generated."""
        if actual_tokens is not None:
            with self._lock:
                reservation[1] = float(actual_tokens)

    def on_rate_limited(self, reservation: Optional[List[float]], delay: float, body: str) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, self._clock() + delay)
            if reservation is not None:
                reservation[1] = 0.0  # the rejected call generated nothing
            match = _OTPM_LIMIT.search(body or "")
            if match and not self.tokens_per_minute:
                self.tokens_per_minute = int(match.group(1))
                logger.info("Learned Groq output-token limit: %d/min", self.tokens_per_minute)


_GOVERNORS: Dict[str, RateGovernor] = {}
_GOVERNORS_LOCK = threading.Lock()


def governor_for(api_key: str) -> RateGovernor:
    """One governor per Groq API key (i.e. per organization budget)."""
    with _GOVERNORS_LOCK:
        if api_key not in _GOVERNORS:
            _GOVERNORS[api_key] = RateGovernor(GROQ_OUTPUT_TOKENS_PER_MINUTE)
        return _GOVERNORS[api_key]


class GroqClient:
    """Object-oriented Groq API client with JSON-schema enforcement."""

    def __init__(self, api_key: str, model: str = GROQ_DEFAULT_MODEL) -> None:
        if not api_key:
            raise LLMError("A Groq API key is required.")
        self._api_key = api_key
        self._model = model
        self._governor = governor_for(api_key)
        # Running estimate of output tokens per call, used for pacing.
        self._expected_tokens: Dict[int, float] = {}
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
        )

    # ------------------------------------------------------------------
    # Low-level transport
    # ------------------------------------------------------------------
    def _chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        require_json: bool = True,
    ) -> str:
        """Send a chat completion request and return the raw text content."""
        payload: Dict[str, Any] = {
            "model": self._model,
            "temperature": GROQ_TEMPERATURE,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if require_json:
            payload["response_format"] = {"type": "json_object"}

        deadline = time.monotonic() + GROQ_MAX_WAIT_SECONDS
        expected = int(self._expected_tokens.get(max_tokens, max_tokens * 0.8))
        network_failures = 0
        rate_limited = 0
        while True:
            reservation = self._governor.acquire(expected, deadline)
            try:
                response = self._session.post(
                    GROQ_API_URL, json=payload, timeout=GROQ_REQUEST_TIMEOUT
                )
            except requests.exceptions.RequestException as exc:
                self._governor.settle(reservation, 0)
                network_failures += 1
                if network_failures <= GROQ_MAX_RETRIES:
                    time.sleep(GROQ_RETRY_BACKOFF * network_failures)
                    continue
                logger.error("Network error contacting Groq: %s", exc)
                raise LLMError(
                    "The AI service can't be reached right now; please try again in a minute."
                ) from exc

            if response.status_code == 429:
                rate_limited += 1
                delay = parse_retry_delay(response.text, response.headers.get("Retry-After"))
                delay = delay if delay is not None else GROQ_RETRY_BACKOFF * rate_limited
                self._governor.on_rate_limited(reservation, delay + 0.25, response.text)
                if rate_limited <= GROQ_MAX_RATE_LIMIT_RETRIES and time.monotonic() + delay < deadline:
                    logger.info("Groq rate limit (429); all calls paused %.1fs", delay)
                    continue
                raise LLMError(
                    "The AI service's rate limit was reached; please try again in a minute."
                )
            if response.status_code >= 500 and network_failures < GROQ_MAX_RETRIES:
                self._governor.settle(reservation, 0)
                network_failures += 1
                time.sleep(GROQ_RETRY_BACKOFF * network_failures)
                continue
            if response.status_code != 200:
                self._governor.settle(reservation, 0)
                # The body may hold organization details or a customer's data.
                logger.error("Groq API returned HTTP %d: %s", response.status_code, response.text[:300])
                if response.status_code in (401, 403):
                    raise LLMError("The AI service rejected the API key.")
                raise LLMError(
                    f"The AI service could not handle this request (HTTP {response.status_code}); please try again."
                )
            break

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"Groq response was not valid JSON: {exc}") from exc

        used = ((data or {}).get("usage") or {}).get("completion_tokens")
        self._governor.settle(reservation, used)
        if used:
            previous = self._expected_tokens.get(max_tokens, used)
            self._expected_tokens[max_tokens] = 0.7 * previous + 0.3 * used

        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected Groq response shape: {exc}") from exc

    @staticmethod
    def _parse_json(content: str) -> Dict[str, Any]:
        """Parse a JSON-object string, tolerating surrounding prose/code fences."""
        if not content:
            raise LLMError("Empty content from LLM.")
        text = content.strip()
        # Strip markdown code fences if the model wrapped the JSON.
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
            text = text.strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.error("LLM did not return valid JSON (%d characters): %s", len(content), exc)
            raise LLMError("The AI service returned an incomplete answer; please try again.") from exc
        if not isinstance(parsed, dict):
            raise LLMError("LLM JSON was not a JSON object.")
        return parsed

    @staticmethod
    def _clamp_score(value: Any, default: int = 0) -> int:
        """Coerce a value to an int clamped to [0, 100]."""
        try:
            score = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return default
        return max(0, min(100, score))

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        """Coerce LLM output like 4, "4", "4-5" or "~6 people" to an int."""
        try:
            return int(value)
        except (TypeError, ValueError):
            match = re.search(r"\d+", str(value or ""))
            return int(match.group(0)) if match else default

    @staticmethod
    def _str_list(value: Any) -> List[str]:
        """Coerce a value to a list of non-empty strings."""
        if not isinstance(value, list):
            return []
        return [str(x).strip() for x in value if str(x).strip()]

    # ------------------------------------------------------------------
    # High-level operations
    # ------------------------------------------------------------------
    def extract_profile(self, resume_text: str) -> Dict[str, Any]:
        """Parse a resume into a rich, structured profile dict.

        The LLM acts as a Senior Technical Recruiter, analysing not just the
        flat skill list but the projects the candidate built, the depth of
        their involvement, and the complexity of the work — exactly how a
        hiring manager would evaluate a resume.
        """
        if not resume_text or not resume_text.strip():
            raise LLMError("Resume text was empty; cannot extract profile.")

        system_prompt = (
            "You are a Senior Technical Recruiter and resume analyst with deep "
            "understanding of software engineering roles. Analyse the resume "
            "the way an experienced hiring manager would — looking at WHAT the "
            "candidate built, HOW deeply they know each technology, and the "
            "COMPLEXITY of the work they did — not just a flat list of keywords.\n\n"
            "Respond ONLY with a JSON object, no prose, using exactly this schema:\n"
            "{\n"
            '  "core_skills": ["skill1", "skill2"],\n'
            '  "years_of_experience": 5.0,\n'
            '  "preferred_job_titles": ["title1", "title2"],\n'
            '  "preferred_location": "City or Remote",\n'
            '  "summary": "one-sentence professional summary",\n'
            '  "projects": [\n'
            "    {\n"
            '      "name": "Project name",\n'
            '      "description": "What was built and the problem it solved",\n'
            '      "tech_stack": ["tech1", "tech2"],\n'
            '      "role": "candidate role e.g. Lead Developer",\n'
            '      "duration": "e.g. 6 months",\n'
            '      "team_size": 4,\n'
            '      "impact": "quantifiable outcome if any"\n'
            "    }\n"
            "  ],\n"
            '  "skill_proficiencies": [\n'
            '    {"skill": "Python", "level": "expert"}\n'
            "  ],\n"
            '  "domain_expertise": ["FinTech", "E-commerce"],\n'
            '  "seniority_level": "senior",\n'
            '  "key_achievements": ["achievement1"],\n'
            '  "leadership_experience": "e.g. led a team of 5 engineers",\n'
            '  "certifications": ["cert1"],\n'
            '  "education": "B.Tech Computer Science"\n'
            "}\n"
            "Rules:\n"
            "- years_of_experience must be a number (float allowed).\n"
            "- skill_proficiencies levels must be one of: beginner, intermediate, advanced, expert.\n"
            "- Infer proficiency from the CONTEXT of how the skill was used in projects, "
            "not just its presence in a skills list. A skill listed but never used in a "
            "project should be 'beginner' or 'intermediate'.\n"
            "- seniority_level must be one of: junior, mid, senior, lead, architect, manager.\n"
            "- Infer seniority from the scope and complexity of work, team leadership, "
            "and years of experience.\n"
            "- If a field is genuinely absent, use an empty string or empty list; never invent values.\n"
            "- Keep the response compact: at most 10 core skills, 5 job titles, 3 projects, "
            "10 skill proficiencies, 5 domains, 5 achievements, and 5 certifications. "
            "Keep descriptions and summary to one concise sentence each.\n"
            "- Do not include any text outside the JSON object."
        )
        user_prompt = f"Resume text:\n```\n{resume_text[:12000]}\n```"
        content = self._chat(
            system_prompt, user_prompt, GROQ_MAX_TOKENS_PROFILE, require_json=True
        )
        data = self._parse_json(content)

        # --- Schema validation / coercion ---
        data["core_skills"] = self._str_list(data.get("core_skills"))
        data["preferred_job_titles"] = self._str_list(data.get("preferred_job_titles"))
        try:
            data["years_of_experience"] = float(data.get("years_of_experience", 0) or 0)
        except (TypeError, ValueError):
            data["years_of_experience"] = 0.0
        data["preferred_location"] = str(data.get("preferred_location", "") or "").strip()
        data["summary"] = str(data.get("summary", "") or "").strip()

        # Projects
        projects = []
        for p in data.get("projects", []) or []:
            if not isinstance(p, dict):
                continue
            projects.append(
                {
                    "name": str(p.get("name", "") or "").strip(),
                    "description": str(p.get("description", "") or "").strip(),
                    "tech_stack": self._str_list(p.get("tech_stack")),
                    "role": str(p.get("role", "") or "").strip(),
                    "duration": str(p.get("duration", "") or "").strip(),
                    "team_size": self._safe_int(p.get("team_size")),
                    "impact": str(p.get("impact", "") or "").strip(),
                }
            )
        data["projects"] = projects

        # Skill proficiencies
        profs = []
        valid_levels = {"beginner", "intermediate", "advanced", "expert"}
        for sp in data.get("skill_proficiencies", []) or []:
            if not isinstance(sp, dict):
                continue
            skill = str(sp.get("skill", "") or "").strip()
            level = str(sp.get("level", "") or "").strip().lower()
            if not skill:
                continue
            if level not in valid_levels:
                level = "intermediate"
            profs.append({"skill": skill, "level": level})
        data["skill_proficiencies"] = profs

        data["domain_expertise"] = self._str_list(data.get("domain_expertise"))
        data["key_achievements"] = self._str_list(data.get("key_achievements"))
        data["certifications"] = self._str_list(data.get("certifications"))
        data["leadership_experience"] = str(
            data.get("leadership_experience", "") or ""
        ).strip()
        data["education"] = str(data.get("education", "") or "").strip()

        seniority = str(data.get("seniority_level", "") or "").strip().lower()
        valid_seniority = {"junior", "mid", "senior", "lead", "architect", "manager"}
        data["seniority_level"] = seniority if seniority in valid_seniority else ""

        return data

    def score_match(
        self, profile_context: str, job_context: str
    ) -> Dict[str, Any]:
        """Score a single job against a profile.

        Returns ``{"score": int, "justification": str}`` with strict validation.
        """
        system_prompt = (
            "You are an expert technical hiring manager evaluating job-fit. "
            "Score how well the candidate profile matches the job description "
            "on a scale of 0 to 100 based on: technical skill alignment, "
            "experience level, and role responsibilities. "
            "Respond ONLY with a JSON object, no prose, using exactly this schema:\n"
            "{\n"
            '  "score": 82,\n'
            '  "justification": "One concise sentence explaining the score."\n'
            "}\n"
            "Rules:\n"
            "- score must be an integer between 0 and 100.\n"
            "- justification must be exactly ONE sentence.\n"
            "- Do not include any text outside the JSON object."
        )
        user_prompt = (
            f"CANDIDATE PROFILE:\n{profile_context}\n\n"
            f"JOB DESCRIPTION:\n{job_context}\n"
        )
        content = self._chat(
            system_prompt, user_prompt, GROQ_MAX_TOKENS_MATCH, require_json=True
        )
        data = self._parse_json(content)
        data["score"] = self._clamp_score(data.get("score"))
        data["justification"] = str(data.get("justification", "") or "").strip()
        return data

    def smart_score_match(
        self, profile_context: str, job_context: str
    ) -> Dict[str, Any]:
        """Perform a multi-dimensional, senior-hiring-manager-style evaluation.

        Returns a rich dict with per-dimension scores, key strengths, a verdict,
        and a detailed gap analysis with improvement suggestions.
        """
        weights = MATCH_WEIGHTS
        weight_lines = "\n".join(
            f"- {name}: {weight}%" for name, weight in weights.items()
        )
        system_prompt = (
            "You are a Senior Engineering Manager and Technical Hiring Lead with "
            "deep expertise in evaluating candidates for software roles. You analyse "
            "the candidate's PROJECTS and the DEPTH of their knowledge — not just "
            "keyword matches — to judge how likely they are to succeed in the role.\n\n"
            "Evaluate the candidate against the job across these five dimensions:\n"
            f"{weight_lines}\n\n"
            "For each dimension, score 0-100 and give a one-line detail.\n\n"
            "Respond ONLY with a JSON object, no prose, using exactly this schema:\n"
            "{\n"
            '  "dimensions": {\n'
            '    "technical_skills": {"score": 80, "detail": "..."},\n'
            '    "project_relevance": {"score": 70, "detail": "..."},\n'
            '    "experience_seniority": {"score": 85, "detail": "..."},\n'
            '    "domain_expertise": {"score": 60, "detail": "..."},\n'
            '    "soft_leadership": {"score": 75, "detail": "..."}\n'
            "  },\n"
            '  "key_strengths": ["strength1", "strength2", "strength3"],\n'
            '  "verdict": "2-3 sentence senior-manager assessment of fit",\n'
            '  "gap_analysis": {\n'
            '    "critical_skill_gaps": ["skill the candidate lacks entirely"],\n'
            '    "proficiency_gaps": ["skill present but at lower level than required"],\n'
            '    "project_gaps": ["type of project experience that would help"],\n'
            '    "experience_gaps": ["seniority or years shortfall"],\n'
            '    "domain_gaps": ["industry/domain experience missing"],\n'
            '    "soft_skill_gaps": ["soft skill shortfall"],\n'
            '    "improvement_suggestions": ["actionable suggestion 1", "actionable suggestion 2"]\n'
            "  },\n"
            '  "confidence": "high"\n'
            "}\n"
            "Rules:\n"
            "- Each dimension score must be an integer 0-100.\n"
            "- key_strengths: exactly 3, each under 12 words.\n"
            "- Each dimension detail: one sentence under 15 words. Verdict: one sentence "
            "under 35 words. Every gap item and suggestion: under 15 words, at most 2 "
            "items per list.\n"
            "- gap_analysis: only include gaps that genuinely exist; empty lists are fine.\n"
            "- improvement_suggestions: be SPECIFIC and ACTIONABLE (e.g. 'Build a project using "
            "Kafka to demonstrate event-streaming experience', 'Pursue AWS Solutions Architect "
            "certification', 'Highlight your payment-gateway integration work on your resume').\n"
            "- confidence: 'high', 'medium', or 'low' based on how much reliable information "
            "is available in the profile and job description.\n"
            "- Do not include any text outside the JSON object."
        )
        user_prompt = (
            f"CANDIDATE PROFILE:\n{profile_context}\n\n"
            f"JOB DESCRIPTION:\n{job_context}\n"
        )
        content = self._chat(
            system_prompt, user_prompt, GROQ_MAX_TOKENS_MATCH, require_json=True
        )
        data = self._parse_json(content)

        # --- Validate / coerce ---
        dims = data.get("dimensions", {}) or {}
        if not isinstance(dims, dict):
            dims = {}
        validated_dims: Dict[str, Dict[str, Any]] = {}
        for name, weight in weights.items():
            entry = dims.get(name, {}) or {}
            if not isinstance(entry, dict):
                entry = {}
            validated_dims[name] = {
                "score": self._clamp_score(entry.get("score")),
                "detail": str(entry.get("detail", "") or "").strip(),
                "weight": weight,
            }
        data["dimensions"] = validated_dims

        data["key_strengths"] = self._str_list(data.get("key_strengths"))[:3]

        data["verdict"] = str(data.get("verdict", "") or "").strip()

        gap = data.get("gap_analysis", {}) or {}
        if not isinstance(gap, dict):
            gap = {}
        data["gap_analysis"] = {
            "critical_skill_gaps": self._str_list(gap.get("critical_skill_gaps")),
            "proficiency_gaps": self._str_list(gap.get("proficiency_gaps")),
            "project_gaps": self._str_list(gap.get("project_gaps")),
            "experience_gaps": self._str_list(gap.get("experience_gaps")),
            "domain_gaps": self._str_list(gap.get("domain_gaps")),
            "soft_skill_gaps": self._str_list(gap.get("soft_skill_gaps")),
            "improvement_suggestions": self._str_list(gap.get("improvement_suggestions")),
        }

        confidence = str(data.get("confidence", "") or "").strip().lower()
        data["confidence"] = (
            confidence if confidence in {"high", "medium", "low"} else "medium"
        )

        return data

    def generate_application_kit(
        self, profile_context: str, job_context: str
    ) -> Dict[str, Any]:
        """Draft a tailored application kit for one job.

        Returns ``cover_letter``, ``resume_bullets``, ``interview_questions``
        (each with a suggested answer angle) and a short ``outreach_message``.
        Content is grounded strictly in the candidate's profile.
        """
        system_prompt = (
            "You are an expert career coach and technical recruiter. Write a "
            "tailored application kit for the candidate and job below.\n"
            "Ground every claim in the CANDIDATE PROFILE; never invent employers, "
            "metrics, degrees or skills the candidate does not have.\n\n"
            "Respond ONLY with a JSON object, no prose, using exactly this schema:\n"
            "{\n"
            '  "cover_letter": "150-200 word cover letter, plain text, no placeholders",\n'
            '  "resume_bullets": ["achievement-style bullet rewritten for this job"],\n'
            '  "interview_questions": [{"question": "likely question", "answer_tip": "how to answer using the candidate\'s experience"}],\n'
            '  "outreach_message": "under 60 words, LinkedIn message to the hiring manager"\n'
            "}\n"
            "Rules:\n"
            "- Exactly 4 resume_bullets, each one sentence starting with a strong verb.\n"
            "- Exactly 4 interview_questions specific to this role.\n"
            "- outreach_message is required and must not be empty.\n"
            "- End the cover letter with 'Sincerely,' and no name. Never use bracketed "
            "placeholders such as [Your Name].\n"
            "- Do not include any text outside the JSON object."
        )
        user_prompt = (
            f"CANDIDATE PROFILE:\n{profile_context}\n\n"
            f"JOB DESCRIPTION:\n{job_context}\n"
        )
        content = self._chat(
            system_prompt, user_prompt, GROQ_MAX_TOKENS_KIT, require_json=True
        )
        data = self._parse_json(content)
        questions = []
        for item in data.get("interview_questions", []) or []:
            if isinstance(item, dict) and str(item.get("question", "")).strip():
                questions.append(
                    {
                        "question": str(item["question"]).strip(),
                        "answer_tip": str(item.get("answer_tip", "") or "").strip(),
                    }
                )
            elif isinstance(item, str) and item.strip():
                questions.append({"question": item.strip(), "answer_tip": ""})
        kit = {
            "cover_letter": _without_placeholders(data.get("cover_letter")),
            "resume_bullets": self._str_list(data.get("resume_bullets"))[:6],
            "interview_questions": questions[:6],
            "outreach_message": _without_placeholders(data.get("outreach_message")),
        }
        if not kit["cover_letter"] and not kit["resume_bullets"]:
            raise LLMError("The model returned an empty application kit.")
        return kit

    def tailor_resume(
        self, bullets: str, summary: str, skills: str, job_context: str
    ) -> Dict[str, Any]:
        """Propose job-specific wording for a resume, by bullet number.

        The answer is only a proposal: ``resume_builder.review_proposals``
        checks every item against the resume before the user sees it.
        """
        system_prompt = (
            "You are an expert resume writer. Tailor the candidate's resume to the job "
            "below by improving wording only.\n"
            "Never add a skill, tool, employer, figure or result that is not in the "
            "resume. Keep every number exactly as written. Never add a purpose, benefit or "
            "method the bullet does not state: do not append phrases such as 'ensuring high "
            "availability' or 'with robust authentication'.\n\n"
            "Respond ONLY with a JSON object, no prose, using exactly this schema:\n"
            "{\n"
            '  "summary": "2-3 sentence professional summary aimed at this job",\n'
            '  "skills": ["skills from the resume that this job needs, most important first"],\n'
            '  "rewrites": [{"n": 3, "text": "bullet 3 reworded for this job"}],\n'
            '  "missing_keywords": ["skill the job asks for that the resume does not mention"]\n'
            "}\n"
            "Rules:\n"
            "- rewrites: only the 5 or 6 bullets most relevant to this job, each one sentence "
            "under 35 words starting with a strong verb. Use the job's own terms where the "
            "resume shows the same thing. Skip bullets that are already good.\n"
            "- skills: at most 12. missing_keywords: at most 8 concrete skills or tools.\n"
            "- Write the summary without 'I'. Do not name the hiring company.\n"
            "- Do not include any text outside the JSON object."
        )
        user_prompt = (
            f"RESUME SUMMARY:\n{summary[:1200] or 'None'}\n\n"
            f"RESUME SKILLS:\n{skills[:1500] or 'None'}\n\n"
            f"RESUME BULLETS:\n{bullets[:9000] or 'None'}\n\n"
            f"JOB DESCRIPTION:\n{job_context}\n"
        )
        return self._parse_json(
            self._chat(system_prompt, user_prompt, GROQ_MAX_TOKENS_KIT, require_json=True)
        )
