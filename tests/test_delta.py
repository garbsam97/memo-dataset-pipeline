import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import corpus_registry as reg  # noqa: E402
import prepare_corpus  # noqa: E402


def run_prepare(docs: Path, out: Path, *extra: str) -> str:
    argv = ["prepare_corpus.py", "--input", str(docs), "--output", str(out), *extra]
    buf = io.StringIO()
    old = sys.argv
    sys.argv = argv
    try:
        with contextlib.redirect_stdout(buf):
            prepare_corpus.main()
    finally:
        sys.argv = old
    return buf.getvalue()


def make_shards(out: Path):
    """Create an empty (valid) shard for every unit of every stage."""
    chunks = [json.loads(l) for l in (out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    groups = json.loads((out / "groups.json").read_text(encoding="utf-8"))
    units = {
        "step1": [c["chunk_id"] for c in chunks],
        "step2": [c["chunk_id"] for c in chunks],
        "step3": [c["chunk_id"] for c in chunks],
        "step4": sorted({c["doc_id"] for c in chunks}),
        "step5": [g["group_id"] for g in groups if len(g["chunk_ids"]) >= 2],
    }
    for stage, ids in units.items():
        d = out / "shards" / stage
        d.mkdir(parents=True, exist_ok=True)
        for u in ids:
            (d / f"{u}.jsonl").write_text("", encoding="utf-8")
    (out / "step1_raw.jsonl").write_text("{}\n", encoding="utf-8")
    return units


def shard_set(out: Path, stage: str) -> set[str]:
    return {p.stem for p in (out / "shards" / stage).glob("*.jsonl")}


class DeltaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.docs, self.out = base / "docs", base / "run"
        self.docs.mkdir()
        (self.docs / "a.md").write_text("# A\nAlpha usa Beta.\n", encoding="utf-8")
        (self.docs / "b.md").write_text("# B\nBeta e una cache.\n", encoding="utf-8")

    def ids(self):
        return {d["source_rel_path"]: d["doc_id"] for d in json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))["documents"]}

    def test_ids_do_not_shift_when_documents_are_added(self):
        run_prepare(self.docs, self.out)
        before = self.ids()
        (self.docs / "0-first.md").write_text("# Z\nNuovo documento.\n", encoding="utf-8")
        run_prepare(self.docs, self.out)
        after = self.ids()
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertEqual(len(after), 3)

    def test_unchanged_rerun_keeps_everything(self):
        run_prepare(self.docs, self.out)
        units = make_shards(self.out)
        gen = reg.load_registry(self.out)["generation"]
        run_prepare(self.docs, self.out)
        self.assertEqual(reg.load_registry(self.out)["generation"], gen)
        for stage, ids in units.items():
            self.assertEqual(shard_set(self.out, stage), set(ids))
        self.assertTrue((self.out / "step1_raw.jsonl").exists())

    def test_added_document_invalidates_only_its_group_step5(self):
        run_prepare(self.docs, self.out)
        units = make_shards(self.out)
        old_group = units["step5"][0]
        (self.docs / "c.md").write_text("# C\nGamma e un DB.\n", encoding="utf-8")
        run_prepare(self.docs, self.out)
        for stage in ("step1", "step2", "step3", "step4"):
            self.assertEqual(shard_set(self.out, stage), set(units[stage]), stage)
        self.assertNotIn(old_group, shard_set(self.out, "step5"))
        self.assertFalse((self.out / "step1_raw.jsonl").exists())
        archived = list((self.out / ".scratch" / "stale").rglob("*.jsonl"))
        self.assertTrue(any(p.name == f"{old_group}.jsonl" for p in archived))
        groups = json.loads((self.out / "groups.json").read_text(encoding="utf-8"))
        self.assertEqual(groups[0]["group_id"], old_group)  # stable group id, new doc joined it
        self.assertEqual(len(groups[0]["chunk_ids"]), 3)

    def test_modified_document_invalidates_chain_but_not_others(self):
        run_prepare(self.docs, self.out)
        units = make_shards(self.out)
        (self.docs / "a.md").write_text("# A\nAlpha ora usa Gamma.\n", encoding="utf-8")
        run_prepare(self.docs, self.out)
        a = self.ids()["a.md"]
        b = self.ids()["b.md"]
        self.assertNotIn(f"{a}__c00", shard_set(self.out, "step1"))
        self.assertIn(f"{b}__c00", shard_set(self.out, "step1"))
        self.assertNotIn(a, shard_set(self.out, "step4"))
        self.assertIn(b, shard_set(self.out, "step4"))

    def test_removed_document_archives_its_shards(self):
        run_prepare(self.docs, self.out)
        make_shards(self.out)
        b = self.ids()["b.md"]
        (self.docs / "b.md").unlink()
        run_prepare(self.docs, self.out)
        for stage in ("step1", "step2", "step3"):
            self.assertNotIn(f"{b}__c00", shard_set(self.out, stage))
        self.assertNotIn(b, shard_set(self.out, "step4"))
        self.assertNotIn(b, reg.load_registry(self.out)["documents"])

    def test_legacy_shards_require_full_rebuild(self):
        (self.out / "shards" / "step1").mkdir(parents=True)
        (self.out / "shards" / "step1" / "doc_001__c00.jsonl").write_text("", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run_prepare(self.docs, self.out)
        run_prepare(self.docs, self.out, "--full-rebuild")
        self.assertFalse((self.out / "shards" / "step1" / "doc_001__c00.jsonl").exists())
        self.assertTrue(list((self.out / ".scratch" / "stale").rglob("doc_001__c00.jsonl")))

    def test_dry_run_writes_nothing(self):
        out = run_prepare(self.docs, self.out, "--dry-run")
        self.assertIn("dry-run", out)
        self.assertFalse(self.out.exists())

    def test_sync_groups_invalidates_edited_group(self):
        run_prepare(self.docs, self.out)
        units = make_shards(self.out)
        gp = self.out / "groups.json"
        groups = json.loads(gp.read_text(encoding="utf-8"))
        groups[0]["chunk_ids"] = groups[0]["chunk_ids"][:1]
        gp.write_text(json.dumps(groups), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            prepare_corpus.sync_groups(self.out)
        self.assertNotIn(units["step5"][0], shard_set(self.out, "step5"))
        self.assertEqual(reg.load_registry(self.out)["groups"][groups[0]["group_id"]]["chunk_ids"], groups[0]["chunk_ids"])


class GroupTests(unittest.TestCase):
    def test_cap_and_stability(self):
        docs = [{"doc_id": f"d{i}", "source_rel_path": f"f/{i}.md", "chunk_ids": [f"d{i}__c00"]} for i in range(5)]
        g1 = reg.assign_groups([], docs, 3)
        self.assertTrue(all(len(g["chunk_ids"]) <= 3 for g in g1))
        docs2 = docs + [{"doc_id": "dx", "source_rel_path": "f/x.md", "chunk_ids": ["dx__c00"]}]
        g2 = reg.assign_groups(g1, docs2, 3)
        for old in g1:
            new = next(g for g in g2 if g["group_id"] == old["group_id"])
            self.assertTrue(set(old["chunk_ids"]) <= set(new["chunk_ids"]))
        self.assertTrue(all(len(g["chunk_ids"]) <= 3 for g in g2))


if __name__ == "__main__":
    unittest.main()
