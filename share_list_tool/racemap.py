"""Race ground truth in original-line coordinates.

The race labels in ``dataset_cache.pkl`` refer to the *formatted* program text
(comments stripped, then ``clang-format``), not to the original ``.c`` file.
This module maps each labelled line back to the original file by aligning the
token sequences of the two texts.
"""

from __future__ import annotations

import difflib
import os
import pickle
import re

from units import REPO_ROOT

DATASET = os.path.join(REPO_ROOT, "dataset_cache.pkl")

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>[ \t\f\v\r\n]+)
  | (?P<lc>//[^\n]*)
  | (?P<bc>/\*.*?\*/)
  | (?P<str>"(?:\\.|[^"\\\n])*")
  | (?P<chr>'(?:\\.|[^'\\\n])+')
  | (?P<num>\.?[0-9](?:[0-9a-zA-Z_.]|[eEpP][+-])*)
  | (?P<id>[A-Za-z_]\w*)
  | (?P<op><<=|>>=|\.\.\.|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^!~<>=?:;,.()\[\]{}#]|\#\#)
  | (?P<other>.)
""",
    re.S | re.X,
)


def _tokens(text: str) -> list[tuple[str, int]]:
    """(token, 1-based line) for every token outside comments and whitespace."""
    out = []
    for m in _TOKEN_RE.finditer(text):
        if m.lastgroup in ("ws", "lc", "bc"):
            continue
        out.append((m.group(), text.count("\n", 0, m.start()) + 1))
    return out


def _significant(tokens: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Drop ``#include`` lines (the formatter may reorder them) and line-continuation backslashes."""
    include_lines = {
        line for i, (tok, line) in enumerate(tokens[:-1])
        if tok == "#" and tokens[i + 1][0] == "include" for line in (line, tokens[i + 1][1])
    }
    return [(tok, line) for tok, line in tokens if tok != "\\" and line not in include_lines]


def line_map(orig_text: str, fmt_text: str) -> dict[int, int]:
    """Formatted line -> original line, for every formatted line that maps to exactly one original line."""
    a = _significant(_tokens(orig_text))
    b = _significant(_tokens(fmt_text))
    matcher = difflib.SequenceMatcher(None, [t for t, _ in a], [t for t, _ in b], autojunk=False)
    fmt_to_orig: dict[int, set[int]] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(j2 - j1):
                fmt_to_orig.setdefault(b[j1 + k][1], set()).add(a[i1 + k][1])
    return {f: next(iter(o)) for f, o in fmt_to_orig.items() if len(o) == 1}


def _lines(value) -> list[int]:
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


class RaceGT:
    """Access to the race labels, mapped to original lines (cached in a JSON file)."""

    def __init__(self, cache_path: str | None = None):
        self.items: dict[str, dict] = {}
        if os.path.exists(DATASET):
            with open(DATASET, "rb") as f:
                for item in pickle.load(f):
                    self.items[os.path.normpath(item["filename"])] = item
        self.cache_path = cache_path
        self._cache: dict[str, list[dict]] | None = None
        if cache_path and os.path.exists(cache_path):
            import json

            with open(cache_path, encoding="utf-8") as f:
                self._cache = json.load(f)

    def is_racing(self, rel: str) -> bool:
        item = self.items.get(os.path.normpath(rel))
        return bool(item and item.get("race_label"))

    def mapped(self, rel: str) -> list[dict]:
        """Races of one file with lines in original coordinates.

        Each entry: ``shared_variable, key, A [lines], B [lines], fmt {A: [...], B: [...]}``.
        """
        rel = os.path.normpath(rel)
        if self._cache is not None and rel in self._cache:
            return self._cache[rel]
        item = self.items.get(rel)
        if not item or not item.get("race_label"):
            return []
        path = os.path.join(REPO_ROOT, rel)
        with open(path, encoding="utf-8", errors="replace") as f:
            orig_text = f.read()
        lmap = line_map(orig_text, item["code"])
        out = []
        for r in item["race_label"]:
            var = str(r["shared_variable"])
            entry = {
                "shared_variable": var,
                "key": re.sub(r"\[[^\]]*\]", "", var.replace("->", ".")).lstrip("*").strip(),
                "fmt": {"A": _lines(r["lineA"]), "B": _lines(r["lineB"])},
                "A": sorted({lmap[x] for x in _lines(r["lineA"]) if x in lmap}),
                "B": sorted({lmap[x] for x in _lines(r["lineB"]) if x in lmap}),
            }
            out.append(entry)
        return out

    def unmapped_lines(self, rel: str) -> list[int]:
        item = self.items.get(os.path.normpath(rel))
        if not item:
            return []
        path = os.path.join(REPO_ROOT, rel)
        with open(path, encoding="utf-8", errors="replace") as f:
            lmap = line_map(f.read(), item["code"])
        bad = []
        for r in item.get("race_label") or []:
            for side in ("lineA", "lineB"):
                bad += [x for x in _lines(r[side]) if x not in lmap]
        return sorted(set(bad))

    def save_cache(self) -> None:
        if not self.cache_path:
            return
        import json

        os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
        data = {rel: self.mapped(rel) for rel in self.items if self.is_racing(rel)}
        with open(self.cache_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        self._cache = data
