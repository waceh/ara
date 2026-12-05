from __future__ import annotations

import numpy as np

from ara.index import snapshot as snap
from ara.eval.locate import items_from_history
from ara.lexicon.lexicon import load_for_workspace
from ara.rank.train import QueryData, active_ranker, build_dataset, train_and_promote
from ara.rank.triage import triage
from ara.retrieve.search import SearchFilters, search
from ara.sync import sync
from ara.text.tokenize import Tokenizer
from tests.conftest import needs_grammars
from tests.integration.test_history_eval import CONTROLLER, SERVICE, _history_repo, _ws


@needs_grammars
def test_lexicon_expansion_reaches_english_only_code(ara_home, tmp_path):
    repo, tickets = _history_repo(tmp_path)
    ws = _ws(ara_home, repo, tickets)
    sync(ws, log=lambda m: None)
    conn = snap.open_readonly(ws.paths.current_index)
    tok = Tokenizer(["ko", "en"])
    f = SearchFilters(origins=["code"], kinds=["source"], include_tests=False)
    plain = search(conn, "컨트롤러", tokenizer=tok, filters=f)
    assert not plain                                    # no Korean in the controller, nothing to match
    lex = load_for_workspace(ws, tok)
    hits = search(conn, "컨트롤러", tokenizer=tok, filters=f, expansions=lex.expansions("컨트롤러"))
    assert hits and hits[0].path == CONTROLLER and hits[0].signals.get("lexicon") == 1
    conn.close()


@needs_grammars
def test_rules_triage_and_ranker_pipeline(ara_home, tmp_path):
    repo, tickets = _history_repo(tmp_path)
    ws = _ws(ara_home, repo, tickets)
    sync(ws, log=lambda m: None)
    conn = snap.open_readonly(ws.paths.current_index)

    r = triage(ws, conn, "주문 취소 서비스에서 부분 환불 cancelOrder")
    assert r.decision_method == "rules"
    assert r.status in {"READY", "AMBIGUOUS", "NEEDS_INFO"}
    assert r.lead_repos and r.ranked[0].path in {SERVICE, CONTROLLER}
    assert r.to_dict()["set_size"] == len(r.candidate_set)

    nothing = triage(ws, conn, "zzzz qqqq")
    assert nothing.status == "NEEDS_INFO" and "UNDERSPECIFIED" in nothing.reasons

    items = items_from_history(ws, conn)
    conn.close()
    data = build_dataset(ws, items, "hist", log=lambda m: None)
    assert data and all(isinstance(q, QueryData) for q in data)
    assert any(q.y.any() for q in data)
    assert data[0].X.shape[1] > 10

    res = train_and_promote(ws, data, "hist", force=True, log=lambda m: None)
    assert res["status"] in {"promoted", "rejected", "trained"}
    assert res["metrics"]["validation"].startswith("time-blocked")
    row = ws.state.execute("SELECT * FROM ranker_models WHERE ranker_id=?", (res["ranker_id"],)).fetchone()
    assert row is not None
    assert ws.state.execute("SELECT count(*) FROM calibrations WHERE ranker_id=?",
                            (res["ranker_id"],)).fetchone()[0] == 1
    if res["status"] == "promoted":
        model, cal, _ = active_ranker(ws)
        assert cal is not None
        conn = snap.open_readonly(ws.paths.current_index)
        r2 = triage(ws, conn, "주문 취소 서비스에서 부분 환불 cancelOrder")
        conn.close()
        assert r2.decision_method == "ltr_conformal" and r2.ranker_id == res["ranker_id"]
