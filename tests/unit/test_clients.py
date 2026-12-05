import json
import stat

from ara.clients.setup import setup
from ara.serve.app import inject, load_token, retrieval_query
from ara.workspace import Workspace


def test_client_profiles_never_contain_the_token(ara_home):
    ws = Workspace.create("cli")
    token = load_token(ws)
    assert stat.S_IMODE((ws.paths.root / "serve.token").stat().st_mode) == 0o600
    for tool in ("aider", "opencode", "mcp-json"):
        out = setup(ws, tool)
        for f in out["files"]:
            assert token not in open(f).read()
    conf = (ws.paths.root / "clients/aider/aider.conf.yml").read_text()
    assert "analytics-disable: true" in conf and "check-update: false" in conf
    oc = json.loads((ws.paths.root / "clients/opencode/opencode.json").read_text())
    assert oc["autoupdate"] is False and oc["mcp"]["ara"]["command"][-1] == "mcp"
    assert oc["provider"]["ara"]["options"]["baseURL"] == "http://127.0.0.1:8740/v1"
    assert ws.state.execute("SELECT count(*) FROM client_profiles").fetchone()[0] == 3


def test_inject_keeps_user_text_and_query_uses_followups():
    msgs = [{"role": "user", "content": "주문 취소 시 쿠폰 복원은 어디서 하나요?"},
            {"role": "assistant", "content": "…"}, {"role": "user", "content": "테스트는?"}]
    assert retrieval_query(msgs).startswith("주문 취소") and retrieval_query(msgs).endswith("테스트는?")
    out = inject(msgs, "\n<ara_context>x</ara_context>")
    assert out[0]["role"] == "system" and out[1:] == msgs
    out = inject([{"role": "system", "content": "S"}, *msgs], "+A")
    assert out[0]["content"] == "S+A"
