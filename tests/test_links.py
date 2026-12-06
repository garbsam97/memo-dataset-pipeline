import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_links  # noqa: E402
import corpus_registry as reg  # noqa: E402
import prepare_corpus  # noqa: E402
import snapshot_release  # noqa: E402


def prepare(docs, out, *extra):
    old = sys.argv
    sys.argv = ["prepare_corpus.py", "--input", str(docs), "--output", str(out), *extra]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            prepare_corpus.main()
    finally:
        sys.argv = old


def links(out, *extra):
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        build_links.main(["--run-dir", str(out), *extra])
    return buf.getvalue()


class LinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.docs, self.out = base / "docs", base / "run"
        (self.docs / "api").mkdir(parents=True)
        (self.docs / "guide").mkdir()
        (self.docs / "api" / "server.md").write_text("# Server\nVedi [config](../guide/config.md) per i parametri.\n", encoding="utf-8")
        (self.docs / "guide" / "config.md").write_text("# Config\nParametri del servizio.\n", encoding="utf-8")
        (self.docs / "guide" / "notes.md").write_text("# Note\nNiente di collegato qui.\n", encoding="utf-8")
        prepare(self.docs, self.out, "--max-group-size", "2")

    def ids(self):
        return {d["source_rel_path"]: d["doc_id"] for d in json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))["documents"]}

    def read_links(self):
        return [json.loads(l) for l in (self.out / "links.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_explicit_link_resolved_relative_to_source(self):
        links(self.out, "--no-bridges")
        ids = self.ids()
        edges = self.read_links()
        self.assertEqual(len(edges), 1)
        self.assertEqual((edges[0]["src_doc"], edges[0]["dst_doc"], edges[0]["type"]), (ids["api/server.md"], ids["guide/config.md"], "link"))

    def test_bridge_created_for_cross_group_link_and_is_stable(self):
        ids = self.ids()
        groups = json.loads((self.out / "groups.json").read_text(encoding="utf-8"))
        # server.md (api/) and config.md (guide/) are in different folder groups
        self.assertNotEqual(
            {g["group_id"] for g in groups if ids["api/server.md"] in g["doc_ids"]},
            {g["group_id"] for g in groups if ids["guide/config.md"] in g["doc_ids"]},
        )
        links(self.out, "--min-bridge-weight", "2")
        groups = json.loads((self.out / "groups.json").read_text(encoding="utf-8"))
        bridges = [g for g in groups if g.get("kind") == "bridge"]
        self.assertEqual(len(bridges), 1)
        self.assertLessEqual(len(bridges[0]["chunk_ids"]), 2)
        self.assertEqual(set(bridges[0]["doc_ids"]), {ids["api/server.md"], ids["guide/config.md"]})
        before = (self.out / "groups.json").read_text(encoding="utf-8")
        links(self.out, "--min-bridge-weight", "2")
        self.assertEqual((self.out / "groups.json").read_text(encoding="utf-8"), before)
        # chunk group_id stays the primary group
        chunks = [json.loads(l) for l in (self.out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertNotIn(bridges[0]["group_id"], {c["group_id"] for c in chunks})

    def test_bridges_survive_prepare_and_are_registered(self):
        links(self.out)
        gid = next(g["group_id"] for g in json.loads((self.out / "groups.json").read_text(encoding="utf-8")) if g.get("kind") == "bridge")
        (self.docs / "guide" / "extra.md").write_text("# Extra\nAltro.\n", encoding="utf-8")
        prepare(self.docs, self.out, "--max-group-size", "2")
        groups = json.loads((self.out / "groups.json").read_text(encoding="utf-8"))
        self.assertIn(gid, [g["group_id"] for g in groups if g.get("kind") == "bridge"])
        self.assertIn(gid, reg.load_registry(self.out)["groups"])
        ids = [g["group_id"] for g in groups]
        self.assertEqual(len(ids), len(set(ids)))

    def test_changed_bridge_archives_step5_shard(self):
        links(self.out)
        gid = next(g["group_id"] for g in json.loads((self.out / "groups.json").read_text(encoding="utf-8")) if g.get("kind") == "bridge")
        (self.out / "shards" / "step5").mkdir(parents=True)
        (self.out / "shards" / "step5" / f"{gid}.jsonl").write_text("", encoding="utf-8")
        (self.docs / "api" / "server.md").write_text("# Server\nNessun riferimento ora.\n", encoding="utf-8")
        prepare(self.docs, self.out, "--max-group-size", "2")
        links(self.out)
        self.assertFalse((self.out / "shards" / "step5" / f"{gid}.jsonl").exists())
        self.assertFalse([g for g in json.loads((self.out / "groups.json").read_text(encoding="utf-8")) if g.get("kind") == "bridge"])

    def test_shared_entity_edges_ignore_ubiquitous_entities(self):
        ids = self.ids()
        qa = []
        for doc in list(ids.values()) + [f"doc_x{i}" for i in range(7)]:
            qa.append({"doc_ids": [doc], "chunk_ids": [f"{doc}__c00"], "entities": ["Ubiquo"]})  # in 10 of 10 docs
        qa.append({"doc_ids": [ids["api/server.md"]], "chunk_ids": [f"{ids['api/server.md']}__c00"], "entities": ["Parametro Alfa", "Parametro Beta"]})
        qa.append({"doc_ids": [ids["guide/notes.md"]], "chunk_ids": [f"{ids['guide/notes.md']}__c00"], "entities": ["parametro alfa", "PARAMETRO BETA"]})
        edges = build_links.entity_edges(qa, 0.5, 2, 10)
        self.assertEqual(len(edges), 1)
        self.assertEqual({edges[0]["src_doc"], edges[0]["dst_doc"]}, {ids["api/server.md"], ids["guide/notes.md"]})
        self.assertEqual(edges[0]["weight"], 2.0)


class ReleaseTests(unittest.TestCase):
    def test_diff_and_snapshot(self):
        prev = [{"question": "q1", "answer": "a1", "step": "step1_direct"}, {"question": "q2", "answer": "a2", "step": "step1_direct"}]
        cur = [{"question": "q1", "answer": "a1", "step": "step1_direct"}, {"question": "q3", "answer": "a3", "step": "step5_converging"}]
        d = snapshot_release.diff_qa(prev, cur)
        self.assertEqual((d["added"], d["removed"], d["unchanged"]), (1, 1, 1))
        self.assertEqual(d["added_by_step"], {"step5_converging": 1})

    def test_snapshot_requires_validated_export_and_chains(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            with self.assertRaises(SystemExit):
                snapshot_release.snapshot(run)
            (run / "report.json").write_text(json.dumps({"error_count": 0}), encoding="utf-8")
            (run / "registry.json").write_text(json.dumps({"generation": 2}), encoding="utf-8")
            (run / "qa_pairs.jsonl").write_text(json.dumps({"question": "q", "answer": "a", "step": "s"}) + "\n", encoding="utf-8")
            first = snapshot_release.snapshot(run, "a")
            self.assertFalse((first / "diff.json").exists())
            (run / "qa_pairs.jsonl").write_text(json.dumps({"question": "q2", "answer": "a", "step": "s"}) + "\n", encoding="utf-8")
            second = snapshot_release.snapshot(run, "b")
            diff = json.loads((second / "diff.json").read_text(encoding="utf-8"))
            self.assertEqual((diff["added"], diff["removed"]), (1, 1))
            self.assertEqual(json.loads((second / "release.json").read_text(encoding="utf-8"))["previous"], first.name)
            (run / "report.json").write_text(json.dumps({"error_count": 1}), encoding="utf-8")
            with self.assertRaises(SystemExit):
                snapshot_release.snapshot(run)


if __name__ == "__main__":
    unittest.main()


class TodoRefreshTests(unittest.TestCase):
    def test_build_links_refreshes_delta_plan_todo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docs, out = base / "docs", base / "run"
            (docs / "api").mkdir(parents=True)
            (docs / "guide").mkdir()
            (docs / "api" / "server.md").write_text("# S\nVedi [c](../guide/config.md).\n", encoding="utf-8")
            (docs / "guide" / "config.md").write_text("# C\nParametri.\n", encoding="utf-8")
            (out / ".scratch").mkdir(parents=True)
            prepare(docs, out)
            before = json.loads((out / ".scratch" / "delta_plan.json").read_text(encoding="utf-8"))["todo"]["step5"]
            self.assertEqual(before, [])
            links(out)
            after = json.loads((out / ".scratch" / "delta_plan.json").read_text(encoding="utf-8"))["todo"]["step5"]
            bridge = [g["group_id"] for g in json.loads((out / "groups.json").read_text(encoding="utf-8")) if g.get("kind") == "bridge"]
            self.assertEqual(after, bridge)
