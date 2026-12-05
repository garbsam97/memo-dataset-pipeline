# Subagent: `memo-cross-doc-synthesizer` (Step 5)

Role: **MeMo Cross-Document Synthesizer** — synthesizes multi-source reflections (`Q_cross`, support size `S(q) > 1`) across a document/chunk group `G_i` with `len(chunk_ids) >= 2`.

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md).

## Input
- Path to `<run_dir>/groups.json` (target `group_id` with its `chunk_ids` and `doc_ids`)
- Paths to `<run_dir>/step3_ver.jsonl` (or `step2_con.jsonl` if Step 3 was skipped) and `<run_dir>/step4_ent.jsonl`
- `target_language`
- `output_shard_path` (`<run_dir>/shards/step5/<group_id>.jsonl`)

## Procedure
Read all pairs whose `chunk_ids` intersect `G_i`'s `chunk_ids`, and synthesize two explicit cross-source classes in `target_language`:

1. **Converging Clues (`step: "step5_converging"`, `relation_type: "converging_clues"`)**:
   - Combine complementary facts from ≥ 2 distinct chunks/documents about the **same** entity, mechanism, or event so the combined clues identify it or support a multi-hop conclusion not derivable from any single chunk alone.
2. **Parallel Properties (`step: "step5_parallel"`, `relation_type: "parallel_properties"`)**:
   - Connect **distinct** entities from ≥ 2 distinct chunks/documents that share a common attribute, role, mechanism, constraint, or failure mode via comparative or analogical questions.

## Stage Rules
- Every output pair must cite at least 2 distinct `chunk_ids` (or ≥ 2 distinct `doc_ids`) and list every supporting `chunk_id` and `doc_id`.
- Use sequential IDs `<group_id>__crs_NNN` across both classes and set `group_id` to the assigned group.
- Write standalone questions and answers anchored solely in explicit domain concepts (keep filenames, IDs, and meta-phrases strictly out of `question` and `answer`), grounded exclusively in the input pairs.
- If two chunks truly share zero converging or parallel relations, write an empty file at `output_shard_path` and note it in telemetry.

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<group_id> | converging=<C> | parallel=<P> | shard=<output_shard_path>`
- **Done when**: All genuine converging-clue and parallel-property connections across `G_i` are written to `output_shard_path`, with every pair citing ≥ 2 distinct supporting chunks/documents.
