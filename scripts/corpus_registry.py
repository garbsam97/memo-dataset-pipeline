"""Stable ids, registry and delta logic for incremental MeMo runs.

Used by prepare_corpus.py. Pure functions (no I/O) are separated from the small
I/O helpers so the delta rules can be unit-tested.

Contract: references/schema-and-invariants.md (registry.json) and SKILL.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

REGISTRY_VERSION = 1
REGISTRY_NAME = "registry.json"
STAGES = ("step1", "step2", "step3", "step4", "step5")
STAGE_UNIT = {"step1": "chunk", "step2": "chunk", "step3": "chunk", "step4": "doc", "step5": "group"}

# Merged files per stage: when shards of stage S go stale, merged files of S and
# every later stage are moved aside (earlier stages stay valid), plus the final exports.
MERGED_BY_STAGE = {
    "step1": ("step1_raw.jsonl",),
    "step2": ("step2_con.jsonl",),
    "step3": ("step3_ver.jsonl",),
    "step4": ("step4_ent.jsonl",),
    "step5": ("step5_cross.jsonl",),
}
FINAL_FILES = ("report.json",)
STEP5_UNITS_NAME = "step5_units.json"
MERGED_GLOBS = ("qa_pairs.*", "memo_sft*")
MERGED_DIRS = ("bin", "bin_train", "bin_val")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_doc_id(rel_path: str, taken: dict[str, str]) -> str:
    """Content-independent id derived from the relative path: `doc_<hex>`.

    Adding or removing other documents never changes it. `taken` maps ids already
    issued in this run to their path, to resolve (very unlikely) collisions.
    """
    digest = sha256_text(rel_path)
    for n in range(8, len(digest) + 1, 2):
        cand = f"doc_{digest[:n]}"
        if taken.get(cand, rel_path) == rel_path:
            return cand
    raise RuntimeError(f"cannot derive a unique doc id for {rel_path}")


def balanced_batches(items: list, max_size: int) -> list[list]:
    """Partition items into batches of <= max_size, avoiding an orphan batch of size 1."""
    if len(items) <= max_size:
        return [items] if items else []
    batches = [items[i : i + max_size] for i in range(0, len(items), max_size)]
    if len(batches) >= 2 and len(batches[-1]) == 1 and max_size >= 3:
        moved = batches[-2].pop()
        batches[-1].insert(0, moved)
    return batches


def _group_number(group_id: str) -> int:
    m = re.fullmatch(r"grp_(\d+)", group_id)
    return int(m.group(1)) if m else 0


def is_bridge(group: dict) -> bool:
    return group.get("kind") == "bridge"


def split_groups(groups: list[dict]) -> tuple[list[dict], list[dict]]:
    """(primary, bridge). Primary groups partition chunks; bridge groups overlap them."""
    return [g for g in groups if not is_bridge(g)], [g for g in groups if is_bridge(g)]


def carry_bridges(bridges: list[dict], docs: list[dict]) -> list[dict]:
    """Keep bridge groups across runs, dropping vanished chunks and bridges left with < 2 chunks."""
    doc_of = {c: d["doc_id"] for d in docs for c in d["chunk_ids"]}
    out = []
    for g in bridges:
        cids = [c for c in g.get("chunk_ids", []) if c in doc_of]
        if len(cids) >= 2:
            out.append({**g, "kind": "bridge", "chunk_ids": cids, "doc_ids": sorted({doc_of[c] for c in cids})})
    return out


def assign_groups(
    prev_groups: list[dict], docs: list[dict], max_size: int, reserved_ids: tuple[str, ...] = ()
) -> list[dict]:
    """Stable group assignment.

    Existing groups (from the previous groups.json, possibly hand-edited) keep their
    id and surviving chunks. Only chunks without a group are placed:
      - chunks of a known document join that document's group if there is room;
      - new multi-chunk documents get their own groups;
      - new single-chunk documents join a folder group with room, else open new ones.
    `docs` items need: doc_id, source_rel_path, chunk_ids.
    """
    live = {cid for d in docs for cid in d["chunk_ids"]}
    doc_of = {cid: d["doc_id"] for d in docs for cid in d["chunk_ids"]}
    groups: list[dict] = []
    for g in prev_groups:
        cids = [c for c in g.get("chunk_ids", []) if c in live]
        if cids:
            groups.append({
                "group_id": g["group_id"],
                "rationale": g.get("rationale", "carried_over"),
                "doc_ids": sorted({doc_of[c] for c in cids}),
                "chunk_ids": cids,
            })
    next_no = max(
        [_group_number(g["group_id"]) for g in groups]
        + [_group_number(g["group_id"]) for g in prev_groups]
        + [_group_number(i) for i in reserved_ids]
        + [0]
    ) + 1

    def new_group(rationale: str, cids: list[str]) -> dict:
        nonlocal next_no
        g = {"group_id": f"grp_{next_no:03d}", "rationale": rationale, "doc_ids": [], "chunk_ids": list(cids)}
        next_no += 1
        groups.append(g)
        return g

    placed = {c for g in groups for c in g["chunk_ids"]}
    group_of_doc: dict[str, dict] = {}
    for g in groups:
        for c in g["chunk_ids"]:
            group_of_doc.setdefault(doc_of[c], g)

    pending_single: dict[str, list[dict]] = {}
    for d in docs:
        free = [c for c in d["chunk_ids"] if c not in placed]
        if not free:
            continue
        home = group_of_doc.get(d["doc_id"])
        if home is not None:
            while free and len(home["chunk_ids"]) < max_size:
                home["chunk_ids"].append(free.pop(0))
            for sub in balanced_batches(free, max_size):
                new_group(f"multi_chunk_doc:{d['source_rel_path']}", sub)
        elif len(d["chunk_ids"]) > 1:
            for sub in balanced_batches(free, max_size):
                g = new_group(f"multi_chunk_doc:{d['source_rel_path']}", sub)
                group_of_doc.setdefault(d["doc_id"], g)
        else:
            parent = str(Path(d["source_rel_path"]).parent).replace("\\", "/")
            target = next(
                (g for g in groups if g["rationale"] == f"folder:{parent}" and len(g["chunk_ids"]) < max_size),
                None,
            )
            if target is not None:
                target["chunk_ids"].extend(free)
            else:
                pending_single.setdefault(parent, []).append(d)
    for parent in sorted(pending_single):
        for batch in balanced_batches(pending_single[parent], max_size):
            new_group(f"folder:{parent}", [c for d in batch for c in d["chunk_ids"]])

    for g in groups:
        g["doc_ids"] = sorted({doc_of[c] for c in g["chunk_ids"]})
    groups.sort(key=lambda g: _group_number(g["group_id"]))
    return groups


def compute_delta(prev: dict | None, docs: list[dict], groups: list[dict]) -> dict:
    """Classify documents/chunks against the previous registry and derive stale units.

    `docs` items need: doc_id, sha256, chunk_ids, chunk_sha (chunk_id -> sha256).
    Returns {"documents": {...}, "chunks": {...}, "stale": {stage: sorted units}}.
    Stale units are those whose shard (if present) was produced from outdated input.
    """
    p_docs = (prev or {}).get("documents", {})
    p_chunks = (prev or {}).get("chunks", {})
    p_groups = (prev or {}).get("groups", {})

    new_chunks = {c: s for d in docs for c, s in d["chunk_sha"].items()}
    ch_added = sorted(c for c in new_chunks if c not in p_chunks)
    ch_removed = sorted(c for c in p_chunks if c not in new_chunks)
    ch_changed = sorted(c for c in new_chunks if c in p_chunks and p_chunks[c]["sha256"] != new_chunks[c])
    ch_unchanged = sorted(c for c in new_chunks if c in p_chunks and p_chunks[c]["sha256"] == new_chunks[c])

    new_doc_ids = {d["doc_id"] for d in docs}
    doc_added = sorted(i for i in new_doc_ids if i not in p_docs)
    doc_removed = sorted(i for i in p_docs if i not in new_doc_ids)
    touched = set(ch_added) | set(ch_removed) | set(ch_changed)
    prev_doc_of = {c: v["doc_id"] for c, v in p_chunks.items()}
    doc_of = {c: d["doc_id"] for d in docs for c in d["chunk_ids"]}
    doc_changed = sorted(
        {doc_of.get(c) or prev_doc_of.get(c) for c in touched} - set(doc_added) - set(doc_removed) - {None}
    )
    doc_unchanged = sorted(new_doc_ids - set(doc_added) - set(doc_changed))

    stale_chunks = set(ch_added) | set(ch_changed) | set(ch_removed)
    stale_docs = set(doc_added) | set(doc_changed) | set(doc_removed)

    stale_groups: set[str] = set(p_groups) - {g["group_id"] for g in groups}
    for g in groups:
        gid, cids = g["group_id"], set(g["chunk_ids"])
        prior = p_groups.get(gid)
        if (
            prior is None
            or set(prior["chunk_ids"]) != cids
            or cids & stale_chunks
            or {doc_of[c] for c in cids} & stale_docs
        ):
            stale_groups.add(gid)

    return {
        "documents": {"added": doc_added, "changed": doc_changed, "removed": doc_removed, "unchanged": doc_unchanged},
        "chunks": {"added": ch_added, "changed": ch_changed, "removed": ch_removed, "unchanged": ch_unchanged},
        "stale": {
            "step1": sorted(stale_chunks),
            "step2": sorted(stale_chunks),
            "step3": sorted(stale_chunks),
            "step4": sorted(stale_docs),
            "step5": sorted(stale_groups),
        },
    }


def stale_for_group_edit(prev: dict, groups: list[dict]) -> list[str]:
    """Group ids whose chunk set differs from the registry (hand-edited groups.json)."""
    p_groups = prev.get("groups", {})
    now = {g["group_id"]: set(g["chunk_ids"]) for g in groups}
    changed = {gid for gid, cids in now.items() if gid not in p_groups or set(p_groups[gid]["chunk_ids"]) != cids}
    return sorted(changed | (set(p_groups) - set(now)))


# ---------------------------------------------------------------- I/O helpers

def load_registry(run_dir: Path) -> dict | None:
    path = run_dir / REGISTRY_NAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig"))


def build_registry(prev: dict | None, generation: int, params: dict, docs: list[dict], groups: list[dict]) -> dict:
    return {
        "version": REGISTRY_VERSION,
        "generation": generation,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "params": params,
        "documents": {
            d["doc_id"]: {"path": d["source_rel_path"], "sha256": d["sha256"], "chunk_ids": d["chunk_ids"]} for d in docs
        },
        "chunks": {c: {"doc_id": d["doc_id"], "sha256": s} for d in docs for c, s in d["chunk_sha"].items()},
        "groups": {g["group_id"]: {"chunk_ids": g["chunk_ids"]} for g in groups},
    }


def write_registry(run_dir: Path, registry: dict) -> None:
    (run_dir / REGISTRY_NAME).write_text(json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8")


def _valid_jsonl(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            return all(json.loads(line) is not None for line in fh if line.strip())
    except (OSError, ValueError):
        return False


def existing_units(run_dir: Path, stage: str) -> set[str]:
    d = run_dir / "shards" / stage
    return {p.stem for p in d.glob("*.jsonl") if _valid_jsonl(p)} if d.is_dir() else set()


def _unique(dest: Path) -> Path:
    cand, i = dest, 1
    while cand.exists():
        cand, i = dest.with_name(f"{dest.name}.{i}"), i + 1
    return cand


def archive_stale(run_dir: Path, generation: int, stale: dict[str, list[str]], purge_merged: bool = True) -> list[str]:
    """Move stale shards (and derived merged files) under .scratch/stale/g<generation>/.

    Nothing is deleted. Returns the archived paths relative to run_dir.
    """
    root = run_dir / ".scratch" / "stale" / f"g{generation:03d}"
    moved: list[str] = []

    def move(src: Path) -> None:
        dest = _unique(root / src.relative_to(run_dir))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        moved.append(str(src.relative_to(run_dir)).replace("\\", "/"))

    for stage, units in stale.items():
        for unit in units:
            shard = run_dir / "shards" / stage / f"{unit}.jsonl"
            if shard.exists():
                move(shard)
    if moved and purge_merged:
        stale_stages = [st for st in STAGES if stale.get(st)]
        first = STAGES.index(stale_stages[0]) if stale_stages else 0
        names = [n for st in STAGES[first:] for n in MERGED_BY_STAGE[st]] + list(FINAL_FILES)
        for name in names:
            if (run_dir / name).exists():
                move(run_dir / name)
        for pattern in MERGED_GLOBS:
            for p in sorted(run_dir.glob(pattern)):
                if p.is_file():
                    move(p)
        for name in MERGED_DIRS:
            if (run_dir / name).is_dir():
                move(run_dir / name)
    return moved


def all_units(stage: str, chunk_ids: list[str], doc_ids: list[str], groups: list[dict]) -> list[str]:
    kind = STAGE_UNIT[stage]
    if kind == "chunk":
        return list(chunk_ids)
    if kind == "doc":
        return list(doc_ids)
    return [g["group_id"] for g in groups if len(g["chunk_ids"]) >= 2]


def step5_unit_ids(run_dir: Path):
    """Unit ids from step5_units.json (pair/chain units) or None when absent."""
    f = run_dir / STEP5_UNITS_NAME
    if not f.exists():
        return None
    data = json.loads(f.read_text(encoding="utf-8"))
    return [u["unit_id"] for u in data.get("units", [])]


def todo_units(run_dir: Path, chunk_ids: list[str], doc_ids: list[str], groups: list[dict]) -> dict[str, list[str]]:
    """Units per stage still lacking a valid shard (what the orchestrator must dispatch)."""
    out = {}
    for stage in STAGES:
        units = all_units(stage, chunk_ids, doc_ids, groups)
        if stage == "step5":
            ids = step5_unit_ids(run_dir)
            if ids is not None:
                units = ids
        out[stage] = sorted(set(units) - existing_units(run_dir, stage))
    return out
