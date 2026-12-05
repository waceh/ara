"""Jira / Confluence / git wiki connectors against a fake Atlassian server and a local wiki repo."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from ara.config.models import ConfluenceSource, EgressConfig, GitSource, GitWikiSource, JiraSource
from ara.connectors.base import ConnectorContext, TicketRecord
from ara.connectors.confluence import ConfluenceConnector
from ara.connectors.jira import JiraConnector
from ara.index import snapshot as snap
from ara.net.egress import EgressGuard
from ara.net.git import GuardedGit
from ara.retrieve.search import SearchFilters, search
from ara.sync import sync
from ara.text.tokenize import Tokenizer
from ara.workspace import Workspace
from tests.conftest import ORDER_API, make_repo, needs_grammars, write_and_commit


def _adf(text: str, code: str | None = None) -> dict:
    content = [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]
    if code:
        content.append({"type": "codeBlock", "attrs": {"language": "java"}, "content": [{"type": "text", "text": code}]})
    return {"type": "doc", "version": 1, "content": content}


def _issue(key: str, summary: str, description, status="완료", cat="done", updated="2026-11-02T10:00:00.000+0900"):
    return {"id": key.split("-")[1], "key": key, "fields": {
        "summary": summary, "description": description, "updated": updated,
        "status": {"name": status, "statusCategory": {"key": cat}}, "issuetype": {"name": "버그"},
        "resolutiondate": updated if cat == "done" else None, "labels": ["주문"],
        "components": [{"name": "order-api"}],
        "issuelinks": [{"type": {"name": "Blocks"}, "outwardIssue": {"key": "SHOP-99"}}],
        "customfield_10042": _adf("부분 취소 시 쿠폰 비례 복원")}}


V3 = [_issue("SHOP-15", "주문 취소 시 쿠폰 미복원", _adf("취소하면 쿠폰이 돌아오지 않음", "couponService.restore(order);")),
      _issue("SHOP-16", "취소 버튼 문구", _adf("문구 변경"), status="진행 중", cat="indeterminate",
             updated="2026-11-03T00:00:00.000Z")]
V2 = [_issue("OPS-1", "배포 체크리스트", "h2. 절차\n* {{deploy.sh}} 실행\n{code:bash}\n./deploy.sh prod\n{code}")]

PAGES = [
    {"id": "101", "title": "주문 취소 정책", "version": {"number": 3, "when": "2026-10-01T00:00:00.000Z"},
     "ancestors": [{"title": "주문 도메인"}], "metadata": {"labels": {"results": [{"name": "policy"}]}},
     "_links": {"webui": "/spaces/ORD/pages/101"},
     "body": {"storage": {"value": "<h2>쿠폰</h2><p>결제 완료 주문을 취소하면 사용한 <strong>쿠폰</strong>을 반드시 복원한다."
                                   " 담당 서비스: <code>OrderCancelService</code></p>"
                                   "<table><tr><th>상태</th><th>동작</th></tr><tr><td>PAID</td><td>환불</td></tr></table>"}}},
    {"id": "102", "title": "환불 규칙", "version": {"number": 1, "when": "2026-10-02T00:00:00.000Z"},
     "ancestors": [], "_links": {"webui": "/spaces/ORD/pages/102"},
     "body": {"storage": {"value": "<p>부분 환불은 PG 승인 후 처리. 비밀번호 password=hunter2secret 노출 금지</p>"}}},
]


class _FakeAtlassian(BaseHTTPRequestHandler):
    seen: list[str] = []

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        type(self).seen.append(self.headers.get("Authorization", ""))
        if u.path.endswith("/serverInfo"):
            return self._send({"deploymentType": "Cloud", "version": "1001.0.0"})
        if u.path == "/rest/api/3/search/jql":
            assert "project in (SHOP)" in q["jql"] and "ORDER BY updated ASC" in q["jql"]
            if q.get("nextPageToken") == "p2":
                return self._send({"issues": V3[1:], "isLast": True})
            return self._send({"issues": V3[:1], "nextPageToken": "p2"})
        if u.path == "/rest/api/2/search":
            start = int(q.get("startAt", 0))
            return self._send({"issues": V2[start:start + 1], "total": len(V2), "startAt": start})
        if u.path == "/wiki/rest/api/content":
            assert q.get("spaceKey") == "ORD"
            if q.get("start") == "1":
                return self._send({"results": PAGES[1:], "_links": {"base": self._base() + "/wiki"}})
            return self._send({"results": PAGES[:1], "_links": {
                "base": self._base() + "/wiki", "next": "/rest/api/content?spaceKey=ORD&type=page&start=1&limit=1"
                "&expand=body.storage,version,ancestors,metadata.labels"}})
        if u.path.startswith("/wiki/rest/api/space/"):
            return self._send({"key": u.path.rsplit("/", 1)[1]})
        self._send({"message": "not found"}, 404)

    def _base(self):
        return f"http://{self.headers['Host']}"


@pytest.fixture
def atlassian():
    server = HTTPServer(("127.0.0.1", 0), _FakeAtlassian)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _FakeAtlassian.seen = []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _ctx():
    guard = EgressGuard(EgressConfig(), {"127.0.0.1"}, None, None)
    return ConnectorContext(paths=None, guard=guard, git=GuardedGit(guard), log=lambda m: None)


def test_jira_cloud_v3(atlassian, monkeypatch):
    monkeypatch.setenv("JIRA_TOKEN", "tok123")
    cfg = JiraSource(id="jira", type="jira", url=atlassian, projects=["SHOP"], auth="env:JIRA_TOKEN",
                     auth_user="bot@example.com", acceptance_field="customfield_10042")
    conn = JiraConnector(cfg, _ctx())
    assert conn.check().ok
    batch = next(conn.fetch(conn.discover()[0], None))
    t = {r.key: r for r in batch.records if isinstance(r, TicketRecord)}
    assert set(t) == {"SHOP-15", "SHOP-16"}                                   # both pages
    s15 = t["SHOP-15"]
    assert s15.status_category == "done" and s15.type == "버그" and s15.components == ["order-api"]
    assert "```java\ncouponService.restore(order);\n```" in s15.description_markdown
    assert s15.acceptance_markdown == "부분 취소 시 쿠폰 비례 복원"
    assert s15.links[0].target == "SHOP-99" and s15.uri.endswith("/browse/SHOP-15")
    assert t["SHOP-16"].status_category == "in_progress"
    assert batch.next_cursor.value.startswith("2026-11-03T00:00:00")          # newest update, UTC
    assert all(h.startswith("Basic ") for h in _FakeAtlassian.seen)            # Cloud: e-mail + API token


def test_jira_server_v2_wiki_markup(atlassian, monkeypatch):
    monkeypatch.setenv("JIRA_PAT", "pat")
    cfg = JiraSource(id="jira", type="jira", url=atlassian, api_version="2", jql="project = OPS",
                     auth="env:JIRA_PAT")
    batch = next(JiraConnector(cfg, _ctx()).fetch(JiraConnector(cfg, _ctx()).discover()[0], None))
    (ops,) = batch.records
    assert ops.key == "OPS-1"
    assert "## 절차" in ops.description_markdown and "- `deploy.sh` 실행" in ops.description_markdown
    assert "```bash\n./deploy.sh prod\n```" in ops.description_markdown
    assert _FakeAtlassian.seen[-1] == "Bearer pat"                             # Server/DC: PAT


def test_confluence_pages_follow_next(atlassian):
    cfg = ConfluenceSource(id="wiki", type="confluence", url=atlassian + "/wiki", spaces=["ORD"])
    conn = ConfluenceConnector(cfg, _ctx())
    assert conn.check().ok
    batch = next(conn.fetch(conn.discover()[0], None))
    docs = {d.title: d for d in batch.records}
    assert set(docs) == {"주문 취소 정책", "환불 규칙"}
    p = docs["주문 취소 정책"]
    assert p.path == ["ORD", "주문 도메인"] and p.labels == ["policy"]
    assert "## 쿠폰" in p.body_markdown and "`OrderCancelService`" in p.body_markdown
    assert "| PAID | 환불 |" in p.body_markdown and p.uri.endswith("/wiki/spaces/ORD/pages/101")
    again = next(conn.fetch(conn.discover()[0], None))
    assert again.next_cursor.value == batch.next_cursor.value                 # same versions -> same digest


@needs_grammars
def test_sync_with_jira_confluence_and_git_wiki(ara_home, tmp_path, atlassian):
    repo = make_repo(tmp_path / "repos", "order-api", ORDER_API)
    svc = "src/main/java/com/acme/order/OrderCancelService.java"
    write_and_commit(repo, {svc: (repo / svc).read_text() + "// coupon\n"}, "SHOP-15 restore coupon on cancel")
    wiki = make_repo(tmp_path / "repos", "order-api.wiki", {"Home.md": "# 홈\n\n배포는 금요일 금지\n",
                                                             "img/logo.png": "x"})
    ws = Workspace.create("atl")
    ws.config.sources = [
        GitSource(id="api", type="git", url=str(repo)),
        JiraSource(id="jira", type="jira", url=atlassian, projects=["SHOP"]),        # no explicit key pattern
        ConfluenceSource(id="conf", type="confluence", url=atlassian + "/wiki", spaces=["ORD"]),
        GitWikiSource(id="gwiki", type="git_wiki", url=str(wiki)),
    ]
    ws.save()
    ws = Workspace.open("atl")
    res = sync(ws, log=lambda m: None)
    assert not res.errors, res.errors
    c = snap.open_readonly(ws.paths.current_index)
    links = {r["key"] for r in c.execute("SELECT t.key FROM ticket_commits JOIN tickets t USING(ticket_id)")}
    assert links == {"SHOP-15"}                                     # project key became a key pattern
    titles = {r["title"]: r["source_id"] for r in c.execute("SELECT title, source_id FROM documents")}
    assert titles == {"주문 취소 정책": "conf", "환불 규칙": "conf", "홈": "gwiki"}
    body = " ".join(r[0] for r in c.execute("SELECT body FROM chunks WHERE origin='document'"))
    assert "hunter2secret" not in body and "[REDACTED:secret]" in body          # scrubbed before indexing
    hits = search(c, "쿠폰 복원 정책", tokenizer=Tokenizer(list(ws.config.language_packs)), limit=5,
                  filters=SearchFilters(origins=["document"]))
    assert hits and hits[0].title == "주문 취소 정책"
    c.close()

    again = sync(ws, log=lambda m: None)
    assert again.unchanged                                          # same versions, same wiki head
