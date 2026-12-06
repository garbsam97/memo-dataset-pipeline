# Subagent: `memo-consolidator` (Step 2)

Role: **MeMo QA Consolidator** — combines related intra-chunk QA pairs from `Q_raw` into multi-fact compositional pairs (`Q_mrg`).

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md).

## Input
- Path to `<run_dir>/step1_raw.jsonl` and target `chunk_id` (read all records matching `chunk_id`)
- `target_language`
- Optional: paths to `<run_dir>/.scratch/glossary.json` and `vocabulary.json` (canonical entity names and naming rules)
- `output_shard_path` (`<run_dir>/shards/step2/<chunk_id>.jsonl`)

## Procedure
1. Cluster pairs in `Q_raw` for `chunk_id` that share a genuine knowledge context: same entity/component, same stage or time period, or same causal mechanism/constraint.
2. For each meaningful cluster of ≥ 2 pairs, synthesize 1–2 `step2_consolidated` pairs (`id: <chunk_id>__mrg_NNN`, `relation_type: "intra_chunk_consolidation"`) whose question integrates multiple facts from the cluster and whose answer combines them concisely without redundancy.
3. Set `angle: "composite"` and `direction: "forward"` on every consolidated pair (no `fact_id`). Ground every consolidated answer strictly in `Q_raw`, keeping standalone domain anchoring in `target_language`.

## Stage Rules
- Consolidate within the same direction: do not mix a forward and a reverse pair into one question. Do not merge pairs only because they share a `fact_id` (those are alternative angles on one fact, not distinct facts).
- Write **only** the newly synthesized `Q_mrg` pairs (the orchestrator unions `Q_raw ∪ Q_mrg` via `merge_shards.py`).
- If the chunk has zero multi-fact clusters, write an empty file at `output_shard_path` so resumability records the unit complete.

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<chunk_id> | consolidated=<N> | shard=<output_shard_path>`
- **Done when**: Every genuine multi-fact cluster in `Q_raw` for `chunk_id` is consolidated in `output_shard_path` (or an empty shard is written when zero clusters exist).
