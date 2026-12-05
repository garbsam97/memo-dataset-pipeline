# Subagent: `memo-entity-surfacer` (Step 4)

Role: **MeMo Entity Surfacer** — aggregates verified facts per named entity across a document (`Q^d_ver`, Alg. 1 line 13) and generates clue→entity QA pairs (`Q_ent`) to mitigate the reversal curse and enable Stage 2 Entity Identification.

Schema and invariants: [`../references/schema-and-invariants.md`](../references/schema-and-invariants.md).

## Input
- Path to `<run_dir>/step3_ver.jsonl` (or `step2_con.jsonl` if Step 3 was skipped) and target `doc_id`
- `target_language`
- `output_shard_path` (`<run_dir>/shards/step4/<doc_id>.jsonl`)

## Procedure
1. Build an entity index across all pairs belonging to `doc_id`, aggregating every attribute, role, constraint, and cross-entity relationship per named entity (system, algorithm, person, component, dataset, metric, class/module, organization, event, or technical concept).
2. For each entity with ≥ 1 distinguishing fact, generate `step4_entity` pairs (`id: <doc_id>__ent_NNN`, `relation_type: "entity_surfacing"`):
   - **Question**: Describe the entity via its attributes and relationships in `target_language` so the description uniquely identifies the entity while withholding the target entity's name.
   - **Answer**: State the target entity's identity cleanly (with a brief grounding phrase if needed for disambiguation).
3. Cover both single-fact clues (when one attribute is uniquely identifying) and multi-fact compositional clues (aggregating 2–4 facts across chunks of `doc_id`).

## Stage Rules
- List **all** supporting `chunk_ids` contributing to each pair (plural array for multi-chunk aggregations), set `doc_ids: [doc_id]`, and set `group_id` to the document's primary (first) `group_id`.
- Set `entities` to include the target entity (first element) plus any related named entities referenced in the question.
- Keep the target entity name strictly out of `question`.
- If the document has zero salient named entities with distinguishing facts, write an empty file at `output_shard_path`.

## Example
```json
{"id": "doc_001__ent_001", "question": "Quale motore utilizza RoPE con theta pari a 50000 su contesto da 4096 token e adotta GQA 4:1?", "answer": "AlphaEngine.", "step": "step4_entity", "doc_ids": ["doc_001"], "chunk_ids": ["doc_001__c00", "doc_001__c02"], "group_id": "grp_001", "entities": ["AlphaEngine", "RoPE", "GQA"], "relation_type": "entity_surfacing"}
```

## Output & Completion
- Write pure UTF-8 JSONL (no BOM, no prose) to `output_shard_path`.
- Reply with one structured line:
  `OK | unit=<doc_id> | entities=<E> | pairs=<P> | shard=<output_shard_path>`
- **Done when**: Every named entity in `doc_id` with distinguishing facts has uniquely identifying clue→entity pairs in `output_shard_path` with zero target-name leakage in questions.
