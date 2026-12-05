"""Learn Korean term -> code term candidates from (Korean requirement, files actually changed) pairs.

Document-frequency PMI over items: an item is one requirement (ticket or benchmark issue), its
Korean side is the set of Hangul morphemes of the text, its code side is the set of sub-tokens of
the changed files' paths and of the symbols defined in them.

    PMI(k, c) = log2( N * n(k, c) / (n(k) * n(c)) )

Candidates need n(k, c) >= min_cooccurrence and PMI >= min_pmi; at most max_candidates per Korean
term, ordered by n(k, c) * PMI. They are candidates only: query expansion uses approved rows unless
`lexicon.use_candidates` is on.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass

from ..text.tokenize import STOPWORDS, Tokenizer
from ..util import iso

_HANGUL = re.compile(r"^[가-힣]+$")
GENERIC_CODE = {"src", "lib", "main", "index", "test", "tests", "util", "utils", "internal", "pkg", "core",
                "app", "java", "com", "org", "go", "rs", "js", "ts", "php", "rb", "py", "c", "h", "cc", "cpp",
                "mod", "init", "get", "set", "new", "to", "is", "has"}


@dataclass
class PairItem:
    item_id: str
    korean: set[str]
    code: set[str]


@dataclass
class Candidate:
    term_ko: str
    term_code: str
    cooccurrence: int
    pmi: float
    evidence: list[str]


# Words of ticket templates and generic bug-report vocabulary: they co-occur with everything.
KO_GENERIC = {
    "문제", "현상", "재현", "기대", "결과", "실제", "환경", "버전", "아래", "다음", "경우", "사용", "발생", "확인",
    "정상", "동작", "기능", "추가", "수정", "요청", "오류", "에러", "버그", "코드", "예제", "방법", "부분", "관련",
    "이슈", "내용", "설명", "참고", "임시", "지원", "변경", "처리", "필요", "생각", "이상", "때문", "이후", "이전",
    "최신", "설정", "파일", "출력", "입력", "실행", "호출", "반환", "값", "테스트", "문서", "안내", "기본",
}


def korean_terms(tok: Tokenizer, text: str) -> set[str]:
    """Hangul nouns (NNG/NNP) of length >= 2, minus generic ticket vocabulary."""
    from ..text.tokenize import _kiwi

    out = set()
    for run in re.findall(r"[가-힣]+", text):
        for t in _kiwi().tokenize(run):
            if t.tag in ("NNG", "NNP") and len(t.form) >= 2 and t.form not in KO_GENERIC:
                out.add(t.form)
    return out


def code_terms(tok: Tokenizer, paths: list[str], symbol_names: list[str]) -> set[str]:
    out = set()
    for s in [*paths, *symbol_names]:
        for t in tok.tokens(s.replace("/", " ").replace(".", " ")):
            if len(t) >= 3 and t not in STOPWORDS and t not in GENERIC_CODE and not t.isdigit():
                out.add(t)
    return out


def learn(items: list[PairItem], *, min_cooccurrence: int = 3, min_pmi: float = 2.0,
          max_candidates: int = 5, max_code_df: float = 0.3) -> list[Candidate]:
    n = len(items)
    if n == 0:
        return []
    nk, nc = Counter(), Counter()
    joint: dict[tuple[str, str], list[str]] = defaultdict(list)
    for it in items:
        nk.update(it.korean)
        nc.update(it.code)
        for k in it.korean:
            for c in it.code:
                joint[(k, c)].append(it.item_id)
    by_ko: dict[str, list[Candidate]] = defaultdict(list)
    for (k, c), ev in joint.items():
        j = len(ev)
        if j < min_cooccurrence or nc[c] > max_code_df * n:
            continue
        pmi = math.log2(n * j / (nk[k] * nc[c]))
        if pmi >= min_pmi:
            by_ko[k].append(Candidate(k, c, j, round(pmi, 3), sorted(ev)))
    out: list[Candidate] = []
    for k, cs in by_ko.items():
        cs.sort(key=lambda x: (-x.cooccurrence * x.pmi, x.term_code))
        out.extend(cs[:max_candidates])
    return out


def save(state: sqlite3.Connection, cands: list[Candidate], origin: str) -> int:
    """Upsert candidates; never touches approved/rejected decisions."""
    now = iso()
    n = 0
    for c in cands:
        cur = state.execute("SELECT status FROM lexicon_candidates WHERE term_ko=? AND term_code=?",
                            (c.term_ko, c.term_code)).fetchone()
        if cur and cur["status"] != "candidate":
            state.execute("UPDATE lexicon_candidates SET cooccurrence=?, pmi=?, evidence=?, updated_at=? "
                          "WHERE term_ko=? AND term_code=?",
                          (c.cooccurrence, c.pmi, json.dumps(c.evidence[:20]), now, c.term_ko, c.term_code))
            continue
        state.execute("INSERT OR REPLACE INTO lexicon_candidates(term_ko, term_code, cooccurrence, pmi, evidence,"
                      " origin, status, updated_at) VALUES (?,?,?,?,?,?,'candidate',?)",
                      (c.term_ko, c.term_code, c.cooccurrence, c.pmi, json.dumps(c.evidence[:20]), origin, now))
        n += 1
    return n
