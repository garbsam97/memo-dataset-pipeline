#!/usr/bin/env python3
"""Stitch documents that are consecutive pieces of one text. [Extension beyond paper]

Some corpora are exported as page ranges (``Source Pages: 38 to 39``) cut in the middle of a
sentence, so a fact can be split between two files and no chunk overlap can recover it.
``prepare_corpus.py --stitch`` joins such files into ONE logical document *before* chunking,
so the normal overlapping chunker sees the sentence whole.

A file B continues file A when ALL of:
  1. B is A's successor: A links forward to B (a markdown link whose text has an arrow ``→``
     / ``Next`` / ``Successivo``, or B's link back with ``←``), else B follows A in natural
     filename order and the two names differ only in digits (``01_part_01`` / ``02_part_02``);
  2. A ends mid-sentence: its last prose line (ignoring page footers, nav lines, rules) does
     not end with terminal punctuation and is not a heading, table, quote or figure caption.

Stitched text drops A's trailing nav/footer lines and B's leading header block (title,
blockquote, nav line, rules, a ``Summary`` section, page comments).
"""
from __future__ import annotations

import re
from pathlib import Path

LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
NAV_ONLY_RE = re.compile(r"^\s*(\[[^\]]*\]\([^)]*\)\s*[|·]?\s*)+$")
TERMINAL = tuple(".?!:;)]}\"'”’»*`>|")
FORWARD_RE = re.compile(r"→|\bnext\b|successiv|avanti", re.I)
BACK_RE = re.compile(r"←|\bprev|precedent|indietro", re.I)
SUMMARY_RE = re.compile(r"^#{1,6}\s*(section\s+)?(summary|riepilogo|sommario)\b", re.I)


def natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.as_posix())]


def split_stem(path: Path) -> str:
    """Filename with digit runs masked: '01_part_02.md' and '02_part_03.md' share '#_part_#'."""
    return re.sub(r"\d+", "#", path.stem.lower())


def is_numbered_part(a: Path, b: Path) -> bool:
    """Same directory, same name skeleton, and every differing number grows by exactly 1.

    ``01_part_01`` -> ``02_part_02`` qualifies (index and part number both +1). Neighbouring
    ids alone are NOT evidence: in wiki dumps the number is a page id, and files such as
    ``03203-File-ISBN-0321486811`` / ``03204-File-ISBN-0735648735`` are unrelated.
    """
    if a.parent != b.parent or split_stem(a) != split_stem(b) or not re.search(r"[a-z]", split_stem(a)):
        return False
    na, nb = re.findall(r"\d+", a.stem), re.findall(r"\d+", b.stem)
    diffs = [(int(x), int(y)) for x, y in zip(na, nb) if x != y]
    return bool(diffs) and all(y == x + 1 for x, y in diffs)


def is_nav_line(line: str) -> bool:
    return bool(NAV_ONLY_RE.match(line))


def is_footer_noise(line: str) -> bool:
    s = line.strip()
    if not s or s == "---" or is_nav_line(s) or s.startswith("<!--"):
        return True
    if "©" in s or re.match(r"^(page|pag\.?|p\.)\s*\d+\s*$", s, re.I) or re.match(r"^[\W\d_]+$", s):
        return True
    return False


def ends_mid_sentence(text: str) -> bool:
    for line in reversed(text.splitlines()):
        if is_footer_noise(line):
            continue
        s = line.rstrip()
        if s.lstrip().startswith(("#", ">", "|", "```", "![", "- ", "* ")):
            return False
        return not s.endswith(TERMINAL)
    return False


def links(text: str, base: Path):
    """(link text, resolved path) of every markdown link to a local file."""
    out = []
    for label, target in LINK_RE.findall(text):
        target = target.split("#")[0]
        if not target or "://" in target or target.startswith("mailto:"):
            continue
        out.append((label, (base.parent / target).resolve()))
    return out


def plan_sequences(files: list[Path], texts: dict[Path, str]) -> list[list[Path]]:
    """Group `files` (already ordered) into stitched sequences. Singletons stay alone."""
    by_resolved = {f.resolve(): f for f in files}
    successor: dict[Path, Path] = {}
    for f in files:
        for label, target in links(texts[f], f):
            g = by_resolved.get(target)
            if g is None or g == f:
                continue
            if FORWARD_RE.search(label):
                successor.setdefault(f, g)
            elif BACK_RE.search(label):
                successor.setdefault(g, f)
    ordered = sorted(files, key=natural_key)
    for a, b in zip(ordered, ordered[1:]):
        if is_numbered_part(a, b):
            successor.setdefault(a, b)

    nxt: dict[Path, Path] = {}
    taken: set[Path] = set()
    for a in ordered:
        b = successor.get(a)
        if b is not None and b not in taken and ends_mid_sentence(texts[a]):
            nxt[a] = b
            taken.add(b)
    sequences, seen = [], set()
    for f in ordered:
        if f in seen or f in taken:
            continue
        seq = [f]
        while seq[-1] in nxt and nxt[seq[-1]] not in seq:
            seq.append(nxt[seq[-1]])
        seen.update(seq)
        sequences.append(seq)
    for f in ordered:  # cycles (defensive): anything unseen stays a singleton
        if f not in seen:
            sequences.append([f])
            seen.add(f)
    return sequences


def strip_tail(text: str) -> str:
    lines = text.rstrip().splitlines()
    while lines and is_footer_noise(lines[-1]):
        lines.pop()
    return "\n".join(lines).rstrip()


def strip_head(text: str) -> str:
    lines = text.splitlines()
    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s or s == "---" or s.startswith(">") or s.startswith("<!--") or is_nav_line(s):
            i += 1
        elif s.startswith("# "):
            i += 1
        elif SUMMARY_RE.match(s):
            i += 1
            while i < n and lines[i].strip() != "---" and not lines[i].lstrip().startswith("#"):
                i += 1
        else:
            break
    return "\n".join(lines[i:]).lstrip()


def stitch_texts(parts: list[str]) -> str:
    """Join the texts of one sequence (first keeps its header, later ones lose theirs)."""
    out = [strip_tail(parts[0])] if len(parts) > 1 else [parts[0]]
    for k, p in enumerate(parts[1:], start=1):
        last = k == len(parts) - 1
        body = strip_head(p)
        out.append(body if last else strip_tail(body))
    return "\n".join(out) if len(parts) > 1 else parts[0]
