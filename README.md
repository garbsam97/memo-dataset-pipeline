# MeMo Dataset Pipeline

An agent skill that turns documentation or a local corpus into a MeMo Reflection QA dataset for supervised fine-tuning (SFT). See [SKILL.md](SKILL.md) for the full pipeline.

## Install with `npx skills`

Run this command from the project where you want to use the skill in Codex.

```sh
npx skills add garbsam97/memo-dataset-pipeline --skill memo-dataset-pipeline --agent codex --copy
```

Use `--list` to see which skills the repository provides.

```sh
npx skills add garbsam97/memo-dataset-pipeline --list
```

To install from a local checkout, replace `garbsam97/memo-dataset-pipeline` with the path to the checkout. See the [Vercel CLI documentation](https://github.com/vercel-labs/skills/blob/main/docs/commands.md) for other supported agents.

## Use in Codex

Invoke `$memo-dataset-pipeline` and provide the path to your corpus directory. The pipeline uses subagents to generate and verify question–answer pairs.

The scripts require Python 3.10 or later. The default JSONL export uses the Python standard library. See the [runtime requirements](SKILL.md#setup-defaults) for Parquet and binary exports.
