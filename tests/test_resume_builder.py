import io
import unittest

from docx import Document

from core.resume_builder import (
    apply_changes,
    file_stem,
    letter_docx,
    parse_resume,
    resume_docx,
    resume_pdf,
    review_proposals,
)
from utils.file_parser import extract_text_from_bytes

RESUME = """Asha Rao
Bengaluru | asha@example.com
SUMMARY
Backend engineer with 5 years of experience.
Technical Skills:
Python, Django, C++, PostgreSQL
WORK EXPERIENCE
Senior Engineer, Paywave (2022 - Present)
• Built a settlement service in Python that handles 1,200,000 payments a day for ₹40 crore in
transactions
• Led 4 engineers
EDUCATION
B.Tech, VTU, 2019"""
JOB = "Backend Engineer. We use Python, Kafka and Kubernetes to handle 5 million payments."


def review(**data):
    return review_proposals(parse_resume(RESUME), RESUME, JOB, data)


class ParseTests(unittest.TestCase):
    def test_sections_bullets_and_wrapped_lines(self) -> None:
        resume = parse_resume(RESUME)
        self.assertEqual((resume.name, resume.contact), ("Asha Rao", ["Bengaluru | asha@example.com"]))
        self.assertEqual([s.kind for s in resume.sections], ["summary", "skills", "experience", "education"])
        self.assertTrue(resume.bullets()[1].text.endswith("₹40 crore in transactions"))
        self.assertEqual(resume.bullets()[2].text, "Led 4 engineers")

    def test_no_words_are_lost(self) -> None:
        output = extract_text_from_bytes(resume_pdf(parse_resume(RESUME)), "r.pdf").lower()
        for word in RESUME.lower().replace("•", " ").replace(":", " ").split():
            self.assertIn(word, output)

    def test_word_lists_and_tables_are_read_in_order(self) -> None:
        document = Document()
        document.sections[0].header.paragraphs[0].text = "Asha Rao"
        document.add_paragraph("Experience")
        document.add_table(1, 1).cell(0, 0).text = "Engineer, Paywave"
        document.add_paragraph("Led 4 engineers", style="List Bullet")
        output = io.BytesIO()
        document.save(output)
        self.assertEqual(
            [l for l in extract_text_from_bytes(output.getvalue(), "r.docx").splitlines() if l],
            ["Asha Rao", "Experience", "Engineer, Paywave", "• Led 4 engineers"],
        )


class TruthfulnessTests(unittest.TestCase):
    def test_invented_figures_and_skills_are_dropped(self) -> None:
        for text in (
            "Led 12 engineers",
            "Led 4 engineers, cutting costs 30%",
            "Led 4 engineers building Kafka pipelines",
            "Led 4 engineers and doubled throughput",
        ):
            result = review(rewrites=[{"n": 2, "text": text}])
            self.assertEqual((result.changes, result.rejected), ([], 1), text)

    def test_honest_rewording_is_kept(self) -> None:
        result = review(rewrites=[{"n": "2", "text": "Managed 4 engineers on Python services"}, {"n": 99, "text": "x"}, "junk"])
        self.assertEqual([c.after for c in result.changes], ["Managed 4 engineers on Python services"])

    def test_sentence_starts_and_plurals_are_not_mistaken_for_skills(self) -> None:
        result = review_proposals(
            parse_resume(RESUME), RESUME + " REST APIs", "Proven API skills",
            {"summary": "Backend engineer. Proven API builder in Python."},
        )
        self.assertEqual((len(result.changes), result.rejected), (1, 0))

    def test_other_new_claims_are_pointed_out(self) -> None:
        result = review(rewrites=[
            {"n": 1, "text": "Engineered a Python settlement service handling 1,200,000 payments daily with robust authentication"},
            {"n": 2, "text": "Managed a team of 4 engineers"},
        ])
        self.assertEqual([c.new_words for c in result.changes], [["robust", "authentication"], []])

    def test_skills_must_be_in_the_resume(self) -> None:
        result = review(skills=["Python", "C++", "Kafka", "C"], missing_keywords=["Kafka", "Python", "Haskell"])
        self.assertEqual(result.changes[0].after, "Python, C++")
        self.assertEqual(result.missing_keywords, ["Kafka"])

    def test_empty_answer_changes_nothing(self) -> None:
        self.assertEqual(review().changes, [])


class OutputTests(unittest.TestCase):
    def test_only_accepted_changes_are_used(self) -> None:
        result = review(summary="Backend engineer focused on payments.", skills=["Python"],
                        rewrites=[{"n": 2, "text": "Managed 4 engineers"}])
        untouched = apply_changes(result, [])
        self.assertEqual(untouched, result.resume)
        changed = apply_changes(result, ["summary", "2"])
        self.assertEqual(changed.sections[0].lines[0].text, "Backend engineer focused on payments.")
        self.assertEqual(changed.bullets()[2].text, "Managed 4 engineers")
        self.assertNotIn("Key Skills", [s.title for s in changed.sections])
        self.assertEqual(result.resume.bullets()[2].text, "Led 4 engineers")  # original intact

    def test_files_open_and_contain_the_resume(self) -> None:
        resume = parse_resume(RESUME)
        for data, name in ((resume_docx(resume), "r.docx"), (resume_pdf(resume), "r.pdf")):
            text = extract_text_from_bytes(data, name)
            self.assertIn("Led 4 engineers", text)
            self.assertIn("₹40 crore", text)
            # What an employer's system would read back has the same structure.
            self.assertEqual([s.kind for s in parse_resume(text).sections], [s.kind for s in resume.sections])
        self.assertIn("Dear team", extract_text_from_bytes(letter_docx("Dear team\n\nBye\x0b"), "l.docx"))

    def test_file_names_are_safe(self) -> None:
        self.assertEqual(file_stem("Asha Rao", "SDE/2", "../Acme"), "Asha-Rao-SDE-2-Acme")
        self.assertEqual(file_stem("", "अ"), "resume")


if __name__ == "__main__":
    unittest.main()
