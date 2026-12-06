#!/usr/bin/env python3
"""Plan Step 5 as small units (chunk pairs / chains) instead of whole groups.

[Extension beyond paper] The paper's Step 5 is O(k*C^2*Q^2) over a group; a single
subagent cannot cover that. Here each group is split into *units*:

  pair   2 chunks of the same group (seeded by link evidence, else adjacent order)
  chain  3 chunks a->b->c along link edges (for reverse-causal chains)

Unit ids are content-derived (``s5_<sha256(kind + sorted chunk sha256s)[:10]>``) so a
unit whose chunks did not change keeps its shard. Written to
``<run_dir>/step5_units.json``; orphan shards are archived under .scratch/stale/.

  plan_step5.py --run-dir <run_dir> [--max-pairs-per-group 12] [--max-chains-per-group 4]
"""
from __future__ import annotations

import argparse
import itertools
import json
import shutil
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import corpus_registry as reg  # noqa: E402


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8-sig").splitlines() if l.strip()]


def unit_id(kind: str, shas: list[str]) -> str:
    return "s5_" + reg.sha256_text(kind + "|" + "|".join(sorted(shas)))[:10]


def build_units(groups, chunks, edges, max_pairs=12, max_chains=4):
    by_id = {c["chunk_id"]: c for c in chunks}
    # chunk-pair weight from link evidence
    weight: dict[tuple[str, str], float] = defaultdict(float)
    for e in edges:
        ev = e.get("evidence_chunks", {})
        for ca in ev.get(e["src_doc"], []):
            for cb in ev.get(e["dst_doc"], []):
                weight[tuple(sorted((ca, cb)))] += e.get("weight", 1.0)
    units = []
    for g in groups:
        cids = [c for c in g["chunk_ids"] if c in by_id]
        if len(cids) < 2:
            continue
        order = {c: i for i, c in enumerate(cids)}
        pairs = list(itertools.combinations(sorted(cids, key=order.get), 2))

        def pkey(p):
            same_doc = by_id[p[0]]["doc_id"] == by_id[p[1]]["doc_id"]
            # linked first, then cross-document, then adjacent-in-order
            return (-weight.get(tuple(sorted(p)), 0.0), same_doc, abs(order[p[0]] - order[p[1]]), p)

        chosen = sorted(pairs, key=pkey)[:max_pairs]
        # every chunk must appear in at least one pair
        covered = {c for p in chosen for c in p}
        for c in cids:
            if c not in covered:
                best = min((p for p in pairs if c in p), key=pkey)
                chosen.append(best)
                covered |= set(best)
        for p in chosen:
            units.append({"unit_id": unit_id("pair", [by_id[c]["sha256"] for c in p]), "kind": "pair",
                          "group_id": g["group_id"], "chunk_ids": list(p),
                          "doc_ids": sorted({by_id[c]["doc_id"] for c in p}),
                          "seed": round(weight.get(tuple(sorted(p)), 0.0), 2)})
        # chains a-b-c over positively weighted pairs
        adj: dict[str, set[str]] = defaultdict(set)
        for (a, b), w in weight.items():
            if w > 0 and a in order and b in order:
                adj[a].add(b)
                adj[b].add(a)
        chains = []
        for b in sorted(adj):
            for a, c in itertools.combinations(sorted(adj[b]), 2):
                chains.append((weight[tuple(sorted((a, b)))] + weight[tuple(sorted((b, c)))], (a, b, c)))
        for _, tri in sorted(chains, key=lambda x: (-x[0], x[1]))[:max_chains]:
            units.append({"unit_id": unit_id("chain", [by_id[c]["sha256"] for c in tri]), "kind": "chain",
                          "group_id": g["group_id"], "chunk_ids": list(tri),
                          "doc_ids": sorted({by_id[c]["doc_id"] for c in tri}), "seed": 0.0})
    seen, out = set(), []
    for u in units:
        if u["unit_id"] not in seen:
            seen.add(u["unit_id"])
            out.append(u)
    return out


def archive_orphans(run_dir: Path, generation: int, keep: set[str]) -> list[str]:
    d = run_dir / "shards" / "step5"
    moved = []
    if not d.is_dir():
        return moved
    root = run_dir / ".scratch" / "stale" / f"g{generation:03d}" / "shards" / "step5"
    for p in sorted(d.glob("*.jsonl")):
        if p.stem not in keep:
            root.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(reg._unique(root / p.name)))
            moved.append(f"shards/step5/{p.name}")
    return moved


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--max-pairs-per-group", type=int, default=12)
    ap.add_argument("--max-chains-per-group", type=int, default=4)
    a = ap.parse_args(argv)
    run = a.run_dir
    groups = json.loads((run / "groups.json").read_text(encoding="utf-8-sig"))
    chunks = _jsonl(run / "chunks.jsonl")
    edges = _jsonl(run / "links.jsonl")
    units = build_units(groups, chunks, edges, a.max_pairs_per_group, a.max_chains_per_group)
    reg_path = run / reg.REGISTRY_NAME
    generation = json.loads(reg_path.read_text(encoding="utf-8")).get("generation", 0) if reg_path.exists() else 0
    orphans = archive_orphans(run, generation, {u["unit_id"] for u in units})
    (run / reg.STEP5_UNITS_NAME).write_text(
        json.dumps({"generation": generation, "units": units}, indent=2, ensure_ascii=False), encoding="utf-8")
    plan = run / ".scratch" / "delta_plan.json"
    if plan.exists():
        p = json.loads(plan.read_text(encoding="utf-8"))
        p["todo"] = reg.todo_units(run, [c["chunk_id"] for c in chunks], sorted({c["doc_id"] for c in chunks}), groups)
        plan.write_text(json.dumps(p, indent=2, ensure_ascii=False), encoding="utf-8")
    kinds = defaultdict(int)
    for u in units:
        kinds[u["kind"]] += 1
    print(f"step5 units: {len(units)} ({dict(kinds)}); orphan shards archived: {len(orphans)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
