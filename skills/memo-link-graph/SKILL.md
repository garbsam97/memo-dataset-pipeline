---
name: memo-link-graph
description: >-
  Build the document link graph (explicit links, filename mentions, shared entities) and the
  cross-group "bridge" groups that feed MeMo Step 5, and inspect which documents are connected.
  Use after MeMo Step 4 and before Step 5, or whenever documents were added or changed and
  cross-document coverage must be refreshed.
---

# MeMo Link Graph

Step 5 (cross-document synthesis) only sees chunks that share a group, and groups are capped at `C <= 12`. This skill records how documents relate and adds **bridge groups** for strongly linked documents that ended up in different primary groups. `<memo_dir>` is the repository root containing `scripts/` (two levels above this file). Contract: [`references/schema-and-invariants.md`](../../references/schema-and-invariants.md) (§ Links and bridge groups).

## Procedure

1. **Precondition**: `<run_dir>` has `manifest.json`, `chunks.jsonl`, `groups.json`, and Step 4 is merged. `<base_qa>` = `step3_ver.jsonl` (or `step2_con.jsonl` if Step 3 was skipped).
2. **Build**:
   ```bash
   python "<memo_dir>/scripts/build_links.py" --run-dir <run_dir> --base-qa <base_qa>
   ```
   Writes `<run_dir>/links.jsonl` and updates `groups.json`/`registry.json`. Bridge groups whose chunk set changed get their Step 5 shard archived automatically; re-running with unchanged inputs changes nothing.
3. **Review** (`links.jsonl`, `groups.json`): look at edge counts per type and at each `kind: "bridge"` group. If entity edges look noisy (generic entities everywhere) raise `--min-shared` or lower `--max-entity-doc-frac`; if cross-document relations are clearly missing, lower `--min-bridge-weight`. Use `--no-bridges` to inspect edges without touching groups. Bridge count is capped by `--max-bridges` (default 50) because every bridge adds Step 5 cost.
4. **Hand-off to Step 5**: dispatch `memo-cross-doc-synthesizer` for the units in `.scratch/delta_plan.json` (`todo.step5`) **plus** any bridge group lacking a shard, passing `links.jsonl` as an optional hint file.

## Rules

- `links.jsonl` is derived: regenerate it after any `prepare_corpus.py` run that changed documents; never edit it by hand.
- A chunk's `group_id` stays its primary group; bridge groups only exist in `groups.json` (and as `group_id` of Step 5 pairs they produced).
- An empty Step 5 shard is legitimate for a bridge group (the validator does not require coverage there, unlike primary groups).
- **Done when**: `build_links.py` exits 0 and `links.jsonl` exists; any bridge group is within the group-size cap.
