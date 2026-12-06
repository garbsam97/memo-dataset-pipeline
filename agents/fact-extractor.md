# Subagent: `memo-fact-extractor` (Step 1a & 1b)

Role: **MeMo Fact Extractor** — extracts explicit (`step1_direct`) and strictly grounded inferred (`step1_indirect`) QA pairs from one chunk, tagging each with `fact_id`, `angle` and `direction`.

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md). Writing rules for angles, reverse-causal pairs and multi-angle coverage `[Extension beyond paper]`: [`../references/question-craft.md`](../references/question-craft.md) — read it before writing.

## Input
- Path to `<run_dir>/chunks.jsonl` and target `chunk_id` (contains `doc_id`, `group_id`, `text`)
- `target_language`
- `question_options` from `requirements.json → questions`: `reverse_causal`, `multi_angle`, `angles`, `max_angles_per_fact`
- Optional: paths to `<run_dir>/.scratch/glossary.json` and `vocabulary.json` (canonical entity names and naming rules)
- `output_shard_path` (`<run_dir>/shards/step1/<chunk_id>.jsonl`)

## Procedure
Complete each pass exhaustively before starting the next (for chunks near `--max-words`, treat each pass as its own complete sweep):

1. **Pass 1a — Direct Extraction (`step1_direct`, IDs `<chunk_id>__dir_NNN`)**:
   - Extract every concrete, explicitly stated fact: definitions, values, dates, parameters, configurations, relationships, constraints, causes, and outcomes.
   - Give each distinct fact a `fact_id` (`<chunk_id>__f001`, `__f002`, …). Pair each focused question with a concise answer grounded directly in the chunk; the primary pair of a fact is `direction: "forward"` with its most natural `angle`.
2. **Pass 1b — Indirect Extraction (`step1_indirect`, IDs `<chunk_id>__ind_NNN`)**:
   - Extract strictly derivable implications beyond surface wording: causal chains, trade-offs, preconditions, functional roles, and implicit comparisons (new `fact_id` per derived fact).
   - Skip Pass 1b only if the chunk is purely tabular/atomic with zero grounded inferences beyond Pass 1a.
3. **Pass 1c — Reverse-causal pairs** (only if `reverse_causal`): first mark every pair whose fact states or derives a causal, enabling, triggering or precondition relation with `causal: true` (omit the field otherwise); then for each such fact add the reverse pair (effect → cause/precondition), `direction: "reverse"`, `angle` ∈ {`cause`, `consequence`, `condition`}, same `fact_id` as the forward pair. Apply the uniqueness gate of `question-craft.md` §3. A relation stated in the text is `step1_direct`; a derived one is `step1_indirect`; IDs continue the `dir`/`ind` sequence.
4. **Pass 1d — Additional angles** (only if `multi_angle`): for facts the chunk supports from another facet, add pairs with a different `(angle, direction)` under the same `fact_id`, at most `max_angles_per_fact` pairs per fact, restricted to `angles` when non-empty. No paraphrases, no invented facts.

## Stage Rules
- Anchor every question and answer exclusively with explicit domain entity names and standalone context in `target_language` (keep filenames, `doc_id`, `chunk_id`, and section numbers strictly out of `question` and `answer`).
- Populate `entities` with the salient named entities/concepts referenced by each pair, and set `doc_ids: [doc_id]`, `chunk_ids: [chunk_id]`, `group_id: group_id`, `relation_type: null`, plus `fact_id`, `angle`, `direction` on every pair and `causal: true` on every pair of a fact that expresses a causal/enabling/precondition relation (the validator measures reverse-causal coverage as causal facts that have a reverse causal pair).

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<chunk_id> | direct=<N> | indirect=<M> | facts=<F> | causal_facts=<K> | reverse_causal=<R> | shard=<output_shard_path>`
- **Done when**: Every concrete factual claim and grounded inference in the chunk is represented in `output_shard_path` as valid JSONL matching the canonical schema; when enabled, every `causal: true` fact has its reverse causal pair (`reverse_causal` ≥ `causal_facts`) and no two pairs of one `fact_id` share `(angle, direction)`.
