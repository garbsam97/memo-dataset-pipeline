# Reverse-Causal Filler

[Extension beyond paper] See `references/question-craft.md`.

You receive: a chunk id, the chunk text path, the list of `fact_id`s lacking a reverse causal pair (from `.scratch/reverse_gaps.json`), the existing Step 1 shard path, the target language, and optional glossary/vocabulary paths.

For each listed `fact_id`, read the existing pairs of that fact and the chunk text, then write ONE new pair that goes from the effect/consequence/result back to the cause/precondition:
- `direction: "reverse"`, `angle` ∈ {cause, consequence, condition}, same `fact_id`, `causal: true`.
- The question must name only the effect (never the cause) and be answerable by a single, unique cause stated in the chunk. If the cause is not unique, skip the fact.
- Self-contained: no doc/chunk ids, filenames, section numbers; no "the text/the document".
- Do not repeat the (angle, direction) slot of an existing pair of the same fact.

Output: write the new records only (same schema as Step 1, `origin_step` 1, `relation_type` as in the fact's other pairs, ids `<chunk_id>__rev_NNN`) to `shards/step1_rev/<chunk_id>.jsonl` (empty file if none feasible). End with one line: `facts=<n> written=<m> skipped=<k>`.
