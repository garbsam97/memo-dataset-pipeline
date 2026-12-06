import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus_registry as reg  # noqa: E402
import plan_step5  # noqa: E402
import qa_audit  # noqa: E402
import qa_taxonomy  # noqa: E402


def chunk(cid, doc, sha):
    return {"chunk_id": cid, "doc_id": doc, "sha256": sha}


class GapTests(unittest.TestCase):
    def test_gaps(self):
        recs = [
            {"fact_id": "f1", "causal": True, "chunk_ids": ["c1"], "direction": "forward", "angle": "cause"},
            {"fact_id": "f2", "causal": True, "chunk_ids": ["c2"], "direction": "forward", "angle": "cause"},
            {"fact_id": "f2", "chunk_ids": ["c2"], "direction": "reverse", "angle": "consequence"},
        ]
        self.assertEqual(qa_taxonomy.reverse_causal_gaps(recs), {"f1": "c1"})


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.chunks = [chunk("a__c00", "a", "s1"), chunk("b__c00", "b", "s2"), chunk("c__c00", "c", "s3")]
        self.groups = [{"group_id": "grp_001", "chunk_ids": [c["chunk_id"] for c in self.chunks]}]
        self.edges = [
            {"src_doc": "a", "dst_doc": "b", "weight": 3.0, "evidence_chunks": {"a": ["a__c00"], "b": ["b__c00"]}},
            {"src_doc": "b", "dst_doc": "c", "weight": 2.0, "evidence_chunks": {"b": ["b__c00"], "c": ["c__c00"]}},
        ]

    def test_pairs_and_chain_with_stable_ids(self):
        u = plan_step5.build_units(self.groups, self.chunks, self.edges)
        kinds = [x["kind"] for x in u]
        self.assertEqual(kinds.count("pair"), 3)
        self.assertEqual(kinds.count("chain"), 1)
        first = u[0]
        self.assertEqual(first["chunk_ids"], ["a__c00", "b__c00"])  # strongest link first
        again = plan_step5.build_units(self.groups, self.chunks, self.edges)
        self.assertEqual([x["unit_id"] for x in u], [x["unit_id"] for x in again])
        self.chunks[0]["sha256"] = "changed"
        changed = plan_step5.build_units(self.groups, self.chunks, self.edges)
        self.assertNotEqual({x["unit_id"] for x in u}, {x["unit_id"] for x in changed})

    def test_pair_cap_keeps_every_chunk_covered(self):
        u = plan_step5.build_units(self.groups, self.chunks, [], max_pairs=1, max_chains=0)
        covered = {c for x in u for c in x["chunk_ids"]}
        self.assertEqual(covered, {"a__c00", "b__c00", "c__c00"})

    def test_todo_and_orphans(self):
        with tempfile.TemporaryDirectory() as t:
            run = Path(t)
            (run / "shards" / "step5").mkdir(parents=True)
            units = plan_step5.build_units(self.groups, self.chunks, self.edges)
            (run / reg.STEP5_UNITS_NAME).write_text(json.dumps({"units": units}), encoding="utf-8")
            (run / "shards" / "step5" / f"{units[0]['unit_id']}.jsonl").write_text("", encoding="utf-8")
            (run / "shards" / "step5" / "s5_orphan.jsonl").write_text("", encoding="utf-8")
            todo = reg.todo_units(run, [], [], self.groups)["step5"]
            self.assertNotIn(units[0]["unit_id"], todo)
            self.assertEqual(len(todo), len(units) - 1)
            moved = plan_step5.archive_orphans(run, 3, {u["unit_id"] for u in units})
            self.assertEqual(moved, ["shards/step5/s5_orphan.jsonl"])
            self.assertTrue((run / ".scratch/stale/g003/shards/step5/s5_orphan.jsonl").exists())


class PurgeTests(unittest.TestCase):
    def test_only_downstream_merged_files_move(self):
        with tempfile.TemporaryDirectory() as t:
            run = Path(t)
            (run / "shards" / "step5").mkdir(parents=True)
            (run / "shards" / "step5" / "u.jsonl").write_text("", encoding="utf-8")
            for n in ("step1_raw.jsonl", "step4_ent.jsonl", "step5_cross.jsonl", "report.json"):
                (run / n).write_text("", encoding="utf-8")
            reg.archive_stale(run, 1, {"step5": ["u"]})
            self.assertTrue((run / "step1_raw.jsonl").exists())
            self.assertTrue((run / "step4_ent.jsonl").exists())
            self.assertFalse((run / "step5_cross.jsonl").exists())
            self.assertFalse((run / "report.json").exists())


class QuotaTests(unittest.TestCase):
    def test_quota_adds_rare_slices(self):
        pairs = [{"id": f"p{i}", "step": "step3_verified", "direction": "forward", "angle": "definition"} for i in range(200)]
        pairs += [{"id": f"x{i}", "step": "step5_converging", "direction": "forward", "angle": "identity"} for i in range(30)]
        pairs += [{"id": f"r{i}", "step": "step3_verified", "direction": "reverse", "angle": "cause"} for i in range(30)]
        s = qa_audit.stratified_sample(pairs, 20, 1, set(), min_step5=10, min_reverse_causal=10)
        self.assertGreaterEqual(sum(qa_audit.is_step5(p) for p in s), 10)
        self.assertGreaterEqual(sum(qa_audit.is_reverse_causal(p) for p in s), 10)


if __name__ == "__main__":
    unittest.main()
