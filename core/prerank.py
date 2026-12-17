"""Fast, local (no-LLM) relevance ranking.

Employer boards return every open role at a company, and the LLM scorer is the
slowest and most expensive step, so jobs are first ranked locally:

* ``title_relevance`` - does the job title match the candidate's target titles
  or skills (with common synonym normalisation, e.g. developer ~ engineer)?
* ``location_matches`` - is the job in the candidate's preferred location, or
  remote in a compatible region?
* ``prerank_score`` - title relevance plus skill overlap with the description,
  used to choose which jobs receive a deep LLM evaluation.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Sequence, Set

from core.models import JobPosting, UserProfile

_STOPWORDS = {
    "and", "or", "the", "a", "an", "of", "for", "in", "at", "to", "with", "on",
    "i", "ii", "iii", "iv", "jr", "sr",
}
# Seniority words describe level, not role; they must not drive title matches.
_LEVEL_WORDS = {
    "senior", "junior", "lead", "principal", "staff", "head", "associate",
    "intern", "trainee", "fresher", "entry", "mid", "level",
}
_SYNONYMS = {
    "developer": "engineer",
    "dev": "engineer",
    "programmer": "engineer",
    "swe": "engineer",
    "sde": "engineer",
    "js": "javascript",
    "reactjs": "react",
    "nodejs": "node",
    "golang": "go",
    "ml": "machine-learning",
    "ai": "artificial-intelligence",
    "k8s": "kubernetes",
    "devops": "devops",
    "frontend": "front-end",
    "backend": "back-end",
    "fullstack": "full-stack",
}
# Two-word phrases normalised to one token before tokenising.
_PHRASES = {
    "machine learning": "machine-learning",
    "artificial intelligence": "artificial-intelligence",
    "front end": "front-end",
    "back end": "back-end",
    "full stack": "full-stack",
    "data scientist": "data-scientist",
    "data science": "data-scientist",
}

_CITY_ALIASES = {
    "bengaluru": {"bengaluru", "bangalore"},
    "bangalore": {"bengaluru", "bangalore"},
    "gurugram": {"gurugram", "gurgaon"},
    "gurgaon": {"gurugram", "gurgaon"},
    "mumbai": {"mumbai", "bombay"},
    "delhi": {"delhi", "new delhi", "ncr"},
    "new delhi": {"delhi", "new delhi", "ncr"},
    "ncr": {"delhi", "new delhi", "ncr", "gurugram", "gurgaon", "noida"},
    "chennai": {"chennai", "madras"},
}
_INDIAN_CITIES = {
    "bengaluru", "bangalore", "mumbai", "pune", "hyderabad", "chennai", "delhi",
    "new delhi", "ncr", "gurugram", "gurgaon", "noida", "kolkata", "ahmedabad",
    "jaipur", "kochi", "coimbatore", "indore", "chandigarh",
}
_GLOBAL_REMOTE = ("anywhere", "worldwide", "global", "apac", "asia")


def tokenize(text: str) -> List[str]:
    text = (text or "").lower()
    for phrase, token in _PHRASES.items():
        text = text.replace(phrase, token)
    tokens = re.findall(r"[a-z0-9+#.\-]+", text)
    out = []
    for tok in tokens:
        tok = tok.strip(".-")
        if not tok or tok in _STOPWORDS:
            continue
        out.append(_SYNONYMS.get(tok, tok))
    return out


def _role_tokens(text: str) -> Set[str]:
    return {t for t in tokenize(text) if t not in _LEVEL_WORDS}


# Role nouns shared by many unrelated jobs ("Product Manager" vs "Engineering
# Manager"). They count for less than the words that say what the job is.
_GENERIC_ROLE_WORDS = {
    "engineer", "manager", "analyst", "specialist", "consultant", "executive",
    "officer", "architect", "designer", "scientist", "administrator", "coordinator",
    "representative", "partner", "director", "assistant", "technician", "member",
}
_GENERIC_WEIGHT = 0.4


def _weight(token: str) -> float:
    return _GENERIC_WEIGHT if token in _GENERIC_ROLE_WORDS else 1.0


# Many companies advertise back-end, full-stack and language-specific roles
# under a catch-all title.
_CATCH_ALL_TITLE = re.compile(
    r"\bsoftware (?:development )?(?:engineer|developer)\b|\b(?:sde|swe|mts)\b|\bmember of technical staff\b",
    re.I,
)
_CATCH_ALL_RELEVANCE = 0.6
_SOFTWARE_WORDS = {
    "software", "back-end", "front-end", "full-stack", "web", "api", "application",
    "python", "java", "javascript", "typescript", "go", "node", "node.js", "react", "angular",
    "django", "ruby", "rails", "php", "laravel", "c++", "c#", ".net", "net", "rust", "scala", "kotlin",
}
# Words that make a catch-all title a different job unless the candidate asked for it.
_SPECIALTIES = {
    "front-end", "ui", "back-end", "full-stack", "mobile", "android", "ios", "macos", "windows",
    "devops", "devsecops", "sre", "reliability", "kernel", "firmware", "embedded", "hardware",
    "test", "testing", "qa", "quality", "sdet", "sap", "salesforce", "security", "network",
    "networking", "machine-learning", "artificial-intelligence", "data", "graphics", "robotics",
    "manager", "automotive", "autosar",
}


def _catch_all_fits(title: str, title_tokens: Set[str], kw_tokens: Set[str]) -> bool:
    """Whether a generic software title could be the specific role wanted."""
    if "engineer" not in kw_tokens or not kw_tokens & _SOFTWARE_WORDS:
        return False
    if not _CATCH_ALL_TITLE.search(title):
        return False
    wanted = set(kw_tokens)
    if wanted & {"back-end", "front-end"}:
        wanted.add("full-stack")
    elif not wanted & _SPECIALTIES:
        wanted |= {"back-end", "full-stack"}  # e.g. "Python Developer"
    specialties = title_tokens & _SPECIALTIES
    return not specialties or bool(specialties & wanted)


def title_relevance(title: str, keywords: Sequence[str], skills: Sequence[str] = ()) -> float:
    """Return 0..1: the best weighted fraction of any keyword's role words in the title.

    Generic role nouns (engineer, manager, ...) weigh less than distinctive
    words, so "Engineering Manager" is a weak match for "Product Manager"
    while "Senior Backend Developer" fully matches "Backend Engineer". A
    specific skill in the title (e.g. "Python" in "Python Engineer") also
    counts as a strong match, and a catch-all title ("Software Engineer II")
    as a fair one for any software role.
    """
    title_tokens = _role_tokens(title)
    if not title_tokens:
        return 0.0
    best = 0.0
    for kw in keywords:
        kw_tokens = _role_tokens(kw)
        if not kw_tokens:
            continue
        total = sum(_weight(t) for t in kw_tokens)
        matched = sum(_weight(t) for t in kw_tokens & title_tokens)
        best = max(best, matched / total)
        if best < _CATCH_ALL_RELEVANCE and _catch_all_fits(title, title_tokens, kw_tokens):
            best = _CATCH_ALL_RELEVANCE
    for skill in skills:
        skill_tokens = _role_tokens(skill) - _GENERIC_ROLE_WORDS
        if skill_tokens and skill_tokens <= title_tokens:
            best = max(best, 0.75)
    return round(best, 2)


def _expand_location_terms(preferred: str) -> tuple[Set[str], Set[str]]:
    """Split a preference like "Bengaluru or Remote" into city and country terms."""
    parts = re.split(r",|/|\bor\b|\band\b|\|", (preferred or "").lower())
    cities: Set[str] = set()
    countries: Set[str] = set()
    for part in parts:
        part = part.strip()
        if not part or part == "remote":
            continue
        part = part.replace("remote", "").strip(" ()-")
        if not part:
            continue
        if part == "india":
            countries.add("india")
            continue
        cities |= _CITY_ALIASES.get(part, {part})
        if part in _INDIAN_CITIES:
            countries.add("india")
    return cities, countries


def is_india_preference(preferred: str) -> bool:
    """Whether a location preference points at India (a city or the country)."""
    _, countries = _expand_location_terms(preferred)
    return "india" in countries


def _mentions_place(location: str, places: Iterable[str]) -> bool:
    """Whole-word match, so "India" is not found in "Indianapolis"."""
    return any(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", location) for p in places)


def location_matches(
    job_location: str, is_remote: bool, preferred: str, include_remote: bool = True
) -> bool:
    """Whether a job's location is compatible with the candidate's preference."""
    preferred = (preferred or "").strip()
    if not preferred:
        return True
    loc = (job_location or "").lower()
    wants_remote = "remote" in preferred.lower()
    cities, countries = _expand_location_terms(preferred)

    if _mentions_place(loc, cities) or (not cities and _mentions_place(loc, countries)):
        return True
    remote = is_remote or "remote" in loc
    if remote and (wants_remote or include_remote):
        if not cities and not countries:
            return True  # plain "Remote": any remote role
        return _mentions_place(loc, countries | set(_GLOBAL_REMOTE))
    return False


def skill_overlap(description: str, skills: Iterable[str]) -> float:
    """Fraction of the candidate's skills mentioned in the job description."""
    skills = [s for s in skills if s and s.strip()]
    if not skills:
        return 0.0
    desc_tokens = set(tokenize(description))
    hits = 0
    for skill in skills:
        tokens = set(tokenize(skill))
        if tokens and tokens <= desc_tokens:
            hits += 1
    return hits / len(skills)


_JUNIOR_TITLE = re.compile(r"\b(intern|internship|new grad|graduate|trainee|fresher|junior|jr\.?|entry[- ]level|apprentice)\b", re.I)
_SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|head|director|architect|vp|distinguished)\b", re.I)


def seniority_fit(title: str, profile: UserProfile) -> float:
    """Multiplier (0.4..1.0) penalising titles far from the candidate's level."""
    level = (profile.seniority_level or "").lower()
    years = profile.years_of_experience or 0
    experienced = level in {"senior", "lead", "architect", "manager"} or years >= 5
    early = level == "junior" or (not level and 0 < years < 2)
    if experienced and _JUNIOR_TITLE.search(title or ""):
        return 0.4
    if early and _SENIOR_TITLE.search(title or ""):
        return 0.6
    return 1.0


def prerank_score(job: JobPosting, profile: UserProfile, keywords: Sequence[str]) -> float:
    """0..100 local relevance used to pick jobs for deep LLM scoring."""
    title = title_relevance(job.title, keywords, profile.core_skills)
    skills = skill_overlap(f"{job.title} {job.description}", profile.core_skills)
    verified_bonus = 0.1 if job.source_type == "employer" else 0.0
    raw = min(1.0, 0.6 * title + 0.3 * skills + verified_bonus)
    return round(100 * raw * seniority_fit(job.title, profile), 1)


def rank_jobs(
    jobs: List[JobPosting],
    profile: UserProfile,
    keywords: Sequence[str],
    max_per_company: int = 0,
) -> List[JobPosting]:
    """Sort jobs by ``prerank_score`` (stored in raw_metadata) descending.

    ``max_per_company`` (0 = unlimited) keeps one large employer from
    crowding every other company out of the shortlist.
    """
    for job in jobs:
        job.raw_metadata["prerank"] = prerank_score(job, profile, keywords)
    ranked = sorted(jobs, key=lambda j: j.raw_metadata["prerank"], reverse=True)
    if not max_per_company:
        return ranked
    counts: dict = {}
    kept = []
    for job in ranked:
        company = (job.company or "").lower()
        counts[company] = counts.get(company, 0) + 1
        if counts[company] <= max_per_company:
            kept.append(job)
    return kept


def diversified_shortlist(
    ranked: List[JobPosting], size: int, max_per_company: int = 3
) -> tuple[List[JobPosting], List[JobPosting]]:
    """Split ranked jobs into a company-diverse shortlist and the remainder.

    Jobs over the per-company cap are only used to fill the shortlist when
    there are not enough other companies; nothing is discarded.
    """
    shortlist: List[JobPosting] = []
    overflow: List[JobPosting] = []
    counts: dict = {}
    for job in ranked:
        company = (job.company or "").lower()
        if len(shortlist) < size and counts.get(company, 0) < max_per_company:
            counts[company] = counts.get(company, 0) + 1
            shortlist.append(job)
        else:
            overflow.append(job)
    while len(shortlist) < size and overflow:
        shortlist.append(overflow.pop(0))
    return shortlist, overflow
