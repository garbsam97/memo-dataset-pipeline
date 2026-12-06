#!/usr/bin/env python3
"""Initialise a MeMo run directory: requirements.json template, .scratch/ layout, ops log.

Subcommands:
  init   Create <run_dir>, .scratch/ (with its .gitignore) and a requirements.json
         template. Never overwrites existing files.
  check  Validate <run_dir>/requirements.json (exit 1 with a list of problems).
  log    Append one JSON line to <run_dir>/.scratch/ops.log.

Contract: references/requirements-and-scratch.md
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from qa_taxonomy import ANGLES, DEFAULT_MAX_ANGLES_PER_FACT

SCHEMA_VERSION = 1
DOMAINS = {"technical", "factual", "code", "narrative", "mixed"}
MODES = {"new", "incremental"}
TRAININGS = {"full_sft", "lora"}
FORMATS = {"jsonl", "json", "parquet", "bin", "all"}
BIN_DTYPES = {"uint16", "uint32"}
LOG_STATUSES = {"ok", "skipped", "error"}

TEMPLATE: dict = {
    "schema_version": SCHEMA_VERSION,
    "corpus_name": None,
    "docs_dir": None,
    "mode": "new",
    "target_language": None,
    "domain": None,
    "memory_model": {"name": None, "params_b": None, "tokenizer": None, "training": "full_sft"},
    "executive_model": None,
    "chunking": {"max_words": 4000, "overlap_ratio": 0.1, "max_group_size": 12, "stitch": False},
    "pipeline": {"run_step2": True, "run_step3": True, "abstention": False, "abstention_ratio": 0.1},
    "questions": {"reverse_causal": True, "multi_angle": True, "angles": [], "max_angles_per_fact": DEFAULT_MAX_ANGLES_PER_FACT},
    "export": {
        "formats": ["jsonl"],
        "val_ratio": 0.05,
        "seed": 42,
        "system_prompt": None,
        "allow_filenames": [],
        "bin_dtype": "uint16",
    },
}

SCRATCH_FILES = {
    "doc_index.json": {"documents": []},
    "glossary.json": {"terms": []},
    "vocabulary.json": {"preferred": {}, "avoid": [], "language": None},
}


def _write_new(path: Path, text: str) -> bool:
    """Create *path* only if absent. Returns True when written."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def init_run(run_dir: Path) -> list[str]:
    created: list[str] = []
    scratch = run_dir / ".scratch"
    (scratch / "notes").mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)

    def dump(obj: object) -> str:
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"

    items = {
        run_dir / "requirements.json": dump(TEMPLATE),
        scratch / ".gitignore": "*\n",
        scratch / "chunks_view.jsonl": "",
        scratch / "ops.log": "",
    }
    items.update({scratch / name: dump(body) for name, body in SCRATCH_FILES.items()})
    for path, text in items.items():
        if _write_new(path, text):
            created.append(str(path.relative_to(run_dir)))
    return created


def validate_requirements(req: dict) -> list[str]:
    errs: list[str] = []

    def need(cond: bool, msg: str) -> None:
        if not cond:
            errs.append(msg)

    def section(name: str) -> dict:
        val = req.get(name)
        if not isinstance(val, dict):
            errs.append(f"'{name}' must be an object")
            return {}
        return val

    need(req.get("schema_version") == SCHEMA_VERSION, f"schema_version must be {SCHEMA_VERSION}")
    for key in ("corpus_name", "docs_dir", "target_language"):
        need(isinstance(req.get(key), str) and req[key].strip() != "", f"'{key}' is required (non-empty string)")
    need(req.get("mode") in MODES, f"'mode' must be one of {sorted(MODES)}")
    need(req.get("domain") in DOMAINS, f"'domain' must be one of {sorted(DOMAINS)}")

    mm = section("memory_model")
    params = mm.get("params_b")
    need(isinstance(params, (int, float)) and not isinstance(params, bool) and params > 0,
         "memory_model.params_b must be a positive number")
    need(mm.get("training") in TRAININGS, f"memory_model.training must be one of {sorted(TRAININGS)}")

    ch = section("chunking")
    need(isinstance(ch.get("max_words"), int) and ch["max_words"] > 0, "chunking.max_words must be a positive integer")
    ov = ch.get("overlap_ratio")
    need(isinstance(ov, (int, float)) and 0 <= ov < 1, "chunking.overlap_ratio must be in [0, 1)")
    mg = ch.get("max_group_size")
    need(isinstance(mg, int) and 2 <= mg <= 12, "chunking.max_group_size must be an integer in [2, 12]")
    need(ch.get("stitch", False) in (True, False), "chunking.stitch must be a boolean")

    pl = section("pipeline")
    for key in ("run_step2", "run_step3", "abstention"):
        need(isinstance(pl.get(key), bool), f"pipeline.{key} must be boolean")
    ar = pl.get("abstention_ratio")
    need(isinstance(ar, (int, float)) and 0 < ar <= 0.3, "pipeline.abstention_ratio must be in (0, 0.3]")
    if req.get("domain") != "narrative" and pl.get("run_step2") is False:
        errs.append("pipeline.run_step2=false is only allowed for domain 'narrative' (App. E.1)")
    if req.get("domain") != "narrative" and pl.get("run_step3") is False:
        errs.append("pipeline.run_step3=false is only allowed for domain 'narrative' (App. E.1)")

    qs = section("questions")
    for key in ("reverse_causal", "multi_angle"):
        need(isinstance(qs.get(key), bool), f"questions.{key} must be boolean")
    angles = qs.get("angles")
    need(isinstance(angles, list) and all(a in ANGLES for a in angles),
         f"questions.angles must be a list drawn from {list(ANGLES)} (empty = all)")
    mx = qs.get("max_angles_per_fact", DEFAULT_MAX_ANGLES_PER_FACT)
    need(isinstance(mx, int) and not isinstance(mx, bool) and 1 <= mx <= 6, "questions.max_angles_per_fact must be an integer in [1, 6]")

    ex = section("export")
    fmts = ex.get("formats")
    need(isinstance(fmts, list) and fmts and all(f in FORMATS for f in fmts),
         f"export.formats must be a non-empty list drawn from {sorted(FORMATS)}")
    vr = ex.get("val_ratio")
    need(isinstance(vr, (int, float)) and 0 <= vr < 0.5, "export.val_ratio must be in [0, 0.5)")
    need(isinstance(ex.get("seed"), int), "export.seed must be an integer")
    need(ex.get("bin_dtype") in BIN_DTYPES, f"export.bin_dtype must be one of {sorted(BIN_DTYPES)}")
    need(isinstance(ex.get("allow_filenames"), list), "export.allow_filenames must be a list")
    if isinstance(fmts, list) and ("bin" in fmts or "all" in fmts):
        need(bool(mm.get("tokenizer")), "memory_model.tokenizer is required when export.formats includes 'bin'")
    sp = ex.get("system_prompt")
    need(sp is None or isinstance(sp, str), "export.system_prompt must be null or a string")
    return errs


def load_requirements(run_dir: Path) -> dict:
    path = run_dir / "requirements.json"
    if not path.exists():
        raise SystemExit(f"Missing {path}; run 'init_run.py init --run-dir {run_dir}' first.")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}")


def append_log(run_dir: Path, step: str, unit: str, status: str, note: str) -> dict:
    scratch = run_dir / ".scratch"
    if not scratch.is_dir():
        raise SystemExit(f"{scratch} does not exist; run 'init_run.py init' first.")
    if status not in LOG_STATUSES:
        raise SystemExit(f"--status must be one of {sorted(LOG_STATUSES)}")
    entry = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step": step,
        "unit": unit,
        "status": status,
        "note": note,
    }
    with (scratch / "ops.log").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialise and check a MeMo run directory.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Create run dir, .scratch/ and requirements.json template")
    p_init.add_argument("--run-dir", required=True, type=Path)

    p_check = sub.add_parser("check", help="Validate requirements.json")
    p_check.add_argument("--run-dir", required=True, type=Path)

    p_log = sub.add_parser("log", help="Append an entry to .scratch/ops.log")
    p_log.add_argument("--run-dir", required=True, type=Path)
    p_log.add_argument("--step", required=True)
    p_log.add_argument("--unit", required=True)
    p_log.add_argument("--status", default="ok")
    p_log.add_argument("--note", default="")

    args = parser.parse_args(argv)

    if args.cmd == "init":
        created = init_run(args.run_dir)
        print(f"Run directory ready: {args.run_dir}")
        for rel in created:
            print(f"  created {rel}")
        if not created:
            print("  nothing to create (already initialised)")
        return 0
    if args.cmd == "check":
        errs = validate_requirements(load_requirements(args.run_dir))
        if errs:
            print("requirements.json is not valid:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1
        print("requirements.json OK")
        return 0
    append_log(args.run_dir, args.step, args.unit, args.status, args.note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
