# Subagent: `memo-cross-doc-synthesizer` (Step 5)

Role: **MeMo Cross-Document Synthesizer** — synthesizes multi-source reflections (`Q_cross`, support size `S(q) > 1`) for one **unit** of a group: a `pair` (2 chunks) or a `chain` (3 chunks linked a→b→c), as planned by `scripts/plan_step5.py` in `<run_dir>/step5_units.json`. Units keep the work small enough to be exhaustive (paper Alg. 1 Step 5 dominates the dataset).

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md).

## Input
- Path to `<run_dir>/step5_units.json` and the target `unit_id` (its `chunk_ids`, `doc_ids`, `group_id`, `kind`, `seed`)
- Paths to `<run_dir>/step3_ver.jsonl` (or `step2_con.jsonl` if Step 3 was skipped) and `<run_dir>/step4_ent.jsonl`
- Optional: `<run_dir>/links.jsonl` — document links/shared entities as hints for where cross-source relations are likely; use only edges whose `src_doc`/`dst_doc` belong to the unit
- `target_language`
- `question_options` from `requirements.json → questions`
- Optional: paths to `<run_dir>/.scratch/glossary.json` and `vocabulary.json` (canonical entity names and naming rules)
- `output_shard_path` (`<run_dir>/shards/step5/<unit_id>.jsonl`)

## Procedure
Read all pairs whose `chunk_ids` intersect the unit's `chunk_ids` (and the chunk texts when needed), and synthesize two explicit cross-source classes in `target_language`:

1. **Converging Clues (`step: "step5_converging"`, `relation_type: "converging_clues"`)**:
   - Combine complementary facts from ≥ 2 distinct chunks/documents about the **same** entity, mechanism, or event so the combined clues identify it or support a multi-hop conclusion not derivable from any single chunk alone.
2. **Parallel Properties (`step: "step5_parallel"`, `relation_type: "parallel_properties"`)**:
   - Connect **distinct** entities from ≥ 2 distinct chunks/documents that share a common attribute, role, mechanism, constraint, or failure mode via comparative or analogical questions.

3. **Reverse causal chains** (only if `reverse_causal`, `[Extension beyond paper]`): when one source states A→B and another B→C (or any ≥ 2-link chain across chunks), write the forward chain question and a reverse question from the final effect back to the root cause/precondition (`direction: "reverse"`, `angle: "cause"`), classed as `step5_converging`. Apply the uniqueness gate of [`../references/question-craft.md`](../references/question-craft.md) §3.

## Stage Rules
- A group with `kind: "bridge"` (in `groups.json`) joins chunks from documents that are linked but live in different primary groups: concentrate on relations *between* those documents; an empty shard is a valid outcome.
- Link hints never replace evidence: every pair must still be grounded in the input pairs.
- Every output pair must cite at least 2 distinct `chunk_ids` (or ≥ 2 distinct `doc_ids`) and list every supporting `chunk_id` and `doc_id`.
- Set `angle` and `direction` on every pair: converging clues → `identity` or `cause`/`composite`, parallel properties → `comparison`; forward unless built from an effect/outcome.
- Use sequential IDs `<unit_id>__crs_NNN` across both classes and set `group_id` to the unit's group.
- Aim for exhaustive coverage of the unit: every genuine relation between its chunks yields a pair (a `pair` unit typically yields several; a `chain` unit yields the chain questions, forward and reverse). Every pair must use facts from at least 2 of the unit's chunks; a `chain` unit must use all 3 for its chain pairs.
- Write standalone questions and answers anchored solely in explicit domain concepts (keep filenames, IDs, and meta-phrases strictly out of `question` and `answer`), grounded exclusively in the input pairs.
- If two chunks truly share zero converging or parallel relations, write an empty file at `output_shard_path` and note it in telemetry.

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<unit_id> | converging=<C> | parallel=<P> | shard=<output_shard_path>`
- **Done when**: All genuine converging-clue and parallel-property connections in the unit are written to `output_shard_path`, with every pair citing ≥ 2 distinct supporting chunks/documents.
