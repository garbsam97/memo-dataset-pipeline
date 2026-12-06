import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import init_run  # noqa: E402


def valid_requirements() -> dict:
    req = copy.deepcopy(init_run.TEMPLATE)
    req.update(corpus_name="demo", docs_dir="docs", target_language="it", domain="technical")
    req["memory_model"]["params_b"] = 1.5
    return req


class InitRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name) / "run"

    def test_init_creates_layout_and_is_idempotent(self):
        created = init_run.init_run(self.run_dir)
        self.assertIn("requirements.json", created)
        for rel in (".scratch/.gitignore", ".scratch/ops.log", ".scratch/glossary.json",
                    ".scratch/vocabulary.json", ".scratch/doc_index.json",
                    ".scratch/chunks_view.jsonl", ".scratch/notes"):
            self.assertTrue((self.run_dir / rel).exists(), rel)
        glossary = self.run_dir / ".scratch" / "glossary.json"
        glossary.write_text('{"terms": [{"term": "X"}]}', encoding="utf-8")
        self.assertEqual(init_run.init_run(self.run_dir), [])
        self.assertIn('"X"', glossary.read_text(encoding="utf-8"))

    def test_template_is_rejected_until_filled(self):
        init_run.init_run(self.run_dir)
        errs = init_run.validate_requirements(init_run.load_requirements(self.run_dir))
        self.assertTrue(any("target_language" in e for e in errs))
        self.assertEqual(init_run.validate_requirements(valid_requirements()), [])

    def test_step_skip_only_for_narrative(self):
        req = valid_requirements()
        req["pipeline"]["run_step3"] = False
        self.assertTrue(init_run.validate_requirements(req))
        req["domain"] = "narrative"
        self.assertEqual(init_run.validate_requirements(req), [])

    def test_bin_requires_tokenizer_and_group_cap(self):
        req = valid_requirements()
        req["export"]["formats"] = ["bin"]
        self.assertTrue(any("tokenizer" in e for e in init_run.validate_requirements(req)))
        req["memory_model"]["tokenizer"] = "tok.json"
        req["chunking"]["max_group_size"] = 13
        self.assertTrue(any("max_group_size" in e for e in init_run.validate_requirements(req)))

    def test_log_appends_json_lines(self):
        init_run.init_run(self.run_dir)
        init_run.append_log(self.run_dir, "step1", "doc_001__c00", "ok", "n=3")
        init_run.append_log(self.run_dir, "step1", "doc_001__c01", "error", "bad json")
        lines = (self.run_dir / ".scratch" / "ops.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(l)["unit"] for l in lines], ["doc_001__c00", "doc_001__c01"])
        with self.assertRaises(SystemExit):
            init_run.append_log(self.run_dir, "step1", "u", "weird", "")


if __name__ == "__main__":
    unittest.main()
