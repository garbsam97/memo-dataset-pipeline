import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import init_run  # noqa: E402
import prepare_corpus  # noqa: E402
import validate_and_export as vae  # noqa: E402


def make_run(tmp: Path, questions: dict | None = None) -> Path:
    docs, run = tmp / "docs", tmp / "run"
    docs.mkdir()
    (docs / "a.md").write_text("# A\nIl Compattatore elimina i blocchi duplicati.\n", encoding="utf-8")
    old = sys.argv
    sys.argv = ["p", "--input", str(docs), "--output", str(run)]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            prepare_corpus.main()
    finally:
        sys.argv = old
    if questions is not None:
        req = copy.deepcopy(init_run.TEMPLATE)
        req["questions"].update(questions)
        (run / "requirements.json").write_text(json.dumps(req), encoding="utf-8")
    return run


def write_pairs(run: Path, pairs: list[dict]) -> None:
    chunk = json.loads((run / "chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])
    rows = []
    for i, p in enumerate(pairs):
        rows.append({
            "id": f"p{i}", "step": "step3_verified", "origin_step": "step1_direct",
            "doc_ids": [chunk["doc_id"]], "chunk_ids": [chunk["chunk_id"]], "group_id": chunk["group_id"],
            "entities": ["Compattatore"], "relation_type": None, **p,
        })
    (run / "step3_ver.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def validate(run: Path) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "validate_and_export.py"), "--run-dir", str(run), "--allow-missing-step5"],
        capture_output=True, text=True, encoding="utf-8",
    )
    report = json.loads((run / "report.json").read_text(encoding="utf-8")) if (run / "report.json").exists() else {}
    return proc.returncode, report


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_invalid_angle_is_an_error(self):
        run = make_run(self.tmp)
        write_pairs(run, [{"question": "Che cosa fa il Compattatore?", "answer": "Elimina blocchi duplicati.", "angle": "whatever", "direction": "forward"}])
        code, report = validate(run)
        self.assertEqual(code, 1)
        self.assertTrue(any("invalid angle" in e for e in report["errors"]))

    def test_metrics_and_extra_fields_are_exported(self):
        run = make_run(self.tmp)
        cid = json.loads((run / "chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])["chunk_id"]
        f = f"{cid}__f001"
        write_pairs(run, [
            {"question": "Che cosa fa il Compattatore con i blocchi?", "answer": "Elimina i duplicati.", "angle": "mechanism", "direction": "forward", "fact_id": f},
            {"question": "Quale componente elimina i blocchi duplicati?", "answer": "Il Compattatore.", "angle": "identity", "direction": "reverse", "fact_id": f},
            {"question": "Quale causa porta alla riduzione della memoria nel Compattatore?", "answer": "L'eliminazione dei duplicati.", "angle": "cause", "direction": "reverse", "fact_id": f"{cid}__f002"},
        ])
        code, report = validate(run)
        self.assertEqual(code, 0, report.get("errors"))
        m = report["question_metrics"]
        self.assertEqual(m["facts_total"], 2)
        self.assertEqual(m["facts_with_multiple_angles"], 1)
        self.assertEqual(m["reverse_causal_pairs"], 1)
        first = json.loads((run / "qa_pairs.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertIn("angle", first)
        sft = (run / "memo_sft.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("fact_id", sft)
        self.assertNotIn("angle", sft)

    def test_same_fact_same_angle_warns(self):
        run = make_run(self.tmp)
        cid = json.loads((run / "chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])["chunk_id"]
        f = f"{cid}__f001"
        write_pairs(run, [
            {"question": "Che cosa elimina il Compattatore?", "answer": "I blocchi duplicati.", "angle": "mechanism", "direction": "forward", "fact_id": f},
            {"question": "Quali elementi rimuove il Compattatore?", "answer": "I blocchi duplicati.", "angle": "mechanism", "direction": "forward", "fact_id": f},
        ])
        code, report = validate(run)
        self.assertEqual(code, 1)
        self.assertTrue(any("paraphrase" in w for w in report["warnings"]))

    def test_enabled_reverse_causal_without_pairs_warns(self):
        run = make_run(self.tmp, {"reverse_causal": True, "multi_angle": False})
        write_pairs(run, [{"question": "Che cosa fa il Compattatore?", "answer": "Elimina duplicati.", "angle": "mechanism", "direction": "forward"}])
        code, report = validate(run)
        self.assertEqual(code, 1)
        self.assertTrue(any("reverse_causal" in w for w in report["warnings"]))

    def test_requirements_validation_of_question_options(self):
        req = copy.deepcopy(init_run.TEMPLATE)
        req.update(corpus_name="x", docs_dir="d", target_language="it", domain="technical")
        req["memory_model"]["params_b"] = 1.5
        self.assertEqual(init_run.validate_requirements(req), [])
        req["questions"]["angles"] = ["mechanism", "nope"]
        req["questions"]["max_angles_per_fact"] = 0
        errs = init_run.validate_requirements(req)
        self.assertEqual(len([e for e in errs if "questions." in e]), 2)

    def test_metrics_function_handles_untagged_pairs(self):
        m = vae.compute_question_metrics([{"question": "q", "answer": "a"}])
        self.assertEqual((m["pairs_tagged"], m["facts_total"], m["multi_angle_fact_ratio"]), (0, 0, 0.0))


if __name__ == "__main__":
    unittest.main()


class CausalCoverageTests(unittest.TestCase):
    def test_causal_coverage_metric_and_warning(self):
        recs = [
            {"fact_id": "f1", "angle": "cause", "direction": "forward", "causal": True},
            {"fact_id": "f1", "angle": "cause", "direction": "reverse", "causal": True},
            {"fact_id": "f2", "angle": "cause", "direction": "forward", "causal": True},
            {"fact_id": "f3", "angle": "consequence", "direction": "forward", "causal": True},
            {"fact_id": "f4", "angle": "parameter", "direction": "forward"},
        ]
        m = vae.compute_question_metrics(recs)
        self.assertEqual((m["causal_facts"], m["causal_facts_with_reverse"]), (3, 1))
        self.assertAlmostEqual(m["reverse_causal_coverage"], 1 / 3, places=3)
        self.assertIsNone(vae.compute_question_metrics([{"fact_id": "x", "angle": "cause", "direction": "forward"}])["reverse_causal_coverage"])

    def test_validator_warns_on_low_coverage_and_rejects_non_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(Path(tmp), {"reverse_causal": True, "multi_angle": False})
            cid = json.loads((run / "chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])["chunk_id"]
            pairs = [{"question": f"Che cosa provoca l'evento {i} nel Compattatore?", "answer": f"Risposta {i}.", "angle": "cause", "direction": "forward", "fact_id": f"{cid}__f{i}", "causal": True} for i in range(3)]
            pairs.append({"question": "Quale effetto ha il Compattatore sul fatto 9?", "answer": "Uno.", "angle": "cause", "direction": "reverse", "fact_id": f"{cid}__f9"})
            write_pairs(run, pairs)
            code, report = validate(run)
            self.assertEqual(code, 1)
            self.assertTrue(any("causal facts" in w for w in report["warnings"]))
            pairs[0]["causal"] = "yes"
            write_pairs(run, pairs)
            code, report = validate(run)
            self.assertTrue(any("'causal' must be a boolean" in e for e in report["errors"]))
