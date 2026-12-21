"""Typed data models shared across the scraping, filtering and matching pipeline.

Using dataclasses (with ``__slots__``-free defaults) keeps the in-memory
representation predictable and JSON-serialisable for the Streamlit UI layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, asdict
from datetime import date, datetime, timezone
from typing import List, Optional, Dict, Any


# ---------------------------------------------------------------------------
# Profile models
# ---------------------------------------------------------------------------
@dataclass
class Project:
    """A project the candidate worked on, with its tech stack and impact."""

    name: str = ""
    description: str = ""
    tech_stack: List[str] = field(default_factory=list)
    role: str = ""
    duration: str = ""
    team_size: int = 0
    impact: str = ""

    def to_prompt_context(self) -> str:
        parts = [f"- Project: {self.name or 'Untitled'}"]
        if self.role:
            parts.append(f"  Role: {self.role}")
        if self.duration:
            parts.append(f"  Duration: {self.duration}")
        if self.tech_stack:
            parts.append(f"  Tech Stack: {', '.join(self.tech_stack)}")
        if self.description:
            parts.append(f"  Description: {self.description}")
        if self.impact:
            parts.append(f"  Impact: {self.impact}")
        return "\n".join(parts)


@dataclass
class SkillProficiency:
    """A skill with an inferred proficiency level."""

    skill: str = ""
    level: str = "intermediate"  # beginner | intermediate | advanced | expert

    def to_prompt_context(self) -> str:
        return f"{self.skill} ({self.level})"


@dataclass
class UserProfile:
    """Structured representation of a candidate extracted from their resume."""

    core_skills: List[str] = field(default_factory=list)
    years_of_experience: float = 0.0
    preferred_job_titles: List[str] = field(default_factory=list)
    preferred_location: str = ""
    raw_text: str = ""
    summary: str = ""
    # --- Smart-matching fields (populated by the enhanced extractor) ---
    projects: List[Project] = field(default_factory=list)
    skill_proficiencies: List[SkillProficiency] = field(default_factory=list)
    domain_expertise: List[str] = field(default_factory=list)
    seniority_level: str = ""  # junior | mid | senior | lead | architect | manager
    key_achievements: List[str] = field(default_factory=list)
    leadership_experience: str = ""
    certifications: List[str] = field(default_factory=list)
    education: str = ""
    # --- What the candidate needs (entered by the user, never extracted) ---
    min_salary_lpa: float = 0.0  # rupees, lakh per year; 0 = no minimum
    notice_period_days: Optional[int] = None  # None = not stated

    def to_prompt_context(self) -> str:
        """Compact text rendering of the profile for LLM prompts."""
        skills = ", ".join(self.core_skills) or "N/A"
        titles = ", ".join(self.preferred_job_titles) or "N/A"
        lines = [
            f"Core Skills: {skills}",
            f"Years of Experience: {self.years_of_experience}",
            f"Preferred Job Titles: {titles}",
            f"Preferred Location: {self.preferred_location or 'N/A'}",
            f"Candidate Summary: {self.summary or 'N/A'}",
        ]
        if self.seniority_level:
            lines.append(f"Seniority Level: {self.seniority_level}")
        if self.skill_proficiencies:
            profs = ", ".join(s.to_prompt_context() for s in self.skill_proficiencies)
            lines.append(f"Skill Proficiencies: {profs}")
        if self.domain_expertise:
            lines.append(f"Domain Expertise: {', '.join(self.domain_expertise)}")
        if self.projects:
            lines.append("Projects:")
            for p in self.projects:
                lines.append(p.to_prompt_context())
        if self.key_achievements:
            lines.append("Key Achievements: " + "; ".join(self.key_achievements))
        if self.leadership_experience:
            lines.append(f"Leadership Experience: {self.leadership_experience}")
        if self.certifications:
            lines.append("Certifications: " + ", ".join(self.certifications))
        if self.education:
            lines.append(f"Education: {self.education}")
        if self.notice_period_days is not None:
            notice = f"{self.notice_period_days} days" if self.notice_period_days else "can join immediately"
            lines.append(f"Notice Period: {notice}")
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        return data

    def to_saved_dict(self) -> Dict[str, Any]:
        """The profile without the resume text, for users who opt in to saving it."""
        data = asdict(self)
        del data["raw_text"]
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UserProfile":
        """Rebuild a saved profile, ignoring fields this version does not know."""
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        values["projects"] = [Project(**p) for p in data.get("projects") or []]
        values["skill_proficiencies"] = [
            SkillProficiency(**s) for s in data.get("skill_proficiencies") or []
        ]
        return cls(**values)


# ---------------------------------------------------------------------------
# Job models
# ---------------------------------------------------------------------------
def job_key(url: str, title: str = "", company: str = "") -> str:
    """Stable identity of a job: its link, or title and company without one."""
    return url.rstrip("/").lower() if url else f"{title}|{company}".lower()


@dataclass
class JobPosting:
    """A normalised job listing returned by any platform scraper."""

    title: str = ""
    company: str = ""
    platform: str = ""
    url: str = ""
    description: str = ""
    location: str = ""
    posted_date: Optional[date] = None
    posted_days_ago: Optional[int] = None
    is_agency: bool = False
    agency_name: Optional[str] = None
    evergreen_flag: bool = False
    ats_verified: Optional[bool] = None  # None = not checked, True/False after ATS cross-check
    ats_note: str = ""
    salary: str = ""
    is_remote: bool = False
    # "employer" (direct ATS feed), "aggregator" (job API), "manual" (pasted
    # in by the user) or "scraped".
    source_type: str = "scraped"
    raw_metadata: Dict[str, Any] = field(default_factory=dict)
    salary_text: str = ""
    salary_min_lpa: Optional[float] = None
    salary_max_lpa: Optional[float] = None
    salary_source: str = ""
    company_rating: Optional[float] = None
    company_rating_scale: Optional[float] = None
    company_rating_source: str = ""

    @property
    def key(self) -> str:
        """Stable identity used by the tracker and per-job UI state."""
        return job_key(self.url, self.title, self.company)

    @property
    def age_days(self) -> Optional[int]:
        """Best-effort age in days, preferring an explicit value then the date."""
        if self.posted_days_ago is not None:
            return self.posted_days_ago
        if self.posted_date:
            delta = (datetime.now(timezone.utc).date() - self.posted_date).days
            return max(delta, 0)
        return None

    def to_prompt_context(self) -> str:
        """Compact text rendering of the job for LLM matching prompts."""
        return (
            f"Job Title: {self.title}\n"
            f"Company: {self.company}\n"
            f"Location: {self.location or 'N/A'}{' (remote)' if self.is_remote else ''}\n"
            f"Platform: {self.platform}\n"
            f"Salary: {self.salary or 'Not stated'}\n"
            f"Description: {self.description[:2500]}"
        )

    def merge_missing_market_details(self, other: JobPosting) -> None:
        """Fill absent salary/rating metadata from a duplicate board listing."""
        self.salary = self.salary or other.salary
        if other.salary_text and (
            not self.salary_text
            or (self.salary_max_lpa is None and other.salary_max_lpa is not None)
        ):
            self.salary_text = other.salary_text
            self.salary_min_lpa = other.salary_min_lpa
            self.salary_max_lpa = other.salary_max_lpa
            self.salary_source = other.salary_source
        if self.company_rating is None and other.company_rating is not None:
            self.company_rating = other.company_rating
            self.company_rating_scale = other.company_rating_scale
            self.company_rating_source = other.company_rating_source

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["posted_date"] = self.posted_date.isoformat() if self.posted_date else None
        data["age_days"] = self.age_days
        return data


@dataclass
class GhostFlag:
    """A single reason a job was classified as a likely ghost job."""

    reason: str
    detail: str = ""


# ---------------------------------------------------------------------------
# Smart matching models
# ---------------------------------------------------------------------------
@dataclass
class DimensionScore:
    """Score for a single matching dimension."""

    name: str
    score: int  # 0-100
    weight: int  # percentage weight
    detail: str = ""

    @property
    def weighted_contribution(self) -> float:
        return (self.score * self.weight) / 100.0


@dataclass
class GapItem:
    """A single gap or improvement suggestion for a job."""

    category: str  # critical_skill | proficiency | project | experience | domain | soft_skill
    description: str
    suggestion: str = ""


@dataclass
class GapAnalysis:
    """Gap analysis and improvement suggestions for a single job."""

    critical_skill_gaps: List[str] = field(default_factory=list)
    proficiency_gaps: List[str] = field(default_factory=list)
    project_gaps: List[str] = field(default_factory=list)
    experience_gaps: List[str] = field(default_factory=list)
    domain_gaps: List[str] = field(default_factory=list)
    soft_skill_gaps: List[str] = field(default_factory=list)
    improvement_suggestions: List[str] = field(default_factory=list)

    @property
    def has_gaps(self) -> bool:
        return bool(
            self.critical_skill_gaps
            or self.proficiency_gaps
            or self.project_gaps
            or self.experience_gaps
            or self.domain_gaps
            or self.soft_skill_gaps
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MatchResult:
    """The output of the semantic matching layer for a single job."""

    job: JobPosting
    score: int = 0  # 0-100
    justification: str = ""
    is_ghost: bool = False
    ghost_reasons: List[GhostFlag] = field(default_factory=list)
    # --- Smart-matching fields ---
    dimension_scores: List[DimensionScore] = field(default_factory=list)
    selection_probability: str = ""  # High | Medium | Low
    confidence: str = ""  # High | Medium | Low
    key_strengths: List[str] = field(default_factory=list)
    verdict: str = ""
    gap_analysis: Optional[GapAnalysis] = None

    @property
    def score_percent(self) -> int:
        return max(0, min(100, int(self.score)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.job.title,
            "company": self.job.company,
            "platform": self.job.platform,
            "score": self.score_percent,
            "justification": self.justification,
            "url": self.job.url,
            "is_ghost": self.is_ghost,
            "ghost_reasons": [r.reason for r in self.ghost_reasons],
            "location": self.job.location,
            "salary_text": self.job.salary_text,
            "salary_min_lpa": self.job.salary_min_lpa,
            "salary_max_lpa": self.job.salary_max_lpa,
            "salary_source": self.job.salary_source,
            "company_rating": self.job.company_rating,
            "company_rating_scale": self.job.company_rating_scale,
            "company_rating_source": self.job.company_rating_source,
            "selection_probability": self.selection_probability,
            "confidence": self.confidence,
            "key_strengths": self.key_strengths,
            "verdict": self.verdict,
            "dimension_scores": [
                {"name": d.name, "score": d.score, "weight": d.weight, "detail": d.detail}
                for d in self.dimension_scores
            ],
            "gap_analysis": self.gap_analysis.to_dict() if self.gap_analysis else None,
        }


@dataclass
class ScrapeResult:
    """Aggregate result returned by a platform scraper."""

    platform: str
    jobs: List[JobPosting] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)