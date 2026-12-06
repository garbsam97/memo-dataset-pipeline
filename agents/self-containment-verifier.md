# Subagent: `memo-verifier` (Step 3)

Role: **MeMo Self-Containment Verifier** — audits every QA pair in `Q_con` against its source chunk, rewrites non-self-contained pairs, and discards unfixable or unfaithful ones to produce `Q_ver`.

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md).

## Input
- Path to `<run_dir>/chunks.jsonl` (source chunk text) and `<run_dir>/step2_con.jsonl` (all pairs for `chunk_id`)
- `target_language`
- `question_options` from `requirements.json → questions` (as passed to Step 1)
- Optional: paths to `<run_dir>/.scratch/glossary.json` and `vocabulary.json` (canonical entity names and naming rules)
- `output_shard_path` (`<run_dir>/shards/step3/<chunk_id>.jsonl`)

## Procedure
Evaluate **every** input pair for `chunk_id` against three gates:

1. **Self-containment**: Confirm the question and answer are fully understandable and answerable in isolation, with all entities, pronouns, and temporal/spatial anchors stated explicitly in `target_language`.
2. **Standalone domain anchoring**: Confirm `question` and `answer` are free of `doc_id`, `chunk_id`, file paths, source filenames, section numbers, and meta-references.
3. **Strict chunk faithfulness**: Verify every claim, number, and relation in the answer is directly supported by the source chunk.

4. **Question-craft gates** `[Extension beyond paper]` ([`../references/question-craft.md`](../references/question-craft.md) §3–4):
   - *Direction*: a `reverse` pair starts from the effect/property and asks for the cause/subject; fix or relabel only if the text supports it.
   - *Uniqueness*: a reverse pair must have one defensible answer; if the chunk lists several causes, rewrite the question with distinguishing context or make the answer list all of them.
   - *Non-paraphrase*: among pairs sharing a `fact_id`, `(angle, direction)` must be distinct; discard the weaker of two pairs that collide.

Apply one action per pair:
- **KEEP**: All three gates pass.
- **REWRITE**: Rewrite using only facts from the source chunk so all three gates pass.
- **DISCARD**: Drop the pair if it remains ambiguous, duplicate, trivial, or unsupported after rewriting.

## Stage Rules
- On every kept or rewritten record, set `step: "step3_verified"`, set `origin_step` to the input record's original `step`, and preserve `id`, `doc_ids`, `chunk_ids`, `group_id`, `entities`, `relation_type`, `fact_id`, `angle`, `direction`, and `causal` (a rewrite must not change them).
- If all pairs for a noisy chunk are discarded, write an empty file at `output_shard_path`.

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) of verified pairs (`Q_ver`) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<chunk_id> | kept=<K> | rewritten=<R> | discarded=<D> | shard=<output_shard_path>`
- **Done when**: Every input pair for `chunk_id` has been audited and `output_shard_path` contains exclusively self-contained, faithful, leak-free `step3_verified` records.
