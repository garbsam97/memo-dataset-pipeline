#!/usr/bin/env python3
"""Build the document link graph and cross-group "bridge" groups for Step 5.

Edges (written to <run_dir>/links.jsonl, one JSON object per line):
  link            explicit reference: markdown link / [[wikilink]] to another corpus document
  mention         the document names another document by relative path or unique filename
  shared_entity   two documents share >= --min-shared entities (needs --base-qa, e.g. step3_ver.jsonl)

Bridge groups (--bridges, default on): strongly linked documents that live in different
primary groups are put together in extra Step 5 groups (`kind: "bridge"` in groups.json), so
cross-document relations that the folder/size based grouping would miss are still synthesised.
Bridge groups respect the cap C <= --max-group-size and are limited to --max-bridges.

Run after Step 4 (so entities are available) and before Step 5. Idempotent: re-running with
unchanged inputs changes nothing; changed bridge groups get their Step 5 shard archived.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import corpus_registry as reg

MD_LINK = re.compile(r"\[[^\]]*\]\(\s*<?([^)\s>#]+)(?:#[^)]*)?\s*>?\)")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def read_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def norm_entity(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def explicit_edges(chunks: list[dict], documents: list[dict]) -> list[dict]:
    """Edges from links/mentions found in chunk text, resolved against corpus paths."""
    by_path = {d["source_rel_path"]: d["doc_id"] for d in documents}
    first_chunks = {d["doc_id"]: d["chunk_ids"][:3] for d in documents}
    stem_ids: dict[str, list[str]] = defaultdict(list)
    base_ids: dict[str, list[str]] = defaultdict(list)
    for d in documents:
        stem_ids[Path(d["source_rel_path"]).stem.lower()].append(d["doc_id"])
        base_ids[Path(d["source_rel_path"]).name.lower()].append(d["doc_id"])
    path_of = {d["doc_id"]: d["source_rel_path"] for d in documents}

    found: dict[tuple[str, str, str], dict] = {}

    def add(src: str, dst: str, etype: str, chunk_id: str, detail: str) -> None:
        if src == dst:
            return
        e = found.setdefault(
            (src, dst, etype),
            {"src_doc": src, "dst_doc": dst, "type": etype, "weight": 0.0, "src_chunks": set(), "detail": []},
        )
        e["weight"] += 3.0 if etype == "link" else 1.0
        e["src_chunks"].add(chunk_id)
        if detail not in e["detail"] and len(e["detail"]) < 5:
            e["detail"].append(detail)

    for c in chunks:
        src = c["doc_id"]
        text = c["text"]
        src_dir = posixpath.dirname(path_of[src])
        linked: set[str] = set()
        for target in MD_LINK.findall(text):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
                continue  # external URL
            resolved = posixpath.normpath(posixpath.join(src_dir, target.replace("\\", "/")))
            dst = by_path.get(resolved)
            if dst:
                add(src, dst, "link", c["chunk_id"], resolved)
                linked.add(dst)
        for target in WIKILINK.findall(text):
            ids = stem_ids.get(Path(target.strip()).stem.lower(), [])
            if len(ids) == 1:
                add(src, ids[0], "link", c["chunk_id"], f"[[{target.strip()}]]")
                linked.add(ids[0])
        lowered = text.lower()
        for rel, dst in by_path.items():
            if dst == src or dst in linked:
                continue
            name = Path(rel).name.lower()
            unique_name = len(base_ids[name]) == 1
            if len(name) >= 5 and unique_name and re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w-])", lowered):
                add(src, dst, "mention", c["chunk_id"], name)
            elif "/" in rel and rel.lower() in lowered:
                add(src, dst, "mention", c["chunk_id"], rel)

    edges = []
    for (src, dst, etype), e in sorted(found.items()):
        edges.append(
            {
                "src_doc": src,
                "dst_doc": dst,
                "type": etype,
                "weight": e["weight"],
                "evidence_chunks": {src: sorted(e["src_chunks"])[:3], dst: first_chunks[dst]},
                "detail": e["detail"],
            }
        )
    return edges


def entity_edges(base_qa: list[dict], max_doc_frac: float, min_shared: int, total_docs: int) -> list[dict]:
    """Edges between documents whose QA pairs mention the same entities."""
    ent_docs: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    display: dict[str, str] = {}
    for r in base_qa:
        if len(r.get("doc_ids", [])) != 1:
            continue  # single-source pairs only: they pin an entity to one document
        doc = r["doc_ids"][0]
        for ent in r.get("entities", []) or []:
            key = norm_entity(ent)
            if len(key) < 3:
                continue
            display.setdefault(key, ent.strip())
            ent_docs[key][doc].update(r.get("chunk_ids", []))
    limit = max(3, int(max_doc_frac * total_docs))
    pair_ents: dict[tuple[str, str], list[str]] = defaultdict(list)
    for key, per_doc in ent_docs.items():
        if len(per_doc) < 2 or len(per_doc) > limit:
            continue  # singletons carry no link; ubiquitous entities carry no information
        for a, b in combinations(sorted(per_doc), 2):
            pair_ents[(a, b)].append(key)
    edges = []
    for (a, b), keys in sorted(pair_ents.items()):
        if len(keys) < min_shared:
            continue
        chunks_a = sorted({c for k in keys for c in ent_docs[k][a]})[:3]
        chunks_b = sorted({c for k in keys for c in ent_docs[k][b]})[:3]
        edges.append(
            {
                "src_doc": a,
                "dst_doc": b,
                "type": "shared_entity",
                "weight": float(len(keys)),
                "evidence_chunks": {a: chunks_a, b: chunks_b},
                "detail": [display[k] for k in sorted(keys)[:5]],
            }
        )
    return edges


def plan_bridges(
    edges: list[dict],
    primary: list[dict],
    prev_bridges: list[dict],
    max_size: int,
    min_weight: float,
    max_bridges: int,
    per_doc_chunks: int,
) -> list[dict]:
    """Choose bridge groups for linked documents that share no primary group."""
    groups_of_doc: dict[str, set[str]] = defaultdict(set)
    for g in primary:
        for d in g["doc_ids"]:
            groups_of_doc[d].add(g["group_id"])

    pair_weight: dict[tuple[str, str], float] = defaultdict(float)
    pair_chunks: dict[tuple[str, str], dict[str, set[str]]] = {}
    for e in edges:
        a, b = sorted((e["src_doc"], e["dst_doc"]))
        if groups_of_doc[a] & groups_of_doc[b]:
            continue  # already together in a primary group: Step 5 sees them
        pair_weight[(a, b)] += e["weight"]
        slot = pair_chunks.setdefault((a, b), {a: set(), b: set()})
        for doc, cids in e["evidence_chunks"].items():
            slot[doc].update(cids)

    candidates = sorted(((w, p) for p, w in pair_weight.items() if w >= min_weight), key=lambda x: (-x[0], x[1]))
    built: list[dict] = []  # {"docs": set, "chunks": list}
    for _, (a, b) in candidates:
        cand_chunks = sorted(pair_chunks[(a, b)][a])[:per_doc_chunks] + sorted(pair_chunks[(a, b)][b])[:per_doc_chunks]
        target = next(
            (
                x
                for x in built
                if {a, b} & x["docs"] and len(set(x["chunks"]) | set(cand_chunks)) <= max_size
            ),
            None,
        )
        if target is None:
            if len(built) >= max_bridges:
                continue
            target = {"docs": set(), "chunks": []}
            built.append(target)
        target["docs"].update((a, b))
        target["chunks"] = sorted(set(target["chunks"]) | set(cand_chunks))[:max_size]

    doc_of = {c: d for g in primary for c in g["chunk_ids"] for d in g["doc_ids"] if c.startswith(d + "__")}
    # Reuse ids of previous bridges that overlap strongly (stable ids -> Step 5 shards stay valid).
    used: set[str] = set()
    number = max([reg._group_number(g["group_id"]) for g in primary + prev_bridges] + [0])
    result = []
    for b in sorted(built, key=lambda x: x["chunks"]):
        new = set(b["chunks"])
        best, best_j = None, 0.0
        for old in prev_bridges:
            if old["group_id"] in used:
                continue
            o = set(old["chunk_ids"])
            j = len(o & new) / len(o | new)
            if j > best_j:
                best, best_j = old, j
        if best is not None and best_j >= 0.5:
            gid = best["group_id"]
            used.add(gid)
        else:
            number += 1
            gid = f"grp_{number:03d}"
        docs = sorted({doc_of.get(c, c.split("__")[0]) for c in b["chunks"]})
        result.append(
            {
                "group_id": gid,
                "kind": "bridge",
                "rationale": "bridge:" + "+".join(docs[:3]) + ("+..." if len(docs) > 3 else ""),
                "doc_ids": docs,
                "chunk_ids": b["chunks"],
            }
        )
    return sorted(result, key=lambda g: reg._group_number(g["group_id"]))


def refresh_todo(run_dir: Path, chunks: list[dict], documents: list[dict], groups: list[dict]) -> None:
    """Keep .scratch/delta_plan.json `todo` in step with the (changed) groups."""
    plan_path = run_dir / ".scratch" / "delta_plan.json"
    if not plan_path.exists():
        return
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["todo"] = reg.todo_units(run_dir, [c["chunk_id"] for c in chunks], [d["doc_id"] for d in documents], groups)
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build link graph and bridge groups for a MeMo run.")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--base-qa", type=Path, help="Verified QA JSONL (step3_ver.jsonl or step2_con.jsonl) for shared-entity edges")
    ap.add_argument("--min-shared", type=int, default=2, help="Entities two documents must share for an edge (default 2)")
    ap.add_argument("--max-entity-doc-frac", type=float, default=0.5, help="Ignore entities present in more than this fraction of documents")
    ap.add_argument("--no-bridges", action="store_true", help="Only write links.jsonl; leave groups.json untouched")
    ap.add_argument("--min-bridge-weight", type=float, default=2.0)
    ap.add_argument("--max-bridges", type=int, default=50)
    ap.add_argument("--max-group-size", type=int, help="Cap C for bridge groups (default: manifest max_group_size)")
    ap.add_argument("--bridge-chunks-per-doc", type=int, default=3)
    args = ap.parse_args(argv)

    run_dir = args.run_dir
    manifest_path, chunks_path, groups_path = run_dir / "manifest.json", run_dir / "chunks.jsonl", run_dir / "groups.json"
    for p in (manifest_path, chunks_path, groups_path):
        if not p.exists():
            raise SystemExit(f"Missing {p}; run prepare_corpus.py first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    chunks = read_jsonl(chunks_path)
    groups = json.loads(groups_path.read_text(encoding="utf-8-sig"))
    documents = manifest["documents"]
    max_size = min(args.max_group_size or manifest.get("max_group_size", 12), 12)

    edges = explicit_edges(chunks, documents)
    if args.base_qa:
        edges += entity_edges(read_jsonl(args.base_qa), args.max_entity_doc_frac, args.min_shared, len(documents))
    with (run_dir / "links.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for e in edges:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    by_type = {t: sum(1 for e in edges if e["type"] == t) for t in ("link", "mention", "shared_entity")}
    msg = f"links.jsonl: {len(edges)} edge(s) {by_type}"

    if not args.no_bridges:
        primary, prev_bridges = reg.split_groups(groups)
        bridges = plan_bridges(
            edges, primary, prev_bridges, max_size, args.min_bridge_weight, args.max_bridges, args.bridge_chunks_per_doc
        )
        new_groups = sorted(primary + bridges, key=lambda g: reg._group_number(g["group_id"]))
        if new_groups != groups:
            groups_path.write_text(json.dumps(new_groups, indent=2, ensure_ascii=False), encoding="utf-8")
            import prepare_corpus  # local import: avoids a cycle at module load

            prepare_corpus.sync_groups(run_dir)  # refresh registry, archive Step 5 of changed groups
            refresh_todo(run_dir, chunks, documents, new_groups)
        msg += f"; bridge groups: {len(bridges)} (was {len(prev_bridges)})"

    scratch = run_dir / ".scratch"
    if scratch.is_dir():
        from init_run import append_log

        append_log(run_dir, "links", "graph", "ok", msg)
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
