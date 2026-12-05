"""Query expansion from Korean terms to code vocabulary.

Sources, in order of trust:
1. built-in packs shipped with ARA (`data/<pack>.tsv`, general developer vocabulary)
2. vault `glossary.md` (organisation terms approved by people)
3. learned PMI candidates (`state.lexicon_candidates`): only `approved` rows, or all rows when
   `lexicon.use_candidates` is on (evaluation / personal mode)

Korean keys are tokenized with the same Kiwi tokenizer as queries, so "직렬화" in the glossary and
"직렬화가" in a ticket meet on the same morphemes. Multi-morpheme keys must appear contiguously.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from importlib import resources
from pathlib import Path

from ..text.tokenize import Tokenizer

_HANGUL = re.compile(r"[가-힣]")
_GLOSSARY_LINE = re.compile(r"^\s*(?:[-*]\s*)?([^|:=→]+?)\s*(?:[:=]|→|\|)\s*([^|]+?)\s*\|?\s*$")


def _split_terms(text: str) -> list[str]:
    return [t.strip().lower() for t in re.split(r"[,/]", text) if t.strip()]


class Lexicon:
    def __init__(self, tokenizer: Tokenizer, max_expansions: int = 3):
        self.tok = tokenizer
        self.max_expansions = max_expansions
        # key = tuple of Korean morphemes -> ordered code terms
        self.entries: dict[tuple[str, ...], list[str]] = defaultdict(list)
        self.sources: dict[str, int] = defaultdict(int)

    # ------------------------------------------------------------------ loading
    def add(self, korean: str, code_terms: list[str], source: str) -> None:
        key = tuple(self.tok.tokens(korean))
        if not key or not _HANGUL.search(korean):
            return
        out = self.entries[key]
        for raw in code_terms:
            for t in self.tok.tokens(raw):           # same normalisation as the index
                if t not in out and not _HANGUL.search(t):
                    out.append(t)
        self.sources[source] += 1

    def load_pack(self, name: str) -> None:
        text = resources.files("ara.lexicon.data").joinpath(f"{name}.tsv").read_text(encoding="utf-8")
        for line in text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            ko, _, en = line.partition("\t")
            self.add(ko, _split_terms(en), f"pack:{name}")

    def load_glossary(self, path: Path) -> None:
        """`- 한글: term, term` lines or `| 한글 | term, term |` table rows."""
        if not path.exists():
            return
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#") or set(line.strip()) <= set("|-: "):
                continue
            m = _GLOSSARY_LINE.match(line.strip().strip("|"))
            if m and _HANGUL.search(m.group(1)):
                self.add(m.group(1), _split_terms(m.group(2)), "vault")

    def load_learned(self, state: sqlite3.Connection, include_candidates: bool = False) -> None:
        statuses = ("approved", "candidate") if include_candidates else ("approved",)
        q = ",".join("?" * len(statuses))
        for ko, code in state.execute(
                f"SELECT term_ko, term_code FROM lexicon_candidates WHERE status IN ({q}) "
                f"ORDER BY term_ko, pmi DESC", statuses):
            self.add(ko, [code], "learned")

    def add_pairs(self, pairs: list[tuple[str, str]], source: str = "learned") -> None:
        for ko, code in pairs:
            self.add(ko, [code], source)

    # ------------------------------------------------------------------ use
    def expansions(self, query: str) -> dict[str, list[str]]:
        """Map query terms (as produced by Tokenizer.query_terms) to code-vocabulary alternatives."""
        tokens = self.tok.tokens(query)
        out: dict[str, list[str]] = {}
        if not self.entries:
            return out
        max_len = max(len(k) for k in self.entries)
        for i in range(len(tokens)):
            for n in range(min(max_len, len(tokens) - i), 0, -1):
                key = tuple(tokens[i:i + n])
                terms = self.entries.get(key)
                if not terms:
                    continue
                for t in key:  # attach to every morpheme of the phrase
                    cur = out.setdefault(t, [])
                    for e in terms[:self.max_expansions]:
                        if e not in cur and e != t:
                            cur.append(e)
                break
        return {k: v for k, v in out.items() if v}

    def __len__(self) -> int:
        return len(self.entries)


def load_for_workspace(ws, tokenizer: Tokenizer | None = None, *, include_candidates: bool | None = None,
                       packs: list[str] | None = None) -> Lexicon:
    cfg = ws.config.lexicon
    tok = tokenizer or Tokenizer(list(ws.config.language_packs))
    lex = Lexicon(tok, cfg.max_expansions_per_term)
    for p in (cfg.builtin_packs if packs is None else packs):
        lex.load_pack(p)
    lex.load_glossary(ws.paths.vault / "glossary.md")
    lex.load_learned(ws.state, cfg.use_candidates if include_candidates is None else include_candidates)
    return lex
