"""Profile extraction layer: turns raw resume text into a ``UserProfile``."""

from __future__ import annotations

import logging

from core.llm_client import AzureOpenAIClient, LLMError
from core.models import Project, SkillProficiency, UserProfile

logger = logging.getLogger(__name__)


class ProfileExtractor:
    """Uses Azure OpenAI to parse a resume into a structured ``UserProfile``."""

    def __init__(self, client: AzureOpenAIClient) -> None:
        self._client = client

    def extract(self, resume_text: str) -> UserProfile:
        """Return a populated ``UserProfile`` from raw resume text.

        Raises ``LLMError`` if parsing fails so the caller can handle gracefully.
        """
        data = self._client.extract_profile(resume_text)

        # Build the rich profile with all smart-matching fields.
        projects = [
            Project(
                name=p.get("name", ""),
                description=p.get("description", ""),
                tech_stack=p.get("tech_stack", []),
                role=p.get("role", ""),
                duration=p.get("duration", ""),
                team_size=p.get("team_size", 0),
                impact=p.get("impact", ""),
            )
            for p in data.get("projects", [])
        ]

        skill_proficiencies = [
            SkillProficiency(skill=sp.get("skill", ""), level=sp.get("level", "intermediate"))
            for sp in data.get("skill_proficiencies", [])
        ]

        profile = UserProfile(
            core_skills=data.get("core_skills", []),
            years_of_experience=float(data.get("years_of_experience", 0.0) or 0.0),
            preferred_job_titles=data.get("preferred_job_titles", []),
            preferred_location=data.get("preferred_location", ""),
            raw_text=resume_text,
            summary=data.get("summary", ""),
            projects=projects,
            skill_proficiencies=skill_proficiencies,
            domain_expertise=data.get("domain_expertise", []),
            seniority_level=data.get("seniority_level", ""),
            key_achievements=data.get("key_achievements", []),
            leadership_experience=data.get("leadership_experience", ""),
            certifications=data.get("certifications", []),
            education=data.get("education", ""),
        )
        logger.info(
            "Extracted profile: %d skills, %.1f yrs exp, %d projects, "
            "seniority=%s, %d domains",
            len(profile.core_skills),
            profile.years_of_experience,
            len(profile.projects),
            profile.seniority_level or "unknown",
            len(profile.domain_expertise),
        )
        return profile