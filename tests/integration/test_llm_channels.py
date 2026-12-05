"""P5: LLM client guard, `ask` agent loop + citation checks, triage language layer, gateway context
injection, MCP tools — against a scripted fake OpenAI-compatible server (no real model needed)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ara.agent.ask import ask
from ara.agent.citations import cited_ids, strip_invalid
from ara.agent.triage_lang import explain
from ara.config.models import EgressConfig, GitSource, LLMConfig
from ara.core.tools import Core
from ara.llm.client import LLMClient, LLMError, extract_json, strip_thinking
from ara.net.egress import EgressGuard
from ara.rank.triage import triage
from ara.sync import sync
from ara.workspace import Workspace
from tests.conftest import ORDER_API, make_repo, needs_grammars

POLICY = """---
status: approved
version: 3
---
# 주문 취소 정책

결제 완료 주문을 취소하면 사용한 쿠폰을 반드시 복원한다. 배송 시작 후에는 취소할 수 없다.
"""


def _ids(text: str) -> list[str]:
    return re.findall(r"\[(e\d+)\]", text)


class _FakeLLM(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._json({"object": "list", "data": [{"id": "fake"}]})

    def _reply(self, body: dict) -> dict:
        msgs = body["messages"]
        system = next((m["content"] for m in msgs if m["role"] == "system"), "")
        last = msgs[-1]
        everything = "\n".join(m.get("content") or "" for m in msgs)
        if "시니어 엔지니어" in system:                                         # triage language layer
            ids = _ids(msgs[-1]["content"])
            return {"content": "<think>생각</think>```json\n" + json.dumps({
                "items": ["주문 취소 시 쿠폰 복원", "관리자 화면에 복원 이력 표시", "주문서 안내 문구 수정"],
                "too_broad": True,
                "split_proposal": [{"title": "쿠폰 복원", "expected_repos": ["local/order-api"]},
                                   {"title": "관리자 화면", "expected_repos": ["nope/admin-web"]}],
                "missing_slots": ["screen"], "questions": [{"slot": "screen", "question": "어느 화면인가요?"}],
                "options": [{"evidence_id": ids[0], "approach": "서비스에서 복원", "pros": ["a"], "cons": ["b"]},
                            {"evidence_id": "e77", "approach": "엉뚱한 후보"}],
                "recommendation": ids[0], "decision_hint": None,
                "summary_markdown": f"취소 서비스가 후보다 [{ids[0]}]. 근거 없음 [e99]."}, ensure_ascii=False)
                + "\n```"}
        if last["role"] == "user" and "존재하지 않습니다" in last["content"]:       # citation fix round
            first = _ids(everything)[0]
            return {"content": f"취소는 `OrderCancelService.cancelOrder`가 처리한다 [{first}]."}
        if body.get("tools") and not any(m["role"] == "tool" for m in msgs):     # first turn: call tools
            return {"content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "search", "arguments": '{"query": "쿠폰 복원"}'}},
                {"id": "c2", "type": "function", "function": {"name": "read_code", "arguments": "{broken"}}]}
        tool_ids = [i for m in msgs if m["role"] == "tool" for i in re.findall(r'"id": "(e\d+)"', m["content"])]
        ctx_ids = _ids(everything)
        cite = (tool_ids or ctx_ids)[0]
        return {"content": f"취소 시 쿠폰을 복원한다 [{cite}]. 배송 후엔 불가 [{ctx_ids[-1]}]. 추가 [e99]."}

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(body)
        msg = {"role": "assistant", **self._reply(body)}
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("안녕", "하세요"):
                ev = {"choices": [{"index": 0, "delta": {"content": piece}}], "model": body["model"]}
                self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json({"choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "model": body["model"]})


@pytest.fixture
def fake_llm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLLM)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _FakeLLM.requests = []
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


@pytest.fixture
def ws(ara_home, tmp_path, fake_llm):
    repo = make_repo(tmp_path / "repos", "order-api", ORDER_API)
    w = Workspace.create("p5")
    w.config.sources = [GitSource(id="api", type="git", url=str(repo))]
    w.save()
    w = Workspace.open("p5")
    (w.paths.vault / "decisions" / "cancel-policy.md").write_text(POLICY, encoding="utf-8")
    sync(w, log=lambda m: None)
    w.global_config.llm = LLMConfig(endpoint=fake_llm, model="fake", autostart=False)
    return w


def _llm(w):
    return LLMClient(w.global_config.llm, w.guard, w.state)


# ------------------------------------------------------------------------------- unit-ish

def test_llm_endpoint_must_be_local():
    guard = EgressGuard(EgressConfig(), set(), None, None)
    with pytest.raises(LLMError, match="llm_hosts"):
        LLMClient(LLMConfig(endpoint="https://api.openai.com/v1"), guard)


def test_json_and_citation_helpers():
    assert extract_json('<think>x</think>설명\n```json\n{"a": [1]}\n```') == {"a": [1]}
    assert strip_thinking("<think>a</think>  답") == "답"
    assert cited_ids("가 [e1]. 나 [e2, e1].") == ["e1", "e2"]
    assert strip_invalid("가 [e1, e9]. 나 [e9].", {"e1"}) == "가 [e1]. 나 ."


# ------------------------------------------------------------------------------- ask

@needs_grammars
def test_ask_tools_and_citation_validation(ws):
    out = ask(ws, _llm(ws), "주문 취소하면 쿠폰은 어떻게 돼?")
    s = out["stats"]
    assert s["tool_calls"] == 2 and s["invalid_tool_calls"] == 1          # broken JSON args counted
    assert s["llm_calls"] == 3                                             # tools → answer → citation fix
    known = {e["evidence_id"] for e in out["evidence"]}
    assert cited_ids(out["answer_markdown"]) and set(cited_ids(out["answer_markdown"])) <= known
    assert "e99" not in out["answer_markdown"]
    first = _FakeLLM.requests[0]["messages"][1]["content"]
    assert "<ara_context>" in first and "vault:decisions/cancel-policy.md" in first   # policy prefetched
    row = ws.state.execute("SELECT count(*) FROM messages m JOIN sessions s USING(session_id) "
                           "WHERE s.channel='cli'").fetchone()[0]
    assert row == 2
    calls = ws.state.execute("SELECT sum(tool_calls), sum(invalid_tool_calls) FROM llm_calls").fetchone()
    assert tuple(calls) == (2, 1)


@needs_grammars
def test_ask_without_llm_returns_evidence(ws):
    out = ask(ws, None, "주문 취소 쿠폰")
    assert out["confidence"] == "low" and out["evidence"] and out["warnings"][0].startswith("LLM_UNAVAILABLE")


# ------------------------------------------------------------------------------- triage language layer

@needs_grammars
def test_triage_language_layer_guard_rails(ws):
    core = Core(ws)
    try:
        req = "주문 취소 시 쿠폰 복원, 관리자 화면에 이력 표시, 주문서 안내 문구 수정"
        r = triage(ws, core.conn, req)
        lang = explain(ws, _llm(ws), core, req, r)
        rules = explain(ws, None, core, req, r)
    finally:
        core.close()
    assert lang["language"]["method"] == "llm" and len(lang["items"]) == 3
    if r.status != "READY":                                            # READY needs >= 2 known repos
        assert lang["status"] == "NEEDS_INFO" and lang["needs_info"]["reason_code"] == "TOO_BROAD"
        sp = lang["needs_info"]["split_proposal"]
        assert sp[1]["expected_repos"] == []                           # unknown repo removed
    assert "e99" not in lang["summary_markdown"] and "INVALID_CITATIONS_REMOVED" in lang["language"]["warnings"]
    assert rules["language"]["method"] == "rules" and rules["status"] == r.status


# ------------------------------------------------------------------------------- gateway + MCP

@needs_grammars
def test_gateway_injects_context_and_requires_token(ws):
    from fastapi.testclient import TestClient

    from ara.serve.app import create_app

    app = create_app(ws, _llm(ws), "tok", with_mcp=False)
    with TestClient(app) as c:
        assert c.get("/v1/models").status_code == 401
        h = {"Authorization": "Bearer tok", "User-Agent": "aider/0.90"}
        assert [m["id"] for m in c.get("/v1/models", headers=h).json()["data"]] == ["ara-chat", "ara-coder"]
        r = c.post("/v1/chat/completions", headers=h, json={"model": "ara-chat", "messages": [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "주문 취소 쿠폰 복원 정책 알려줘"}]})
        assert r.status_code == 200 and r.headers["X-ARA-Context"] == "injected"
        assert r.json()["model"] == "ara-chat"
        sent = _FakeLLM.requests[-1]
        assert sent["model"] == "fake"
        assert sent["messages"][0]["content"].startswith("You are helpful.") and "<ara_context>" in sent["messages"][0]["content"]
        assert sent["messages"][1]["content"] == "주문 취소 쿠폰 복원 정책 알려줘"      # user text untouched
        r = c.post("/v1/chat/completions", headers=h, json={"model": "ara-chat", "stream": True,
                                                            "messages": [{"role": "user", "content": "쿠폰 복원"}]})
        assert "안녕" in r.text and r.text.strip().endswith("[DONE]")
        assert c.post("/v1/chat/completions", headers=h, json={"model": "gpt-4", "messages": []}).status_code == 404
    n = ws.state.execute("SELECT count(*) FROM sessions WHERE channel='api'").fetchone()[0]
    ctx = ws.state.execute("SELECT context_ids FROM messages WHERE role='assistant' ORDER BY message_id LIMIT 1"
                           ).fetchone()[0]
    assert n == 2 and json.loads(ctx)


@needs_grammars
def test_mcp_tools_in_process(ws):
    from mcp import Client

    from ara.mcp_server.server import build_server

    srv = build_server(ws, lambda: None)

    async def go():
        async with Client(srv) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            res = await c.call_tool("search", {"query": "쿠폰 복원", "limit": 3})
            pol = await c.call_tool("get_policy", {"query": "취소 정책"})
            loc = await c.call_tool("locate", {"requirement": "주문 취소 시 쿠폰 복원"})
            return names, res.content[0].text, pol.content[0].text, loc.content[0].text

    names, res, pol, loc = asyncio.run(go())
    assert {"search", "read_code", "get_policy", "locate", "triage", "ask", "lexicon_lookup"} <= names
    assert json.loads(res)[0]["source"].startswith(("local/order-api:", "vault:"))
    assert json.loads(pol)[0]["status"] == "approved"
    assert json.loads(loc)["files"][0]["file"].endswith("OrderCancelService.java")


@needs_grammars
def test_no_outbound_connections(ws, monkeypatch):
    """Every P5 path (ask with tools, triage explanation, gateway, MCP) connects only to loopback."""
    import socket

    from fastapi.testclient import TestClient
    from mcp import Client

    from ara.mcp_server.server import build_server
    from ara.serve.app import create_app

    seen: list = []
    real = socket.socket.connect

    def guarded(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        seen.append(host)
        if isinstance(addr, tuple) and host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"outbound connection to {addr}")
        return real(self, addr)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    llm = _llm(ws)
    ask(ws, llm, "주문 취소 쿠폰")
    core = Core(ws)
    explain(ws, llm, core, "주문 취소 쿠폰 복원", triage(ws, core.conn, "주문 취소 쿠폰 복원"))
    core.close()
    with TestClient(create_app(ws, llm, "t", with_mcp=False)) as c:
        c.post("/v1/chat/completions", headers={"Authorization": "Bearer t"},
               json={"model": "ara-chat", "messages": [{"role": "user", "content": "쿠폰"}]})

    async def go():
        async with Client(build_server(ws, lambda: llm)) as c:
            await c.call_tool("ask", {"question": "쿠폰 복원"})
    asyncio.run(go())
    assert seen and set(seen) <= {"127.0.0.1"}
