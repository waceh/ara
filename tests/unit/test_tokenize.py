from ara.text.tokenize import Tokenizer, fts_match_expr, split_identifier


def test_split_identifier():
    assert split_identifier("cancelOrderClaim") == ["cancel", "order", "claim"]
    assert split_identifier("HTTPServerError") == ["http", "server", "error"]
    assert split_identifier("get_user_id") == ["get", "user", "id"]


def test_tokens_include_full_identifier_and_parts():
    toks = Tokenizer(["en"]).tokens("OrderCancelService.cancelOrder")
    assert "ordercancelservice" in toks and "cancel" in toks and "cancelorder" in toks


def test_korean_morphemes():
    toks = Tokenizer(["ko", "en"]).tokens("주문을 취소하면 환불이 처리됩니다")
    assert {"주문", "취소", "환불", "처리"} <= set(toks)
    assert "을" not in toks


def test_plural_folding():
    assert "refund" in Tokenizer(["en"]).tokens("refunds")
    assert "policy" in Tokenizer(["en"]).tokens("policies")


def test_fts_expr_quotes():
    assert fts_match_expr(['a"b', "c"]) == '"a""b" OR "c"'
    assert fts_match_expr([]) is None
