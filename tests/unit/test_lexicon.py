from __future__ import annotations

from ara.lexicon import pmi
from ara.lexicon.lexicon import Lexicon
from ara.text.tokenize import Tokenizer

TOK = Tokenizer(["ko", "en"])


def test_builtin_pack_matches_inflected_korean():
    lex = Lexicon(TOK, max_expansions=3)
    lex.load_pack("ko-dev")
    exp = lex.expansions("응답 헤더를 직렬화하면 타임아웃이 난다")
    flat = {t for v in exp.values() for t in v}
    assert {"header", "timeout"} <= flat
    assert "serialize" in flat or "serializer" in flat
    # English words are never expanded
    assert all(not k.isascii() for k in exp)


def test_glossary_lines_and_tables(tmp_path):
    g = tmp_path / "glossary.md"
    g.write_text("# 용어집\n\n- 쿠폰복원: restoreCoupon, couponService\n\n| 한국어 | 코드 |\n|---|---|\n"
                 "| 정산 | settlement |\n", encoding="utf-8")
    lex = Lexicon(TOK)
    lex.load_glossary(g)
    assert "restorecoupon" in {t for v in lex.expansions("쿠폰복원이 안 된다").values() for t in v}
    assert "settlement" in {t for v in lex.expansions("정산 금액 오류").values() for t in v}


def test_pmi_learns_specific_pairs_and_ignores_generic_words():
    items = []
    for i in range(4):
        items.append(pmi.PairItem(f"T-{i}", pmi.korean_terms(TOK, "정산 금액 문제 발생"),
                                  {"settlement", "amount", f"noise{i}"}))
    for i in range(4, 9):
        items.append(pmi.PairItem(f"T-{i}", pmi.korean_terms(TOK, f"배송 상태 문제 {i}"),
                                  {"delivery", "status"}))
    for i in range(9, 24):  # unrelated tickets keep the document frequency of code terms realistic
        items.append(pmi.PairItem(f"T-{i}", pmi.korean_terms(TOK, "회원 가입 문제"), {f"member{i}", "signup"}))
    cands = pmi.learn(items, min_cooccurrence=3, min_pmi=1.0)
    pairs = {(c.term_ko, c.term_code) for c in cands}
    assert ("정산", "settlement") in pairs
    assert ("배송", "delivery") in pairs
    assert not any(k == "문제" for k, _ in pairs)          # generic ticket word
    assert not any(c.startswith("noise") for _, c in pairs)  # below min co-occurrence


def test_code_terms_drop_generic_path_parts():
    terms = pmi.code_terms(TOK, ["src/main/java/com/acme/SettlementService.java"], ["calculateFee"])
    assert {"settlement", "calculate", "fee"} <= terms
    assert not {"src", "main", "java", "com"} & terms
