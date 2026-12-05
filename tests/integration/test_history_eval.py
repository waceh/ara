from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ara.bench.swe import gold_from_patch, import_dataset, load_items
from ara.config.models import EgressConfig, GitHubIssuesSource, GitSource, TicketFileSource
from ara.connectors.base import ConnectorContext, LinkRecord, TicketRecord
from ara.connectors.github_issues import GitHubIssuesConnector
from ara.eval.locate import AsOfIndexCache, evaluate, items_from_history, score
from ara.index import snapshot as snap
from ara.net.egress import EgressGuard
from ara.net.git import GuardedGit
from ara.sync import sync
from ara.workspace import Workspace
from tests.conftest import ORDER_API, git, make_repo, needs_grammars, write_and_commit

SERVICE = "src/main/java/com/acme/order/OrderCancelService.java"
CONTROLLER = "src/main/java/com/acme/order/OrderCancelController.java"
DTO = "src/main/java/com/acme/order/OrderDto.java"


def _history_repo(tmp_path):
    repo = make_repo(tmp_path / "repos", "order-api",
                     {**ORDER_API, "CODEOWNERS": "/src/main/java/ @order-team\n*.yml @platform\n"})
    git(repo, "checkout", "-q", "-b", "feature/SHOP-12-partial-refund")
    svc = (repo / SERVICE).read_text()
    write_and_commit(repo, {
        SERVICE: svc.replace("    private CancelResult validateAndFinish",
                             "    // 부분 환불\n    public void refundPartially(long orderId) { refundClient.partial(orderId); }\n\n"
                             "    private CancelResult validateAndFinish"),
        CONTROLLER: (repo / CONTROLLER).read_text().replace("return service.cancelOrder(orderId);",
                                                            "return service.cancelOrder(orderId); // v2"),
    }, "partial refund")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "feature/SHOP-12-partial-refund", "-m",
        "Merge branch 'feature/SHOP-12-partial-refund'")
    write_and_commit(repo, {SERVICE: (repo / SERVICE).read_text() + "// coupon\n",
                            DTO: (repo / DTO).read_text() + "// coupon\n"}, "Restore coupon on cancel (#7)")
    write_and_commit(repo, {SERVICE: (repo / SERVICE).read_text() + "// tweak\n",
                            CONTROLLER: (repo / CONTROLLER).read_text() + "// tweak\n"}, "SHOP-15 tweak cancel flow")
    tickets = tmp_path / "tickets.jsonl"
    tickets.write_text("\n".join(json.dumps(t, ensure_ascii=False) for t in [
        {"key": "SHOP-12", "summary": "주문 취소 시 부분 환불", "description": "취소 서비스에서 부분 환불을 지원한다",
         "status": "Done", "resolved_at": "2026-11-01T00:00:00Z"},
        {"key": "SHOP-15", "summary": "cancel flow tweak", "description": "cancel order service tweak",
         "status": "Closed"},
        {"key": "SHOP-99", "summary": "unrelated", "description": "no commits"},
    ]) + "\n", encoding="utf-8")
    return repo, tickets


def _ws(ara_home, repo, tickets) -> Workspace:
    ws = Workspace.create("hist")
    ws.config.sources = [GitSource(id="api", type="git", url=str(repo)),
                         TicketFileSource(id="jira", type="ticketfile", path=str(tickets))]
    ws.config.linking.ticket_key_patterns = [r"SHOP-\d+"]
    ws.save()
    return Workspace.open("hist")


@needs_grammars
def test_history_signals_and_ticket_links(ara_home, tmp_path):
    repo, tickets = _history_repo(tmp_path)
    ws = _ws(ara_home, repo, tickets)
    res = sync(ws, log=lambda m: None)
    assert res.stats["commits"] == 4 and res.stats["tickets"] == 3
    c = snap.open_readonly(ws.paths.current_index)

    merge = c.execute("SELECT sha, merge_parent_sha, n_files FROM commits WHERE message LIKE 'Merge branch%'").fetchone()
    assert merge["merge_parent_sha"] and merge["n_files"] == 2         # first-parent diff of the merge

    refs = {(r["ref_key"], r["evidence"]) for r in c.execute("SELECT ref_key, evidence FROM commit_refs")}
    assert ("SHOP-12", "branch_name") in refs and ("SHOP-15", "commit_message") in refs
    assert ("order-api#7", "pr_merge") in refs

    links = {r["key"]: r["confidence"] for r in c.execute(
        "SELECT t.key, tc.confidence FROM ticket_commits tc JOIN tickets t USING(ticket_id)")}
    assert links == {"SHOP-12": 0.8, "SHOP-15": 0.9}

    pair = c.execute("SELECT support FROM cochange WHERE path_a=? AND path_b=?", (CONTROLLER, SERVICE)).fetchone()
    assert pair and pair["support"] == 2

    owners = {(r["owner"], r["source"]) for r in c.execute("SELECT owner, source FROM file_owners WHERE path=?",
                                                           (SERVICE,))}
    assert ("@order-team", "codeowners") in owners and ("t", "commits") in owners
    yml_owner = c.execute("SELECT owner FROM file_owners WHERE path LIKE '%application.yml' AND source='codeowners'"
                          ).fetchone()
    assert yml_owner["owner"] == "@platform"
    c.close()


@needs_grammars
def test_eval_as_of_has_no_leakage(ara_home, tmp_path):
    repo, tickets = _history_repo(tmp_path)
    ws = _ws(ara_home, repo, tickets)
    sync(ws, log=lambda m: None)
    c = snap.open_readonly(ws.paths.current_index)
    items = items_from_history(ws, c)
    c.close()
    by_id = {it.item_id: it for it in items}
    assert set(by_id) == {"SHOP-12", "SHOP-15"}
    assert set(by_id["SHOP-12"].gold_files) == {SERVICE, CONTROLLER}

    # the as-of tree must not contain the change itself
    asof = snap.open_readonly(AsOfIndexCache(ws, log=lambda m: None).get(
        by_id["SHOP-12"].repo_key, by_id["SHOP-12"].mirror_path, by_id["SHOP-12"].commit))
    assert asof.execute("SELECT count(*) FROM symbols WHERE name='refundPartially'").fetchone()[0] == 0
    asof.close()
    current = snap.open_readonly(ws.paths.current_index)
    assert current.execute("SELECT count(*) FROM symbols WHERE name='refundPartially'").fetchone()[0] == 1
    current.close()

    summary, results = evaluate(ws, items, mode="as-of", log=lambda m: None)
    assert summary["n"] == 2 and summary["errors"] == 0
    assert summary["hit@10"] == 1.0


def test_metrics():
    m, first = score(["a", "b", "c"], {"b", "z"})
    assert first == 2 and m["hit@1"] == 0 and m["hit@5"] == 1 and m["recall@5"] == 0.5 and m["mrr"] == 0.5


@needs_grammars
def test_bench_import_and_run(ara_home, tmp_path):
    repo = make_repo(tmp_path / "repos", "order-api", ORDER_API)
    base = git(repo, "rev-parse", "HEAD").strip()
    patch = (f"diff --git a/{SERVICE} b/{SERVICE}\n--- a/{SERVICE}\n+++ b/{SERVICE}\n@@ -1 +1 @@\n-x\n+y\n"
             "diff --git a/src/New.java b/src/New.java\nnew file mode 100644\n--- /dev/null\n+++ b/src/New.java\n")
    assert gold_from_patch(patch) == [SERVICE]
    data = tmp_path / "bench.jsonl"
    data.write_text(json.dumps({"instance_id": "acme__order-1", "repo": "acme/order-api", "repo_url": str(repo),
                                "base_commit": base, "patch": patch,
                                "problem_statement": "Cancelling a shipped order should not refund; "
                                                     "cancelOrder throws CancelNotAllowedException"}) + "\n")
    ws = Workspace.create("bench")
    res = import_dataset(ws, [data], "mini")
    assert res["imported"] == 1
    items, skipped = load_items(ws, "mini", log=lambda m: None)
    assert not skipped and items[0].gold_files == [SERVICE]
    summary, _ = evaluate(ws, items, log=lambda m: None)
    assert summary["hit@5"] == 1.0


class _FakeGitHub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        port = self.server.server_address[1]
        if self.path.startswith("/repos/o/r/pulls"):
            if "after=2" in self.path:
                body, link = [{"number": 3, "id": 3, "title": "Fix totals (closes #10)", "body": "",
                               "html_url": "u3", "updated_at": "2026-11-02T00:00:00Z",
                               "merged_at": "2026-11-02T00:00:00Z", "merge_commit_sha": "c3", "labels": []}], None
            else:
                body = [{"number": 2, "id": 2, "title": "Cancel flow", "body": "Fixes #9", "html_url": "u2",
                         "updated_at": "2026-11-03T00:00:00Z", "merged_at": "2026-11-03T00:00:00Z",
                         "merge_commit_sha": "c2", "labels": []},
                        {"number": 4, "id": 4, "title": "closed unmerged", "body": "", "html_url": "u4",
                         "updated_at": "2026-11-03T00:00:00Z", "merged_at": None, "merge_commit_sha": "x",
                         "labels": []}]
                link = f'<http://127.0.0.1:{port}/repos/o/r/pulls?after=2>; rel="next"'
        elif self.path.startswith("/repos/o/r/issues"):
            body, link = [{"number": 9, "id": 9, "title": "Cancel is broken", "body": "steps", "html_url": "i9",
                           "updated_at": "2026-11-03T00:00:00Z", "closed_at": "2026-11-03T00:00:00Z",
                           "state_reason": "completed", "labels": []},
                          {"number": 2, "id": 2, "pull_request": {}, "updated_at": "2026-11-03T00:00:00Z"}], None
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if link:
            self.send_header("Link", link)
        self.end_headers()
        self.wfile.write(data)


def test_github_issues_connector_pagination_and_links(tmp_path):
    server = HTTPServer(("127.0.0.1", 0), _FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        cfg = GitHubIssuesSource(id="gh", type="github_issues", repo="o/r", api_url=f"http://127.0.0.1:{port}")
        guard = EgressGuard(EgressConfig(), {"127.0.0.1"}, None, None)
        ctx = ConnectorContext(paths=None, guard=guard, git=GuardedGit(guard), log=lambda m: None)
        conn = GitHubIssuesConnector(cfg, ctx)
        batch = next(conn.fetch(conn.discover()[0], None))
        tickets = {r.key: r for r in batch.records if isinstance(r, TicketRecord)}
        links = {(r.ticket_key, r.evidence, r.commit_shas[0]) for r in batch.records if isinstance(r, LinkRecord)}
        assert set(tickets) == {"o/r#2", "o/r#3", "o/r#9"}            # unmerged PR #4 and PR-in-issues skipped
        assert ("o/r#9", "pr_issue_link", "c2") in links and ("o/r#10", "pr_issue_link", "c3") in links
        assert ("o/r#3", "pr_merge", "c3") in links
        assert batch.next_cursor.value == "2026-11-03T00:00:00Z"
    finally:
        server.shutdown()


def test_github_issues_blocked_when_host_not_allowed():
    cfg = GitHubIssuesSource(id="gh", type="github_issues", repo="o/r", api_url="https://api.github.com")
    guard = EgressGuard(EgressConfig(), set(), None, None)
    ctx = ConnectorContext(paths=None, guard=guard, git=GuardedGit(guard), log=lambda m: None)
    with pytest.raises(Exception, match="blocked"):
        next(GitHubIssuesConnector(cfg, ctx).fetch(GitHubIssuesConnector(cfg, ctx).discover()[0], None))
