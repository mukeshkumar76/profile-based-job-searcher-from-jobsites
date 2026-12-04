"""Thin, robust wrapper around the Azure OpenAI chat-completions API.

The wrapper enforces strict JSON-object responses (JSON mode) and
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
from typing import Any, Dict, List, Optional

import requests

from config import (
    AZURE_OPENAI_DEPLOYMENT,
    AZURE_OPENAI_ENDPOINT,
    LLM_MAX_TOKENS_MATCH,
    LLM_MAX_TOKENS_PROFILE,
    LLM_REQUEST_TIMEOUT,
    MATCH_WEIGHTS,
)

logger = logging.getLogger(__name__)

LLM_MAX_RETRIES = 3
LLM_RETRY_BACKOFF = 2.0


class LLMError(RuntimeError):
    """Raised when the LLM API call fails or returns an invalid payload."""


class AzureOpenAIClient:
    """Azure OpenAI chat-completions client with JSON response enforcement."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = AZURE_OPENAI_ENDPOINT,
        deployment: str = AZURE_OPENAI_DEPLOYMENT,
    ) -> None:
        if not api_key:
            raise LLMError("An Azure OpenAI API key is required.")
        if not endpoint:
            raise LLMError("An Azure OpenAI endpoint is required.")
        if not deployment:
            raise LLMError("An Azure OpenAI deployment name is required.")

        self._api_key = api_key
        self._deployment = deployment
        endpoint = endpoint.rstrip("/")
        if endpoint.endswith("/openai/v1"):
            self._api_url = f"{endpoint}/chat/completions"
        elif endpoint.endswith("/openai"):
            self._api_url = f"{endpoint}/v1/chat/completions"
        else:
            self._api_url = f"{endpoint}/openai/v1/chat/completions"
        self._session = requests.Session()
        self._session.headers.update(
            {
                "api-key": api_key,
                "Content-Type": "application/json",
            }
        )
        self._session_local = threading.local()
        self._session_local.session = self._session
        self._worker_sessions: List[requests.Session] = []
        self._worker_sessions_lock = threading.Lock()

    def _get_session(self) -> requests.Session:
        """Return a requests session isolated to the current worker thread."""
        session = getattr(self._session_local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(
                {
                    "api-key": self._api_key,
                    "Content-Type": "application/json",
                }
            )
            self._session_local.session = session
            with self._worker_sessions_lock:
                self._worker_sessions.append(session)
        return session

    def close_worker_sessions(self) -> None:
        """Close sessions created for parallel requests after the worker pool ends."""
        with self._worker_sessions_lock:
            sessions = self._worker_sessions
            self._worker_sessions = []
        for session in sessions:
            session.close()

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
            "model": self._deployment,
            "max_completion_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if require_json:
            payload["response_format"] = {"type": "json_object"}

        last_exc: Optional[Exception] = None
        for attempt in range(LLM_MAX_RETRIES + 1):
            try:
                response = self._get_session().post(
                    self._api_url, json=payload, timeout=LLM_REQUEST_TIMEOUT
                )
            except requests.exceptions.RequestException as exc:
                last_exc = exc
                if attempt < LLM_MAX_RETRIES:
                    time.sleep(LLM_RETRY_BACKOFF * (attempt + 1))
                    continue
                raise LLMError(f"Network error contacting Azure OpenAI: {exc}") from exc

            if response.status_code == 429 and attempt < LLM_MAX_RETRIES:
                # Rate limit — wait and retry with exponential backoff.
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else LLM_RETRY_BACKOFF * (attempt + 1)
                except (TypeError, ValueError):
                    delay = LLM_RETRY_BACKOFF * (attempt + 1)
                logger.warning(
                    "Azure OpenAI rate limit (429) on attempt %d/%d; retrying in %.1fs",
                    attempt + 1,
                    LLM_MAX_RETRIES + 1,
                    delay,
                )
                time.sleep(delay)
                continue

            if response.status_code != 200:
                raise LLMError(
                    f"Azure OpenAI API returned HTTP {response.status_code}: "
                    f"{response.text[:300]}"
                )
            break
        else:
            if last_exc is not None:
                raise LLMError(
                    f"Network error contacting Azure OpenAI: {last_exc}"
                ) from last_exc
            raise LLMError("Azure OpenAI API request failed after retries")

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"Azure OpenAI response was not valid JSON: {exc}") from exc

        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected Azure OpenAI response shape: {exc}") from exc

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
            raise LLMError(f"LLM did not return valid JSON: {exc}\nRaw: {content[:300]}")
        if not isinstance(parsed, dict):
            raise LLMError("LLM JSON was not a JSON object.")
        return parsed

    @staticmethod
    def _clamp_score(value: Any, default: int = 0) -> int:
        """Coerce a value to an int clamped to [0, 100]."""
        try:
            score = int(value)
        except (TypeError, ValueError):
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
            system_prompt, user_prompt, LLM_MAX_TOKENS_PROFILE, require_json=True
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
            system_prompt, user_prompt, LLM_MAX_TOKENS_MATCH, require_json=True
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
            "- key_strengths: exactly 3 concise strengths.\n"
            "- Keep every detail to one short sentence, the verdict to one sentence, and "
            "return no more than 2 items in each gap list.\n"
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
            system_prompt, user_prompt, LLM_MAX_TOKENS_MATCH, require_json=True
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


# Backward-compatible import alias for existing scripts that use shared helpers.
GroqClient = AzureOpenAIClient