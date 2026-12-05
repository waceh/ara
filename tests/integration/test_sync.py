from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ara.cli.main import app
from ara.config.models import EgressConfig, GitSource, MdFolderSource
from ara.index import snapshot as snap
from ara.net.egress import EgressDenied, EgressGuard, host_of
from ara.retrieve.search import SearchFilters, index_summary, search
from ara.sync import sync
from ara.text.tokenize import Tokenizer
from ara.workspace import Workspace
from tests.conftest import needs_grammars, write_and_commit

pytestmark = needs_grammars


def _workspace(ara_home, repos, docs_dir: Path | None = None) -> Workspace:
    ws = Workspace.create("acme")
    ws.config.sources = [
        GitSource(id="api", type="git", url=str(repos["api"])),
        GitSource(id="web", type="git", url=str(repos["web"])),
    ]
    if docs_dir is not None:
        ws.config.sources.append(MdFolderSource(id="docs", type="mdfolder", path=str(docs_dir)))
    ws.save()
    return Workspace.open("acme")


def _search(ws: Workspace, q: str, **kw):
    conn = snap.open_readonly(snap.active_path(ws.paths))
    try:
        return search(conn, q, tokenizer=Tokenizer(["ko", "en"]), **kw)
    finally:
        conn.close()


def test_full_sync_builds_searchable_snapshot(ara_home, repos, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "refund.md").write_text("# 환불 정책\n\n## 취소\n배송 전 주문은 전액 환불한다.\n", encoding="utf-8")
    ws = _workspace(ara_home, repos, docs)
    res = sync(ws, log=lambda m: None)
    assert res.snapshot_id and not res.errors

    conn = snap.open_readonly(ws.paths.current_index)
    summary = index_summary(conn)
    paths = {r[0] for r in conn.execute("SELECT path FROM files")}
    layers = {r["repo_key"]: r["layer"] for r in summary["repos_detail"]}
    http = conn.execute(
        "SELECT a.qualified_name, b.qualified_name FROM calls c JOIN symbols a ON a.symbol_id=c.caller_symbol_id "
        "JOIN symbols b ON b.symbol_id=c.callee_symbol_id WHERE c.kind='http'").fetchall()
    direct = conn.execute(
        "SELECT b.name FROM calls c JOIN symbols a ON a.symbol_id=c.caller_symbol_id "
        "JOIN symbols b ON b.symbol_id=c.callee_symbol_id WHERE c.kind='direct' AND a.name='cancel'").fetchall()
    yml = conn.execute("SELECT body FROM chunks c JOIN files f USING(file_id) WHERE f.path LIKE '%application.yml'"
                       ).fetchone()[0]
    conn.close()

    assert summary["repos"] == 2 and summary["documents"] == 1
    assert ".env" not in paths                                   # secret file never indexed
    assert "s3cretValue99" not in yml                            # secret value masked
    assert layers["local/order-api"] == "domain" and layers["local/order-web"] == "frontend"
    assert ("src.api.order.OrderApi#cancel", "com.acme.order.OrderCancelController#cancel") in \
        [(a, b) for a, b in http]                                # cross-repo HTTP edge
    assert ("cancelOrder",) in [tuple(r) for r in direct]        # same-repo call edge

    overall = _search(ws, "주문 취소 환불", limit=5)
    assert "com.acme.order.OrderCancelService#cancelOrder" in [h.symbol for h in overall[:3]]
    hits = _search(ws, "주문 취소 환불", limit=5, filters=SearchFilters(origins=["code"], kinds=["source"]))
    assert hits[0].symbol == "com.acme.order.OrderCancelService#cancelOrder"
    assert hits[0].signals.get("is_core")

    dto_hit = [h for h in _search(ws, "order id", limit=20) if h.symbol and "OrderDto" in h.symbol]
    assert all(h.score <= 12 for h in dto_hit)                   # boilerplate cap

    doc_hits = _search(ws, "배송 전 환불 정책", limit=3, filters=SearchFilters(origins=["document"]))
    assert doc_hits and doc_hits[0].title == "환불 정책"


def test_incremental_and_noop_sync(ara_home, repos):
    ws = _workspace(ara_home, repos)
    first = sync(ws, log=lambda m: None)
    again = sync(ws, log=lambda m: None)
    assert again.unchanged and again.snapshot_id == first.snapshot_id

    write_and_commit(repos["web"], {"src/api/refund.ts":
                                    "export function requestRefund(id: number) { return post(`/v1/refunds/${id}`) }\n"},
                     "add refund")
    second = sync(ws, log=lambda m: None)
    assert second.snapshot_id != first.snapshot_id
    assert second.stats["repos_indexed"] == ["local/order-web"]
    assert second.stats["repos_kept"] == ["local/order-api"]
    assert any(h.symbol and h.symbol.endswith("#requestRefund") for h in _search(ws, "request refund"))
    target = Path(os.readlink(ws.paths.current_index))
    assert target.name == f"{second.snapshot_id}.sqlite"


def test_shrink_check_blocks_activation(ara_home, repos):
    ws = _workspace(ara_home, repos)
    first = sync(ws, log=lambda m: None)
    write_and_commit(repos["api"], {
        "src/main/java/com/acme/order/OrderCancelController.java": None,
        "src/main/java/com/acme/order/OrderCancelService.java": None,
        "src/main/java/com/acme/order/OrderDto.java": None,
        "src/main/resources/application.yml": None,
    }, "remove almost everything")
    with pytest.raises(snap.SnapshotError):
        sync(ws, log=lambda m: None)
    assert snap.active_snapshot_id(ws.paths) == first.snapshot_id   # old snapshot still active
    forced = sync(ws, force=True, log=lambda m: None)
    assert snap.active_snapshot_id(ws.paths) == forced.snapshot_id


def test_failed_source_keeps_previous_index(ara_home, repos, tmp_path):
    ws = _workspace(ara_home, repos)
    sync(ws, log=lambda m: None)
    ws.config.sources[1] = GitSource(id="web", type="git", url=str(tmp_path / "missing" / "order-web"))
    ws.save()
    ws = Workspace.open("acme")
    res = sync(ws, log=lambda m: None)
    assert "web" in res.errors
    conn = snap.open_readonly(ws.paths.current_index)
    keys = {r[0] for r in conn.execute("SELECT repo_key FROM repos")}
    conn.close()
    assert "local/order-web" in keys


def test_egress_guard(tmp_path):
    guard = EgressGuard(EgressConfig(), {"github.com"}, None, tmp_path)
    guard.check("github.com", purpose="git_fetch")
    guard.check(None, purpose="local")
    with pytest.raises(EgressDenied):
        guard.check("api.openai.com", purpose="llm")
    assert host_of("git@github.com:acme/api.git") == "github.com"
    assert host_of("https://gitlab.acme.io/g/p.git") == "gitlab.acme.io"
    assert host_of(str(tmp_path)) is None
    log = next(tmp_path.glob("egress-*.jsonl")).read_text()
    assert "api.openai.com" in log and '"allowed": false' in log
    EgressGuard(EgressConfig(policy="audit_only"), set(), None, None).check("example.com", purpose="x")


def test_cli_flow(ara_home, repos):
    r = CliRunner()
    assert r.invoke(app, ["init", "demo"]).exit_code == 0
    assert r.invoke(app, ["source", "add", "git", str(repos["api"])]).exit_code == 0
    assert r.invoke(app, ["source", "add", "git", str(repos["api"])]).exit_code == 1   # duplicate
    res = r.invoke(app, ["sync"])
    assert res.exit_code == 0, res.output
    res = r.invoke(app, ["search", "cancel order", "--json"])
    assert res.exit_code == 0 and '"evidence"' in res.output
    res = r.invoke(app, ["status", "--json"])
    assert '"data_level": "D0"' in res.output
    assert r.invoke(app, ["audit", "egress"]).exit_code == 0


def test_snapshot_retention_compresses_old(ara_home, repos):
    ws = _workspace(ara_home, repos)
    ws.config.snapshot_retention = 1
    ids = [sync(ws, log=lambda m: None).snapshot_id]
    for i in range(2):
        write_and_commit(repos["web"], {f"src/x{i}.ts": f"export const v{i} = () => {i};\n"}, f"c{i}")
        ids.append(sync(ws, log=lambda m: None).snapshot_id)
    files = {p.name for p in ws.paths.snapshots_dir.iterdir()}
    assert f"{ids[-1]}.sqlite" in files
    assert f"{ids[0]}.sqlite.zst" in files and f"{ids[0]}.sqlite" not in files
    statuses = dict(ws.state.execute("SELECT snapshot_id, status FROM snapshots").fetchall())
    assert statuses[ids[-1]] == "active" and statuses[ids[0]] == "retired"
