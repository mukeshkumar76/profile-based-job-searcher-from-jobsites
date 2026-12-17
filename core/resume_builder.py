"""Tailored, ATS-friendly resumes built from the candidate's own resume.

The original text is kept word for word. The AI may only propose a summary, an
ordering of skills, and new wording for individual bullets, and every proposal
is checked against the resume: one that brings in a figure or a skill the
resume does not contain is discarded, and any other new wording is pointed out
and left for the user to approve. The user picks which proposals to use.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional, Set

from config import PROJECT_ROOT
from core.prerank import tokenize

FONT_DIR = PROJECT_ROOT / "data" / "fonts"

# ---------------------------------------------------------------------------
# Reading the resume's structure
# ---------------------------------------------------------------------------
_BULLET = re.compile(r"^\s*(?:[•●▪◦‣⁃➢❖·*–—-]|\(cid:\d+\))\s*(?=\S)")
_SECTION_WORDS = {
    "summary": r"(?:professional |career |executive )?(?:summary|profile|objective)|about(?: me)?",
    "skills": r"(?:key |technical |core |professional )?(?:skills?|competenc(?:y|ies)|technologies)"
              r"(?: (?:summary|set|&|and) ?(?:tools|technologies|expertise)?)?|tech(?:nical)? stack|areas of expertise",
    "experience": r"(?:work|professional|employment|relevant|career|industry)? ?(?:experience|history|employment)",
    "projects": r"(?:key |personal |academic |major |selected |professional )?projects?(?: (?:experience|details))?",
    "education": r"education(?:al)?(?: (?:qualifications?|background|details))?|academics?|academic (?:qualifications?|background)"
                 r"|qualifications?",
    "other": r"certifications?(?: (?:and|&) \w+)?|licen[sc]es?|(?:key )?achievements?|awards?(?: (?:and|&) \w+)?|honou?rs"
             r"|publications?|languages?|interests?|hobbies|volunteer(?:ing)?(?: experience)?|extra[- ]?curricular(?: activities)?"
             r"|personal (?:details|information)|declaration|references|courses?|trainings?|patents?|activities",
}
_SECTIONS = [(kind, re.compile(pattern, re.I)) for kind, pattern in _SECTION_WORDS.items()]


@dataclass
class Line:
    text: str
    bullet: bool = False


@dataclass
class Section:
    title: str
    kind: str = "other"
    lines: List[Line] = field(default_factory=list)


@dataclass
class Resume:
    name: str = ""
    contact: List[str] = field(default_factory=list)
    sections: List[Section] = field(default_factory=list)

    def bullets(self) -> Dict[int, Line]:
        """Every experience/project point, numbered from 1 for the AI. Some
        resumes use plain sentences instead of bullets, so those count too."""
        found = [
            line for section in self.sections if section.kind in ("experience", "projects")
            for line in section.lines if line.bullet or len(line.text) > 70
        ]
        return dict(enumerate(found, start=1))

    def section_text(self, kind: str) -> str:
        return "\n".join(l.text for s in self.sections if s.kind == kind for l in s.lines)


# "2019 - 2022", "Jan 2021 to Present": the line names a job, so it is never the
# rest of the bullet above it.
_DATE_RANGE = re.compile(
    r"\b(?:19|20)\d{2}\b\W{0,3}(?:-|–|—|to)\W{0,3}(?:[a-z]{3,9}\.?,? ?'?|\d{1,2}/)?"
    r"(?:(?:19|20)\d{2}|present|current|now|till date|date)\b", re.I
)


def _section_kind(line: str) -> Optional[str]:
    title = re.sub(r"\s+", " ", line.strip(" :-_–—|")).strip()
    if not title or len(title) > 45:
        return None
    # Letter-spaced headings: "E X P E R I E N C E"
    if re.fullmatch(r"(?:\w )+\w", title):
        title = title.replace(" ", "")
    for kind, pattern in _SECTIONS:
        if pattern.fullmatch(title):
            return kind
    return None


def parse_resume(text: str) -> Resume:
    """Split resume text into sections and bullets without changing any wording."""
    raw = [re.sub(r"[ \t ]+", " ", l).strip() for l in (text or "").splitlines()]
    resume = Resume()
    if not any(raw):
        return resume
    full_width = max(len(l) for l in raw)
    section: Optional[Section] = None
    intro: List[str] = []
    previous_raw = ""
    for line in raw:
        if not line:
            previous_raw = ""
            continue
        kind = None if _BULLET.match(line) else _section_kind(line)
        if kind:
            section = Section(line.strip(" :-_|"), kind)
            resume.sections.append(section)
        elif section is None:
            intro.append(line)
        elif _BULLET.match(line):
            section.lines.append(Line(_BULLET.sub("", line, count=1), bullet=True))
        else:
            last = section.lines[-1] if section.lines else None
            # PDFs break long sentences over several lines; join them again.
            wrapped = (
                last is not None
                and previous_raw != ""
                and (last.bullet or section.kind == "summary")
                and (line[0].islower() or not _DATE_RANGE.search(line))
                and not last.text.endswith((".", "!", "?"))
                and (line[0].islower() or len(previous_raw) >= 0.85 * full_width)
            )
            if wrapped:
                last.text += ("" if last.text.endswith("-") and line[0].islower() else " ") + line
            else:
                section.lines.append(Line(line))
        previous_raw = line
    if intro:
        resume.name = intro[0]
        contact = [l for l in intro[1:] if len(l) <= 120]
        resume.contact = contact[:5]
        # A paragraph above the first heading is an untitled summary.
        rest = [l for l in intro[1:] if l not in resume.contact]
        if rest:
            resume.sections.insert(0, Section("Summary", "summary", [Line(" ".join(rest))]))
    return resume


# ---------------------------------------------------------------------------
# Checking the AI's proposals
# ---------------------------------------------------------------------------
@dataclass
class Change:
    """One proposed edit the user can accept or reject."""

    id: str  # "summary", "skills" or the bullet number
    label: str
    before: str
    after: str
    new_words: List[str] = field(default_factory=list)  # claims the user must confirm


@dataclass
class TailoredResume:
    resume: Resume
    changes: List[Change] = field(default_factory=list)
    missing_keywords: List[str] = field(default_factory=list)
    rejected: int = 0


def _numbers(text: str) -> Set[str]:
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,.]*", text)}


_NUMBER_WORDS = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|dozens?|hundreds?|thousands?|millions?|billions?|"
    r"lakhs?|crores?|double[ds]?|tripl(?:e|ed)|halv(?:e|ed)|percent)\b", re.I
)


def _adds_facts(proposal: str, source: str, resume_text: str, job_text: str) -> bool:
    """Whether ``proposal`` states a figure not in ``source``, or a name or
    skill that comes from the job advert rather than from the resume."""
    if _numbers(proposal) - _numbers(source):
        return True
    said = {w.lower() for w in _NUMBER_WORDS.findall(proposal)}
    if said - {w.lower() for w in _NUMBER_WORDS.findall(source)}:
        return True
    known = set(tokenize(resume_text))
    singular = {token.rstrip("s") for token in known}  # "API" when the resume says "APIs"
    advert = set(tokenize(job_text))
    words = proposal.split()
    for position, word in enumerate(words):
        tokens = set(tokenize(re.sub(r"[/,;()]", " ", word)))
        # A capital at the start of a sentence says nothing about the word.
        starts_sentence = position == 0 or words[position - 1].endswith((".", "!", "?"))
        looks_like_a_name = re.search(r"[A-Z+#]|\d", word[1:] if starts_sentence else word)
        unknown = {t for t in tokens & advert if t not in known and t.rstrip("s") not in singular}
        if looks_like_a_name and unknown:
            return True
    return False


# Words that describe doing the work, not what was done. Anything else that is
# new in a proposal may be a claim the candidate never made.
_STYLE_WORDS = set(
    """about above across after against along also among around backed because become been before being
    below between both bringing build building built collaborated conducted created daily creating crafted
    cross-functional deliver delivered delivering demonstrated deployed design designed designing develop
    developed developing directed drive driven driving drove during each enabled enabling engineer engineered
    efficient efficiently engineering engineers ensure ensured ensuring established executed executing experience experienced
    expertise facilitated focused focusing from guided handle handled handles handling have helped
    implemented implementing improve improved improving including increased initiated integrated into
    launched leading leverage leveraged leveraging maintained maintaining manage managed managing more
    moving onto optimized optimised optimizing orchestrated over oversaw overseeing owned performed
    powered proficient proven provided providing ran reduce reduced reducing resulting role serve served
    serving skilled specialized specialised specializing spearheaded streamlined strong successfully
    support supported supporting supports team teams that their then these this those through throughout
    under used using utilized utilizing utilising various well were when where which while with within
    without work worked working years zero""".split()
)


def _stem(word: str) -> str:
    return re.sub(r"(?:ations?|ings?|ions?|ers?|ed|es|s|e|ly)$", "", word)[:7]


def new_claims(proposal: str, resume_text: str) -> List[str]:
    """Words in a proposal that neither the resume nor plain style accounts for,
    such as "authentication" in "... with robust authentication"."""
    known = {_stem(w) for w in re.findall(r"[a-z]+", resume_text.lower())}
    found = []
    for word in re.findall(r"[a-z]+(?:-[a-z]+)*", proposal.lower()):
        if word in _STYLE_WORDS:
            continue
        parts = [p for p in word.split("-") if len(p) > 3 and p not in _STYLE_WORDS]
        if any(_stem(p) not in known for p in parts):
            found.append(word)
    return list(dict.fromkeys(found))


def mentions(text: str, phrase: str) -> bool:
    """Whole-word, case-insensitive search that copes with C++, .NET and so on."""
    return bool(re.search(rf"(?<![\w+#]){re.escape(phrase.strip())}(?![\w+#])", text, re.I))


def review_proposals(
    resume: Resume, resume_text: str, job_text: str, data: Dict[str, Any]
) -> TailoredResume:
    """Turn the AI's answer into changes, dropping any that add facts."""
    result = TailoredResume(resume)

    def propose(change_id: str, label: str, before: str, after: str, source: str) -> None:
        after = " ".join(str(after or "").split())
        if not after or after == before:
            return
        if _adds_facts(after, source, resume_text, job_text):
            result.rejected += 1
        else:
            result.changes.append(Change(change_id, label, before, after, new_claims(after, resume_text)))

    propose("summary", "Summary", resume.section_text("summary"), data.get("summary", ""), resume_text)

    skills = [s for s in data.get("skills") or [] if isinstance(s, str) and s.strip()]
    owned = list(dict.fromkeys(s.strip() for s in skills if mentions(resume_text, s)))
    if owned:
        result.changes.append(Change("skills", "Key skills for this role", "", ", ".join(owned[:12])))

    bullets = resume.bullets()
    used: Set[int] = set()
    for item in data.get("rewrites") or []:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("n"))
        except (TypeError, ValueError):
            continue
        if number in bullets and number not in used:
            used.add(number)
            original = bullets[number].text
            propose(str(number), "Bullet", original, _BULLET.sub("", str(item.get("text") or "")), original)

    asked = [k for k in data.get("missing_keywords") or [] if isinstance(k, str) and k.strip()]
    result.missing_keywords = [
        k.strip() for k in asked if not mentions(resume_text, k) and mentions(job_text, k)
    ][:8]
    return result


def apply_changes(tailored: TailoredResume, accepted: Collection[str]) -> Resume:
    """The resume with the accepted changes applied; the original is untouched."""
    changes = {c.id: c.after for c in tailored.changes if c.id in accepted}
    numbers = {id(line): str(n) for n, line in tailored.resume.bullets().items()}
    sections = [
        Section(s.title, s.kind, [
            Line(changes.get(numbers.get(id(l), ""), l.text), l.bullet) for l in s.lines
        ])
        for s in tailored.resume.sections
    ]
    if "skills" in changes:
        sections.insert(0, Section("Key Skills", "skills", [Line(changes["skills"])]))
    if "summary" in changes:
        title = next((s.title for s in sections if s.kind == "summary"), "Summary")
        sections = [s for s in sections if s.kind != "summary"]
        sections.insert(0, Section(title, "summary", [Line(changes["summary"])]))
    elif "skills" in changes:
        # Keep the original summary above the new skills line.
        sections.sort(key=lambda s: s.kind != "summary")
    return Resume(tailored.resume.name, list(tailored.resume.contact), sections)


# ---------------------------------------------------------------------------
# Word and PDF output: one column, standard headings, real text
# ---------------------------------------------------------------------------
def _clean(text: str) -> str:
    """Drop control characters, which are not allowed inside a .docx."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f￾￿]", "", text)


def _new_document():
    from docx import Document
    from docx.shared import Pt

    document = Document()
    style = document.styles["Normal"]
    style.font.name, style.font.size = "Calibri", Pt(10.5)
    style.paragraph_format.space_after = Pt(2)
    for page in document.sections:
        page.left_margin = page.right_margin = Pt(54)
        page.top_margin = page.bottom_margin = Pt(46)
    return document


def _document_bytes(document) -> bytes:
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def resume_docx(resume: Resume) -> bytes:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    document = _new_document()
    document.core_properties.title = _clean(f"{resume.name} - Resume".strip(" -"))
    document.core_properties.author = _clean(resume.name)
    name = document.add_paragraph()
    name.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = name.add_run(_clean(resume.name))
    run.bold, run.font.size = True, Pt(18)
    for line in resume.contact:
        document.add_paragraph(_clean(line)).alignment = WD_ALIGN_PARAGRAPH.CENTER
    for section in resume.sections:
        heading = document.add_heading(_clean(section.title).upper(), level=2)
        heading.paragraph_format.space_before = Pt(10)
        for run in heading.runs:
            run.font.name, run.font.size, run.font.color.rgb = "Calibri", Pt(12), RGBColor(0x1F, 0x2A, 0x44)
        for index, line in enumerate(section.lines):
            if line.bullet:
                document.add_paragraph(_clean(line.text), style="List Bullet")
                continue
            paragraph = document.add_paragraph()
            paragraph.add_run(_clean(line.text)).bold = _is_entry_heading(section, index)
    return _document_bytes(document)


def letter_docx(text: str) -> bytes:
    """A plain Word document, used for cover letters."""
    document = _new_document()
    for paragraph in (text or "").splitlines():
        if paragraph.strip():
            document.add_paragraph(_clean(paragraph.strip())).paragraph_format.space_after = 120_000
    return _document_bytes(document)


def _is_entry_heading(section: Section, index: int) -> bool:
    """A short plain line directly above bullets names a job or project."""
    lines = section.lines
    if section.kind not in ("experience", "projects") or len(lines[index].text) > 110:
        return False
    following = next((l for l in lines[index + 1 : index + 3] if l.bullet), None)
    starts_group = index == 0 or lines[index - 1].bullet
    return following is not None and starts_group


_PDF_SUBSTITUTES = str.maketrans({
    "→": "->", "←": "<-", "✓": "-", "✔": "-", "▪": "-", "": "-",
    "‑": "-", "‐": "-", " ": " ", "​": "", "﻿": "",
})


def resume_pdf(resume: Resume) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=15)
    pdf.set_margins(18, 15, 18)
    pdf.add_font("Noto", "", FONT_DIR / "NotoSans-Regular.ttf")
    pdf.add_font("Noto", "B", FONT_DIR / "NotoSans-Bold.ttf")
    pdf.set_title(f"{resume.name} - Resume".strip(" -"))
    pdf.add_page()

    def write(text: str, size: float = 9.5, bold: bool = False, align: str = "L", indent: float = 0) -> None:
        pdf.set_font("Noto", "B" if bold else "", size)
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(0, size * 0.5, _clean(text).translate(_PDF_SUBSTITUTES), align=align,
                       new_x="LMARGIN", new_y="NEXT")

    write(resume.name, 17, True, "C")
    pdf.ln(1)
    for line in resume.contact:
        write(line, 9, align="C")
    for section in resume.sections:
        pdf.ln(3)
        if pdf.will_page_break(14):  # never leave a heading alone at the bottom
            pdf.add_page()
        pdf.set_text_color(31, 42, 68)
        write(section.title.upper(), 11, True)
        pdf.set_draw_color(150, 158, 175)
        pdf.line(pdf.l_margin, pdf.get_y() + 0.5, pdf.w - pdf.r_margin, pdf.get_y() + 0.5)
        pdf.ln(1.8)
        pdf.set_text_color(0, 0, 0)
        for index, line in enumerate(section.lines):
            if line.bullet:
                top = pdf.get_y()
                if pdf.will_page_break(5):
                    pdf.add_page()
                    top = pdf.get_y()
                pdf.set_font("Noto", "", 9.5)
                pdf.set_xy(pdf.l_margin + 1.5, top)
                pdf.cell(4, 4.75, "•")
                write(line.text, indent=5.5)
            else:
                write(line.text, bold=_is_entry_heading(section, index))
            pdf.ln(0.6)
    return bytes(pdf.output())


def file_stem(*parts: str) -> str:
    """A safe download name such as ``Asha-Rao-Backend-Engineer-Acme``."""
    words = re.sub(r"[^A-Za-z0-9]+", "-", " ".join(str(p) for p in parts if p)).strip("-")
    return words[:80].strip("-") or "resume"
