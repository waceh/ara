"""Tokenizer shared by indexing and querying (P0 §6.1).

Text is pre-tokenized in Python and stored space-separated in FTS5 (unicode61 then only splits on
spaces), so index-time and query-time tokenization are guaranteed to be identical.

- ASCII identifiers: full lower-cased identifier + CamelCase/snake_case/digit sub-tokens
  (cancelOrderClaim -> cancelorderclaim cancel order claim)
- Hangul runs (language pack 'ko'): Kiwi morphological analysis, content morphemes only
"""

from __future__ import annotations

import re
from functools import lru_cache

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[가-힣ㄱ-ㆎ]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_HANGUL_RE = re.compile(r"[가-힣]")

# Kiwi tags kept: nouns, verb/adjective stems, roots, foreign words, numbers
_KO_TAGS = {"NNG", "NNP", "NNB", "NR", "VV", "VA", "XR", "SL", "SN", "SH"}

STOPWORDS = {
    "the", "a", "an", "of", "to", "in", "and", "or", "is", "are", "be", "for", "on", "with",
    "this", "that", "it", "as", "at", "by", "from", "if", "else", "return", "new", "null",
    "true", "false", "none", "self", "var", "let", "const", "def", "fun", "func", "public",
    "private", "protected", "static", "final", "void", "class", "import", "package", "int",
    "string", "long", "boolean",
}


def split_identifier(word: str) -> list[str]:
    parts: list[str] = []
    for piece in word.split("_"):
        if piece:
            parts.extend(_CAMEL_RE.findall(piece))
    return [p.lower() for p in parts if p]


@lru_cache(maxsize=1)
def _kiwi():
    from kiwipiepy import Kiwi

    return Kiwi()


@lru_cache(maxsize=65536)
def _korean(run: str) -> tuple[str, ...]:
    out = []
    for tok in _kiwi().tokenize(run):
        if tok.tag in _KO_TAGS and len(tok.form) >= 1:
            out.append(tok.form.lower())
    return tuple(out)


def _plural_stems(word: str, subs: list[str]) -> list[str]:
    """Very light English plural folding: refunds -> refund, policies -> policy."""
    out = []
    for w in {word, *subs}:
        if len(w) > 4 and w.endswith("ies"):
            out.append(w[:-3] + "y")
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            out.append(w[:-1])
    return out


class Tokenizer:
    def __init__(self, language_packs: list[str] | None = None, keep_stopwords: bool = False):
        self.korean = "ko" in (language_packs or ["ko", "en"])
        self.keep_stopwords = keep_stopwords

    def tokens(self, text: str) -> list[str]:
        out: list[str] = []
        for m in _WORD_RE.finditer(text):
            word = m.group(0)
            if _HANGUL_RE.match(word):
                if self.korean:
                    out.extend(_korean(word))
                else:
                    out.append(word)
                continue
            if word[0].isdigit():
                if len(word) <= 6:
                    out.append(word)
                continue
            low = word.lower()
            subs = split_identifier(word)
            if low not in STOPWORDS or self.keep_stopwords:
                out.append(low)
            if len(subs) > 1:
                out.extend(s for s in subs if s not in STOPWORDS and len(s) > 1)
            out.extend(_plural_stems(low, subs))
        return out

    def text(self, text: str) -> str:
        return " ".join(self.tokens(text))

    def query_terms(self, text: str) -> list[str]:
        seen, out = set(), []
        for t in self.tokens(text):
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out


def fts_match_expr(terms: list[str]) -> str | None:
    """Build an FTS5 MATCH expression: OR of quoted terms (quotes escaped)."""
    quoted = ['"' + t.replace('"', '""') + '"' for t in terms if t]
    return " OR ".join(quoted) if quoted else None
