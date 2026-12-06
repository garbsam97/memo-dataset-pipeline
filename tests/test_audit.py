import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import qa_audit  # noqa: E402


def pair(i, q, a, step="step3_verified", direction="forward", angle="mechanism", chunk="c1"):
    return {"id": f"p{i}", "question": q, "answer": a, "step": step, "direction": direction, "angle": angle,
            "doc_ids": ["d1"], "chunk_ids": [chunk]}


class LintTests(unittest.TestCase):
    def test_flags(self):
        pairs = [
            pair(1, "Che cosa fa il Compattatore con i blocchi duplicati nel sistema?", "Li elimina."),
            pair(2, "Che cosa fa il Compattatore con i blocchi duplicati nel sistema?", "Li rimuove."),  # duplicate question
            pair(3, "Qual e il valore e perche viene usato? Quale effetto ha?", "Uno."),                 # compound
            pair(4, "Quale componente usa il Compattatore Alfa per la cache?", "Compattatore Alfa"),    # shortcut
            pair(5, "Domanda lunga " + "parola " * 70 + "?", "Ok."),
        ]
        res = qa_audit.lint_pairs(pairs)
        c = res["counts"]
        self.assertEqual(c.get("near_duplicate_question"), 1)
        self.assertEqual(c.get("compound_question"), 1)
        self.assertEqual(c.get("answer_in_question"), 1)
        self.assertEqual(c.get("long_question"), 1)

    def test_clean_pairs_have_no_findings(self):
        res = qa_audit.lint_pairs([pair(1, "Quale ottimizzatore usa l'SFT?", "Fused AdamW."), pair(2, "Perche si usa BF16?", "Per efficienza.")])
        self.assertEqual(res["counts"], {})


class SampleReportTests(unittest.TestCase):
    def make_run(self, tmp: Path) -> Path:
        run = tmp / "run"
        run.mkdir()
        pairs = [pair(i, f"Domanda numero {i} sul tema {i * 7}?", f"Risposta {i}.", step="step3_verified" if i % 3 else "step4_entity",
                      direction="reverse" if i % 4 == 0 else "forward") for i in range(1, 41)]
        (run / "qa_pairs.jsonl").write_text("\n".join(json.dumps(p) for p in pairs) + "\n", encoding="utf-8")
        (run / "chunks.jsonl").write_text(json.dumps({"chunk_id": "c1", "text": "Testo sorgente."}) + "\n", encoding="utf-8")
        return run

    def test_sample_is_deterministic_stratified_and_carries_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.make_run(Path(tmp))
            qa_audit.main(["sample", "--run-dir", str(run), "--label", "a", "--size", "10", "--batch-size", "4", "--seed", "1"])
            qa_audit.main(["sample", "--run-dir", str(run), "--label", "b", "--size", "10", "--batch-size", "4", "--seed", "1"])
            ids_a = json.loads((run / ".scratch/audit/a/sample_meta.json").read_text(encoding="utf-8"))["ids"]
            ids_b = json.loads((run / ".scratch/audit/b/sample_meta.json").read_text(encoding="utf-8"))["ids"]
            self.assertEqual(ids_a, ids_b)
            batch = qa_audit.read_jsonl(run / ".scratch/audit/a/batches/batch_01.jsonl")
            self.assertEqual(batch[0]["source_chunks"][0]["text"], "Testo sorgente.")
            steps = {qa_audit.read_jsonl(p)[0]["step"] for p in (run / ".scratch/audit/a/batches").glob("*.jsonl")}
            self.assertTrue(steps)
            sampled = [p for p in qa_audit.read_jsonl(run / "qa_pairs.jsonl") if p["id"] in ids_a]
            self.assertEqual({p["step"] for p in sampled}, {"step3_verified", "step4_entity"})
            self.assertEqual({p["direction"] for p in sampled}, {"forward", "reverse"})

    def test_report_thresholds_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.make_run(Path(tmp))
            qa_audit.main(["sample", "--run-dir", str(run), "--label", "r", "--size", "10", "--batch-size", "20"])
            out = run / ".scratch/audit/r"
            ids = json.loads((out / "sample_meta.json").read_text(encoding="utf-8"))["ids"]
            ok = {"faithful": True, "self_contained": True, "single_answer": None, "angle_ok": True, "direction_ok": True, "no_shortcut": True, "note": ""}
            rows = [{"id": i, **ok} for i in ids]
            (out / "verdicts" / "batch_01.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            self.assertEqual(qa_audit.main(["report", "--run-dir", str(run), "--label", "r"]), 0)
            rows[0]["faithful"] = False
            rows[0]["note"] = "number not in source"
            (out / "verdicts" / "batch_01.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            self.assertEqual(qa_audit.main(["report", "--run-dir", str(run), "--label", "r"]), 1)
            fails = qa_audit.read_jsonl(out / "failures.jsonl")
            self.assertEqual(fails[0]["failed"], ["faithful"])
            (out / "verdicts" / "batch_01.jsonl").write_text("\n".join(json.dumps(r) for r in rows[:-1]) + "\n", encoding="utf-8")
            self.assertEqual(qa_audit.main(["report", "--run-dir", str(run), "--label", "r", "--min-rate", "0.5"]), 1)  # one missing
            self.assertEqual(qa_audit.main(["report", "--run-dir", str(run), "--label", "r", "--min-rate", "0.5", "--allow-partial"]), 0)


if __name__ == "__main__":
    unittest.main()
