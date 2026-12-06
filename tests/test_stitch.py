import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import stitch  # noqa: E402

NAV_A = "[← prev](../d/a.md) | [Index](../README.md) | [Next →](../d/b.md)"
A = "# Part A\n\n> *Source Pages: 1 to 2*\n\n" + NAV_A + "\n\n---\n\n## Section Summary\nSummary A.\n\n---\n\nThe bus is shared by two units, which must agree to delay the\nMnemonics © Intel, 1978\n---\n[← x](../d/z.md) | [Next →](../d/b.md)\n"
B = "# Part B\n\n> *Source Pages: 3 to 4*\n\n[← Part A](../d/a.md) | [Index](../README.md)\n\n---\n\n## Section Summary\nSummary B.\n\n---\n\n<!-- Page 3 -->\n\nexecution of an instruction until the bus is free.\n\nSecond paragraph ends here.\n"
C = "# Part C\n\nStandalone text that ends properly.\n"


class MidSentenceTests(unittest.TestCase):
    def test_cases(self):
        self.assertTrue(stitch.ends_mid_sentence(A))
        self.assertFalse(stitch.ends_mid_sentence(B))
        self.assertFalse(stitch.ends_mid_sentence("Text.\n\n> **Figure 2-1. Caption**\n"))
        self.assertFalse(stitch.ends_mid_sentence("Intro\n\n### HEADING\n"))
        self.assertTrue(stitch.ends_mid_sentence("ends with comma,\nPage 4\n"))


class StitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "d"
        self.d.mkdir()
        for n, t in (("a.md", A), ("b.md", B), ("c.md", C)):
            (self.d / n).write_text(t, encoding="utf-8")
        self.files = sorted(self.d.glob("*.md"))
        self.texts = {f: f.read_text(encoding="utf-8") for f in self.files}

    def tearDown(self):
        self.tmp.cleanup()

    def test_sequences_only_when_mid_sentence(self):
        seqs = stitch.plan_sequences(self.files, self.texts)
        self.assertEqual([[p.name for p in s] for s in seqs], [["a.md", "b.md"], ["c.md"]])

    def test_neighbouring_ids_are_not_evidence(self):
        d = Path(self.tmp.name) / "wiki"
        d.mkdir()
        for n in ("02494-Spinlock.txt", "02499-Memory-barriers.txt"):
            (d / n).write_text("an article that stops mid sentence and", encoding="utf-8")
        files = sorted(d.glob("*.txt"))
        texts = {f: f.read_text(encoding="utf-8") for f in files}
        self.assertEqual([len(s) for s in stitch.plan_sequences(files, texts)], [1, 1])

    def test_different_ids_inside_names_are_rejected(self):
        d = Path(self.tmp.name) / "isbn"
        d.mkdir()
        for n in ("03203-File-ISBN-0321486811-jpg.txt", "03204-File-ISBN-0735648735-jpg.txt"):
            (d / n).write_text("stops mid sentence and", encoding="utf-8")
        files = sorted(d.glob("*.txt"))
        texts = {f: f.read_text(encoding="utf-8") for f in files}
        self.assertEqual([len(s) for s in stitch.plan_sequences(files, texts)], [1, 1])

    def test_numbered_parts_without_links_are_stitched(self):
        d = Path(self.tmp.name) / "parts"
        d.mkdir()
        (d / "01_part_01.md").write_text("first part ends mid sentence and", encoding="utf-8")
        (d / "02_part_02.md").write_text("continues here.", encoding="utf-8")
        files = sorted(d.glob("*.md"))
        texts = {f: f.read_text(encoding="utf-8") for f in files}
        self.assertEqual([len(s) for s in stitch.plan_sequences(files, texts)], [2])

    def test_join_drops_headers_and_rejoins_sentence(self):
        out = stitch.stitch_texts([self.texts[self.files[0]], self.texts[self.files[1]]])
        self.assertIn("agree to delay the\nexecution of an instruction", out)
        for junk in ("Part B", "Section Summary\nSummary B", "©", "Page 3"):
            self.assertNotIn(junk, out)
        self.assertEqual(out.count("Index"), 1)  # only the first header's nav survives
        self.assertIn("# Part A", out)
        self.assertIn("Second paragraph ends here.", out)

    def test_prepare_corpus_stitch_flag(self):
        run = Path(self.tmp.name) / "run"
        cmd = [sys.executable, str(ROOT / "scripts" / "prepare_corpus.py"), "--input", str(self.d), "--output", str(run)]
        subprocess.run(cmd + ["--stitch"], check=True, capture_output=True)
        m = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["num_documents"], 2)
        self.assertEqual(m["stitched_sequences"], [["a.md", "b.md"]])
        doc = [d for d in m["documents"] if d["source_rel_path"] == "a.md"][0]
        self.assertEqual(doc["source_rel_paths"], ["a.md", "b.md"])
        self.assertIn("b.md", m["forbidden_leak_tokens"])
        run2 = Path(self.tmp.name) / "run2"
        subprocess.run([*cmd[:-1], str(run2)], check=True, capture_output=True)
        self.assertEqual(json.loads((run2 / "manifest.json").read_text(encoding="utf-8"))["num_documents"], 3)


if __name__ == "__main__":
    unittest.main()
