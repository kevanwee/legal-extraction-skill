"""Behaviour of the span helper: values are only accepted when they trace to exact saved text."""
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "source-span-extraction" / "scripts" / "spans.py"
CONTRACT = ("SYNTHETIC SUPPLY AGREEMENT\n\n12. Governing law\nThis Agreement is governed by the laws of\n"
            "Singapore.\n\n13. Notices\nNotice may be given by email. Notice is deemed received on the next "
            "Business Day.\n\n14. Term\nThis Agreement commences on 1st January 2026.\n")

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def make_docx(path):
    """A small synthetic Word contract whose clause numbers exist only in its styles."""
    def run(text, tag="t"):
        return f"<w:r><w:{tag}>{text}</w:{tag}></w:r>"

    def para(text, level=None):
        style = f'<w:pPr><w:pStyle w:val="L{level}"/></w:pPr>' if level is not None else ""
        return f"<w:p>{style}{run(text)}</w:p>"

    def part(root, body):
        return f'<w:{root} xmlns:w="{W}">{body}</w:{root}>'

    deleted = '<w:rPr><w:del w:id="9" w:author="Beta"/></w:rPr></w:pPr>'
    struck = (para("", 1).replace("</w:pPr>", deleted).replace("<w:r><w:t></w:t></w:r>", "")
              .replace("</w:p>", f'<w:del>{run("Struck clause.", "delText")}</w:del></w:p>'))
    body = (para("SYNTHETIC SERVICES AGREEMENT") + para("between Alpha Pte. Ltd. and Beta Ltd.")
            + para("Liability", 0)
            + struck
            + para("The aggregate liability of each party shall not exceed the Fees paid.", 1)
            + f'<w:p>{run("Kept words.")}<w:del>{run("Deleted words.", "delText")}</w:del></w:p>')
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="L{i}"><w:name w:val="L{i}"/><w:pPr><w:numPr>'
        f'<w:ilvl w:val="{i}"/><w:numId w:val="1"/></w:numPr></w:pPr></w:style>' for i in (0, 1))
    levels = "".join(
        f'<w:lvl w:ilvl="{i}"><w:start w:val="{start}"/><w:numFmt w:val="decimal"/>'
        f'<w:lvlText w:val="{text}"/></w:lvl>'
        for i, start, text in ((0, 7, "%1."), (1, 1, "%1.%2")))
    numbering = (f'<w:abstractNum w:abstractNumId="0">{levels}</w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", part("document", f"<w:body>{body}</w:body>"))
        z.writestr("word/styles.xml", part("styles", styles))
        z.writestr("word/numbering.xml", part("numbering", numbering))
        z.writestr("word/footnotes.xml",
                   part("footnotes", f"<w:footnote>{para('A side note.')}</w:footnote>"))
    return path


class SpanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.run_dir = base / "run"
        (base / "contract.txt").write_text(CONTRACT, encoding="utf-8")
        (base / "fields.json").write_text(json.dumps([
            {"name": "governing_law", "description": "Law governing the agreement"},
            {"name": "commencement_date", "description": "Date the agreement starts"},
            {"name": "arbitration_seat", "description": "Seat of arbitration, if any"},
        ]), encoding="utf-8")
        self.call("init", self.run_dir, "--fields", base / "fields.json")
        self.call("add-source", self.run_dir, base / "contract.txt", "--id", "D1", "--title", "Synthetic supply agreement")

    def call(self, *args, expect=0):
        process = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)
        self.assertEqual(process.returncode, expect, process.stdout + process.stderr)
        return json.loads(process.stdout)

    def record_all(self):
        self.call("record", self.run_dir, "--field", "governing_law", "--status", "found", "--value", "Singapore",
                  "--quote", "D1", "governed by the laws of Singapore")
        self.call("record", self.run_dir, "--field", "commencement_date", "--status", "found", "--value", "2026-01-01",
                  "--quote", "D1", "commences on 1st January 2026", "--note", "Normalised from the written date.")
        self.call("record", self.run_dir, "--field", "arbitration_seat", "--status", "not-found",
                  "--note", "Read clauses 1-14; no arbitration clause.")

    def test_quote_across_a_line_break_binds_exact_offsets(self):
        entry = self.call("record", self.run_dir, "--field", "governing_law", "--status", "found", "--value", "Singapore",
                          "--quote", "D1", "governed by the laws of Singapore")["entry"]
        span = entry["spans"][0]
        self.assertEqual(CONTRACT[span["start"]:span["end"]], span["text"])
        self.assertIn("\n", span["text"])  # the source's own line break is preserved, not normalised away

    def test_complete_record_passes_and_exports_the_contract_shape(self):
        self.record_all()
        self.assertEqual(self.call("check", self.run_dir)["status"], "pass")
        exported = self.call("export", self.run_dir)
        self.assertEqual(exported["check"]["status"], "pass")
        self.assertEqual({v["status"] for v in exported["values"]}, {"found", "not-found"})
        self.assertTrue(exported["limitations"])

    def test_words_absent_from_the_source_are_refused(self):
        error = self.call("record", self.run_dir, "--field", "governing_law", "--status", "found", "--value", "England",
                          "--quote", "D1", "governed by the laws of England", expect=2)
        self.assertIn("not found", error["error"])

    def test_repeated_words_need_an_explicit_occurrence(self):
        error = self.call("record", self.run_dir, "--field", "governing_law", "--status", "found", "--value", "x",
                          "--quote", "D1", "Notice", expect=2)
        self.assertIn("occur 3 times", error["error"])  # "Notices", "Notice may", "Notice is"

    def test_unaddressed_field_and_unexplained_derived_value_fail(self):
        self.call("record", self.run_dir, "--field", "commencement_date", "--status", "found", "--value", "2026-01-01",
                  "--quote", "D1", "commences on 1st January 2026")
        result = self.call("check", self.run_dir, expect=1)
        joined = " ".join(result["errors"])
        self.assertIn("governing_law: not addressed", joined)
        self.assertIn("explaining the derivation", joined)

    def test_changed_source_or_edited_span_fails(self):
        self.record_all()
        record = json.loads((self.run_dir / "run.json").read_text(encoding="utf-8"))
        record["values"][0]["spans"][0]["start"] += 1
        (self.run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertIn("does not match", " ".join(self.call("check", self.run_dir, expect=1)["errors"]))
        text = next((self.run_dir / "sources" / "D1").iterdir())
        text.write_text(CONTRACT.replace("Singapore", "England"), encoding="utf-8")
        self.assertIn("changed since it was added", " ".join(self.call("check", self.run_dir, expect=1)["errors"]))

    def test_not_found_without_note_and_ambiguous_with_one_span_fail(self):
        self.call("record", self.run_dir, "--field", "arbitration_seat", "--status", "not-found")
        self.call("record", self.run_dir, "--field", "governing_law", "--status", "ambiguous", "--value", "?",
                  "--quote", "D1", "laws of", "--note", "Two candidate clauses.")
        joined = " ".join(self.call("check", self.run_dir, expect=1)["errors"])
        self.assertIn("not-found needs a note", joined)
        self.assertIn("ambiguous needs at least two spans", joined)

    def test_word_source_is_read_directly_with_the_numbers_word_shows(self):
        contract = make_docx(Path(self.tmp.name) / "client.docx")
        added = self.call("add-source", self.run_dir, contract, "--id", "D2", "--title", "Client contract")
        self.assertIn("SYNTHETIC SERVICES AGREEMENT", added["opening"])
        self.assertIn("Alpha Pte. Ltd.", added["opening"])
        self.assertIn("automatic numbering", added["source"]["transformation"])
        self.assertIn("footnotes", " ".join(added["not_read"]))
        self.assertIn("footnotes", " ".join(self.call("export", self.run_dir)["limitations"]))
        entry = self.call("record", self.run_dir, "--field", "governing_law", "--status", "found", "--value", "x",
                          "--quote", "D2", "7.1 The aggregate liability", "--note", "test")["entry"]
        self.assertEqual(entry["spans"][0]["doc_id"], "D2")

    def test_text_a_reader_cannot_see_is_reported_with_the_limitations(self):
        contract = make_docx(Path(self.tmp.name) / "client.docx")
        hidden = Path(self.tmp.name) / "hidden.docx"
        with zipfile.ZipFile(contract) as source, zipfile.ZipFile(hidden, "w") as z:
            for name in source.namelist():
                z.writestr(name, source.read(name).decode().replace(
                    "<w:r><w:t>Kept words.", "<w:r><w:rPr><w:vanish/></w:rPr><w:t>Kept words."))
        plain = Path(self.tmp.name) / "plain.txt"
        plain.write_text("The Supplier shall inde\u200bmnify the Customer.", encoding="utf-8")
        for number, (path, quoted) in enumerate(((hidden, "Kept words."), (plain, "u200b")), 2):
            added = self.call("add-source", self.run_dir, path, "--id", f"D{number}", "--title", "x")
            self.assertIn(quoted, " ".join(n for n in added["not_read"] if n.startswith("WARNING")))
        self.assertIn("Kept words.", " ".join(self.call("export", self.run_dir)["limitations"]))

    def test_a_file_inside_an_installed_skill_is_refused_as_a_source(self):
        folder = Path(self.tmp.name) / ".claude" / "skills" / "other" / "examples"
        folder.mkdir(parents=True)
        (folder / "sample-msa.md").write_text(CONTRACT, encoding="utf-8")
        error = self.call("add-source", self.run_dir, folder / "sample-msa.md", "--id", "D2", "--title", "x", expect=2)
        self.assertIn("installed skill", error["error"])
        self.assertFalse((self.run_dir / "sources" / "D2").exists())

    def test_a_refused_source_can_be_added_again(self):
        broken = Path(self.tmp.name) / "broken.docx"
        broken.write_bytes(b"nope")
        self.call("add-source", self.run_dir, broken, "--id", "D2", "--title", "x", expect=2)
        make_docx(broken)
        self.call("add-source", self.run_dir, broken, "--id", "D2", "--title", "x")


if __name__ == "__main__":
    unittest.main()
