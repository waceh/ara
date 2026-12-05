"""`ara` command line interface (P1 scope: workspace, sources, sync, search, status, audit)."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .. import __version__
from ..config.loader import ConfigError, load_global, save_global
from ..config.models import (BuildConfig, ConfluenceSource, GitHubIssuesSource, GitSource, GitWikiSource, JiraSource,
                             MdFolderSource, TicketFileSource)
from ..connectors.base import ConnectorContext
from ..connectors.git import repo_key_of
from ..connectors.registry import make_connector
from ..index import snapshot as snap
from ..paths import ara_home
from ..retrieve.search import SearchFilters, data_level, index_summary, search
from ..text.tokenize import Tokenizer
from ..util import iso, utcnow
from ..workspace import Workspace, WorkspaceError

app = typer.Typer(help="ARA — 로컬 전용 코드·문서·티켓 지식 엔진", no_args_is_help=True,
                  pretty_exceptions_enable=False)
source_app = typer.Typer(help="소스(Git 저장소, 문서 폴더) 관리", no_args_is_help=True)
source_add_app = typer.Typer(help="소스 추가", no_args_is_help=True)
setup_app = typer.Typer(help="오프라인 실행 준비 (명시적 다운로드)", no_args_is_help=True)
audit_app = typer.Typer(help="감사 리포트", no_args_is_help=True)
workspace_app = typer.Typer(help="workspace 목록·기본값", no_args_is_help=True)
history_app = typer.Typer(help="변경 이력·티켓 연결", no_args_is_help=True)
eval_app = typer.Typer(help="평가", no_args_is_help=True)
bench_app = typer.Typer(help="외부 벤치마크 (SWE-bench 형식)", no_args_is_help=True)
rank_app = typer.Typer(help="학습 순위 모델·컨포멀 보정", no_args_is_help=True)
lexicon_app = typer.Typer(help="한↔영 용어 사전", no_args_is_help=True)
app.add_typer(source_app, name="source")
source_app.add_typer(source_add_app, name="add")
app.add_typer(setup_app, name="setup")
app.add_typer(audit_app, name="audit")
app.add_typer(workspace_app, name="workspace")
app.add_typer(history_app, name="history")
app.add_typer(eval_app, name="eval")
app.add_typer(bench_app, name="bench")
app.add_typer(rank_app, name="rank")
app.add_typer(lexicon_app, name="lexicon")
llm_app = typer.Typer(help="로컬 LLM", no_args_is_help=True)
client_app = typer.Typer(help="외부 CLI 연동 프로필 (aider, opencode, MCP)", no_args_is_help=True)
app.add_typer(llm_app, name="llm")
app.add_typer(client_app, name="client")

console = Console()
err = Console(stderr=True)


class State:
    workspace: str | None = None


state = State()


def _fail(msg: str, code: int = 1) -> None:
    err.print(f"[red]error:[/red] {escape(msg)}")
    raise typer.Exit(code)


def _ws() -> Workspace:
    try:
        return Workspace.open(state.workspace)
    except (WorkspaceError, ConfigError) as e:
        _fail(str(e))
        raise  # unreachable


@app.callback()
def main(workspace: Optional[str] = typer.Option(None, "--workspace", "-w", help="workspace id (기본: 기본 workspace)"),
         version: bool = typer.Option(False, "--version", help="버전 출력")) -> None:
    if version:
        console.print(f"ara {__version__}")
        raise typer.Exit()
    state.workspace = workspace


# ============================================================================ workspace

@app.command()
def init(workspace_id: str = typer.Argument(..., help="workspace id (예: acme)"),
         name: Optional[str] = typer.Option(None, help="표시 이름")) -> None:
    """새 workspace를 만든다."""
    try:
        ws = Workspace.create(workspace_id, name)
    except WorkspaceError as e:
        _fail(str(e))
    console.print(f"[green]created[/green] workspace [bold]{workspace_id}[/bold] at {ws.paths.root}")
    console.print("next: [cyan]ara source add git <url>[/cyan] → [cyan]ara sync[/cyan] → [cyan]ara search \"…\"[/cyan]")


@workspace_app.command("list")
def workspace_list() -> None:
    """workspace 목록."""
    root = ara_home() / "workspaces"
    default = load_global().default_workspace
    if not root.is_dir():
        console.print("(none)")
        return
    for d in sorted(p for p in root.iterdir() if (p / "ara.yaml").exists()):
        mark = "*" if d.name == default else " "
        console.print(f"{mark} {d.name}")


@workspace_app.command("use")
def workspace_use(workspace_id: str) -> None:
    """기본 workspace를 바꾼다."""
    if not (ara_home() / "workspaces" / workspace_id / "ara.yaml").exists():
        _fail(f"workspace '{workspace_id}' not found")
    cfg = load_global()
    cfg.default_workspace = workspace_id
    save_global(cfg)
    console.print(f"default workspace: {workspace_id}")


# ============================================================================ sources

def _unique_source_id(ws: Workspace, base: str) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", base.lower()).strip("-") or "src"
    if not base[0].isalpha():
        base = "s-" + base
    base = base[:56]
    existing = {s.id for s in ws.config.sources}
    if base not in existing:
        return base
    i = 2
    while f"{base}-{i}" in existing:
        i += 1
    return f"{base}-{i}"


@source_add_app.command("git")
def source_add_git(url: str = typer.Argument(..., help="git URL 또는 로컬 저장소 경로"),
                   source_id: Optional[str] = typer.Option(None, "--id"),
                   branch: str = typer.Option("auto", help="기본 브랜치 (auto = 원격 기본값)"),
                   auth: Optional[str] = typer.Option(None, help="keychain:<service>/<account> 또는 env:<VAR>"),
                   build_cmd: Optional[str] = typer.Option(None, help="수정 제안 검증용 빌드 명령"),
                   test_cmd: Optional[str] = typer.Option(None, help="수정 제안 검증용 테스트 명령")) -> None:
    """Git 저장소를 소스로 추가한다."""
    ws = _ws()
    key = repo_key_of(url)
    if any(getattr(s, "url", None) and repo_key_of(s.url) == key for s in ws.config.sources):
        _fail(f"{key} is already registered")
    sid = source_id or _unique_source_id(ws, "git-" + key.rsplit("/", 1)[-1])
    build = BuildConfig(cmd=build_cmd, test=test_cmd) if (build_cmd or test_cmd) else None
    try:
        src = GitSource(id=sid, type="git", url=url, branch=branch, auth=auth, build=build)
    except Exception as e:
        _fail(str(e))
    ws.config.sources.append(src)
    ws.save()
    console.print(f"[green]added[/green] {sid} → {key}")


@source_add_app.command("docs")
def source_add_docs(path: Path = typer.Argument(..., help="Markdown 폴더 경로"),
                    source_id: Optional[str] = typer.Option(None, "--id")) -> None:
    """로컬 Markdown 폴더를 문서 소스로 추가한다."""
    ws = _ws()
    p = path.expanduser().resolve()
    if not p.is_dir():
        _fail(f"not a directory: {p}")
    sid = source_id or _unique_source_id(ws, "docs-" + p.name)
    ws.config.sources.append(MdFolderSource(id=sid, type="mdfolder", path=str(p)))
    ws.save()
    console.print(f"[green]added[/green] {sid} → {p}")


@source_add_app.command("github-issues")
def source_add_github_issues(repo: str = typer.Argument(..., help="owner/name"),
                             source_id: Optional[str] = typer.Option(None, "--id"),
                             api_url: str = typer.Option("https://api.github.com", help="GitHub Enterprise: https://<host>/api/v3"),
                             auth: Optional[str] = typer.Option(None, help="keychain:<service>/<account> 또는 env:<VAR>"),
                             since_days: int = typer.Option(730, help="최근 N일")) -> None:
    """GitHub 이슈·머지된 PR을 티켓 소스로 추가한다."""
    ws = _ws()
    sid = source_id or _unique_source_id(ws, "gh-" + repo.split("/")[-1])
    try:
        src = GitHubIssuesSource(id=sid, type="github_issues", repo=repo, api_url=api_url, auth=auth,
                                 since_days=since_days)
    except Exception as e:
        _fail(str(e))
    ws.config.sources.append(src)
    ws.save()
    console.print(f"[green]added[/green] {sid} → {repo} issues/PRs")


@source_add_app.command("tickets")
def source_add_tickets(path: Path = typer.Argument(..., help="티켓 내보내기 파일 (JSON 배열 또는 JSONL)"),
                       source_id: Optional[str] = typer.Option(None, "--id"),
                       url_template: Optional[str] = typer.Option(None, help="예: https://jira.acme.io/browse/{key}")) -> None:
    """오프라인 티켓 내보내기 파일(Jira export 등)을 티켓 소스로 추가한다."""
    ws = _ws()
    p = path.expanduser().resolve()
    if not p.is_file():
        _fail(f"not a file: {p}")
    sid = source_id or _unique_source_id(ws, "tickets-" + p.stem)
    ws.config.sources.append(TicketFileSource(id=sid, type="ticketfile", path=str(p), url_template=url_template))
    ws.save()
    console.print(f"[green]added[/green] {sid} → {p}")


def _add_source(ws, src, label: str) -> None:
    ws.config.sources.append(src)
    ws.save()
    console.print(f"[green]added[/green] {src.id} → {label}")


_AUTH_HELP = "keychain:<service>/<account> 또는 env:<VAR> (API 토큰 / PAT)"
_USER_HELP = "Cloud: 계정 이메일 (Basic 인증). Server/DC PAT는 생략 (Bearer)"


@source_add_app.command("jira")
def source_add_jira(url: str = typer.Argument(..., help="https://acme.atlassian.net 또는 https://jira.acme.io"),
                    projects: list[str] = typer.Option([], "--project", "-p", help="프로젝트 키 (여러 번 지정)"),
                    jql: Optional[str] = typer.Option(None, help="추가 JQL 필터 (AND로 결합)"),
                    server: bool = typer.Option(False, "--server", help="Server/Data Center (REST v2)"),
                    auth: Optional[str] = typer.Option(None, help=_AUTH_HELP),
                    auth_user: Optional[str] = typer.Option(None, help=_USER_HELP),
                    acceptance_field: Optional[str] = typer.Option(None, help="인수 조건 필드 (예: customfield_10042)"),
                    since_days: int = typer.Option(730, help="최근 N일"),
                    source_id: Optional[str] = typer.Option(None, "--id")) -> None:
    """Jira 이슈를 티켓 소스로 추가한다. 프로젝트 키는 커밋 메시지·브랜치 연결 패턴에도 자동 추가된다."""
    ws = _ws()
    if not projects and not jql:
        _fail("--project 또는 --jql 중 하나는 필요합니다")
    sid = source_id or _unique_source_id(ws, "jira" + (f"-{projects[0].lower()}" if projects else ""))
    try:
        src = JiraSource(id=sid, type="jira", url=url, projects=[k.upper() for k in projects], jql=jql,
                         api_version="2" if server else "3", auth=auth, auth_user=auth_user,
                         acceptance_field=acceptance_field, since_days=since_days)
    except Exception as e:
        _fail(str(e))
    _add_source(ws, src, f"{url} ({', '.join(src.projects) or 'jql'})")


@source_add_app.command("confluence")
def source_add_confluence(url: str = typer.Argument(..., help="Cloud: https://acme.atlassian.net/wiki"),
                          spaces: list[str] = typer.Option(..., "--space", "-s", help="스페이스 키 (여러 번 지정)"),
                          auth: Optional[str] = typer.Option(None, help=_AUTH_HELP),
                          auth_user: Optional[str] = typer.Option(None, help=_USER_HELP),
                          source_id: Optional[str] = typer.Option(None, "--id")) -> None:
    """Confluence 스페이스의 페이지를 문서 소스로 추가한다."""
    ws = _ws()
    sid = source_id or _unique_source_id(ws, "conf-" + spaces[0].lower())
    try:
        src = ConfluenceSource(id=sid, type="confluence", url=url, spaces=spaces, auth=auth, auth_user=auth_user)
    except Exception as e:
        _fail(str(e))
    _add_source(ws, src, f"{url} ({', '.join(spaces)})")


@source_add_app.command("wiki")
def source_add_wiki(url: str = typer.Argument(..., help="Git 위키 URL (예: https://github.com/acme/api.wiki.git)"),
                    auth: Optional[str] = typer.Option(None, help=_AUTH_HELP),
                    source_id: Optional[str] = typer.Option(None, "--id")) -> None:
    """Git 기반 위키(GitHub·GitLab·Gitea)를 문서 소스로 추가한다."""
    ws = _ws()
    sid = source_id or _unique_source_id(ws, "wiki-" + repo_key_of(url).rsplit("/", 1)[-1].removesuffix(".wiki"))
    try:
        src = GitWikiSource(id=sid, type="git_wiki", url=url, auth=auth)
    except Exception as e:
        _fail(str(e))
    _add_source(ws, src, url)


@source_app.command("list")
def source_list() -> None:
    """등록된 소스 목록."""
    ws = _ws()
    rows = {r["source_id"]: r for r in ws.state.execute("SELECT * FROM sources")}
    t = Table("id", "type", "target", "last sync", "last error")
    for s in ws.config.sources:
        r = rows.get(s.id)
        target = getattr(s, "url", None) or getattr(s, "repo", None) or getattr(s, "path", "")
        t.add_row(s.id, s.type, target, (r and r["last_check"]) or "-", (r and r["last_error"]) or "")
    console.print(t)


@source_app.command("remove")
def source_remove(source_id: str) -> None:
    """소스를 제거한다 (다음 sync에서 색인에서도 빠진다)."""
    ws = _ws()
    before = len(ws.config.sources)
    ws.config.sources = [s for s in ws.config.sources if s.id != source_id]
    if len(ws.config.sources) == before:
        _fail(f"unknown source '{source_id}'")
    ws.save()
    console.print(f"removed {source_id} (run `ara sync` to update the index)")


@source_app.command("test")
def source_test(source_id: Optional[str] = typer.Argument(None)) -> None:
    """소스 접근 가능 여부를 확인한다."""
    ws = _ws()
    ctx = ConnectorContext(paths=ws.paths, guard=ws.guard, git=ws.git, log=lambda m: None)
    failed = False
    for s in ws.config.sources:
        if source_id and s.id != source_id:
            continue
        res = make_connector(s, ctx).check()
        failed |= not res.ok
        console.print(f"{'[green]ok[/green]' if res.ok else '[red]fail[/red]'}  {s.id}: {escape(res.message)}")
    if failed:
        raise typer.Exit(1)


# ============================================================================ sync / search / status

@app.command("sync")
def sync_cmd(full: bool = typer.Option(False, help="증분이 아닌 전체 재색인"),
             force: bool = typer.Option(False, help="색인 급감 검사를 무시하고 활성화")) -> None:
    """모든 소스를 수집하고 새 스냅샷을 만들어 활성화한다."""
    from ..sync import sync

    ws = _ws()
    if not ws.config.sources:
        _fail("no sources registered; use `ara source add git <url>` or `ara source add docs <path>`")
    try:
        res = sync(ws, full=full, force=force, log=lambda m: console.print(f"[dim]{escape(m)}[/dim]"))
    except snap.IndexBusy as e:
        _fail(str(e))
    except snap.SnapshotError as e:
        _fail(f"snapshot rejected: {e}")
    s = res.stats
    if res.unchanged:
        console.print(f"[green]up to date[/green] (snapshot {res.snapshot_id})")
    else:
        console.print(f"[green]active snapshot[/green] {res.snapshot_id}")
        console.print(f"  repos indexed {len(s['repos_indexed'])}, kept {len(s['repos_kept'])}, "
                      f"removed {len(s['repos_removed'])} | files {s['files']} | symbols {s['symbols']} | "
                      f"chunks {s['chunks']} | calls {s['calls']} (+{s['http_edges']} http) | "
                      f"documents {s['documents']} | vault files {s['vault_files']}")
        if s.get("commits") or s.get("tickets"):
            console.print(f"  history: commits {s['commits']} | refs {s['commit_refs']} | co-change pairs "
                          f"{s['cochange_pairs']} | tickets {s['tickets']} | ticket↔commit links {s['ticket_commit_links']}")
        if s["redactions"]:
            console.print(f"  [yellow]redacted[/yellow] {s['redactions']}")
        if s["unparsed_languages"]:
            console.print(f"  [yellow]no grammar (line chunks used)[/yellow] {s['unparsed_languages']} "
                          "→ `ara setup grammars --lang <name>`")
    if res.errors:
        for sid, e in res.errors.items():
            err.print(f"[red]source {sid} failed:[/red] {escape(e)}")
        raise typer.Exit(2)


@app.command("search")
def search_cmd(query: str = typer.Argument(...),
               limit: int = typer.Option(10, "--limit", "-n"),
               repo: list[str] = typer.Option([], "--repo", help="repo_key 필터 (반복 가능)"),
               origin: list[str] = typer.Option([], "--origin", help="code | document | vault"),
               no_tests: bool = typer.Option(False, "--no-tests", help="테스트 코드 제외"),
               as_json: bool = typer.Option(False, "--json"),
               full: bool = typer.Option(False, "--full", help="스니펫 전체 출력")) -> None:
    """활성 스냅샷에서 근거를 검색한다 (LLM 없이 동작)."""
    ws = _ws()
    path = snap.active_path(ws.paths)
    if path is None:
        _fail("no active snapshot; run `ara sync` first")
    conn = snap.open_readonly(path)
    hits = search(conn, query, tokenizer=Tokenizer(list(ws.config.language_packs)), limit=limit,
                  filters=SearchFilters(repo_keys=repo, origins=origin, include_tests=not no_tests))
    if as_json:
        print(json.dumps({"schema_version": 1, "snapshot_id": snap.active_snapshot_id(ws.paths),
                          "query": query, "evidence": [h.to_dict() for h in hits]}, ensure_ascii=False, indent=2))
        return
    if not hits:
        console.print("no results")
        return
    for h in hits:
        if h.origin == "code":
            loc = f"{h.repo_key}:{h.path}:{h.start_line}-{h.end_line}"
            label = h.symbol or "(file region)"
        else:
            loc = f"{h.uri}:{h.start_line}-{h.end_line}"
            label = h.heading or h.title or ""
        flags = " ".join(k for k in ("is_core", "is_boilerplate", "test") if h.signals.get(k))
        console.print(f"[bold cyan][{h.evidence_id}][/bold cyan] [bold]{h.score:5.1f}[/bold]  "
                      f"{escape(label)}  [dim]{escape(loc)}[/dim] [magenta]{flags}[/magenta]")
        snippet = h.snippet if full else "\n".join(h.snippet.split("\n")[:8])
        console.print(f"[dim]{escape(snippet)}[/dim]\n")


@app.command()
def status(as_json: bool = typer.Option(False, "--json")) -> None:
    """workspace 상태: 소스, 활성 스냅샷, 데이터 수준."""
    ws = _ws()
    path = snap.active_path(ws.paths)
    summary = None
    if path is not None:
        conn = snap.open_readonly(path)
        summary = index_summary(conn)
        conn.close()
    info = {
        "workspace": ws.config.id,
        "root": str(ws.paths.root),
        "mode": ws.global_config.mode,
        "sources": [{"id": s.id, "type": s.type} for s in ws.config.sources],
        "snapshot": summary,
        "data_level": data_level(summary) if summary else None,
        "egress_policy": ws.global_config.egress.policy,
    }
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    console.print(f"[bold]{ws.config.id}[/bold]  ({ws.paths.root})  mode={info['mode']} "
                  f"egress={info['egress_policy']}")
    console.print(f"sources: {len(ws.config.sources)}")
    if summary is None:
        console.print("snapshot: none (run `ara sync`)")
        return
    console.print(f"snapshot: {summary['snapshot_id']}  built {summary['built_at']}  "
                  f"data level [bold]{info['data_level']}[/bold]")
    console.print(f"  repos {summary['repos']} | files {summary['files']} | symbols {summary['symbols']} | "
                  f"chunks {summary['chunks']} | calls {summary['calls']} (http {summary['http_edges']}) | "
                  f"documents {summary['documents']} | vault chunks {summary['vault_chunks']}")
    t = Table("repo", "branch", "commit", "layer")
    for r in summary["repos_detail"]:
        t.add_row(r["repo_key"], r["default_branch"], r["commit_sha"], r["layer"] or "-")
    if summary["repos_detail"]:
        console.print(t)


# ============================================================================ history / eval / bench

def _index_conn(ws: Workspace):
    path = snap.active_path(ws.paths)
    if path is None:
        _fail("no active snapshot; run `ara sync` first")
    return snap.open_readonly(path)


@history_app.command("keys")
def history_keys() -> None:
    """커밋 이력에서 티켓 키 패턴 후보를 제안한다 (linking.ticket_key_patterns 설정용)."""
    from ..history.commits import CommitInfo
    from ..history.linking import suggest_key_patterns
    from ..util import utcnow as _now

    ws = _ws()
    conn = _index_conn(ws)
    commits = [CommitInfo(sha="", parents=[], author_time=_now(), author_name="", author_email="",
                          subject=m.split("\n", 1)[0], body="") for (m,) in conn.execute("SELECT message FROM commits")]
    conn.close()
    sugg = suggest_key_patterns(commits)
    if not sugg:
        console.print("no Jira-style keys found in commit subjects (GitHub #N references are linked automatically)")
        return
    for pattern, n in sugg:
        console.print(f"{pattern:<16} {n} commits")
    console.print(f"current: {ws.config.linking.ticket_key_patterns or '(none)'} — "
                  "add to ara.yaml → linking.ticket_key_patterns, then `ara sync --full`")


@history_app.command("stats")
def history_stats() -> None:
    """이력·연결 통계."""
    ws = _ws()
    conn = _index_conn(ws)
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    console.print(f"commits {q('SELECT count(*) FROM commits')} | commit refs {q('SELECT count(*) FROM commit_refs')} | "
                  f"tickets {q('SELECT count(*) FROM tickets')} | linked tickets (≥0.8) "
                  f"{q('SELECT count(DISTINCT ticket_id) FROM ticket_commits WHERE confidence >= 0.8')} | "
                  f"co-change pairs {q('SELECT count(*) FROM cochange')} | owners rows {q('SELECT count(*) FROM file_owners')}")
    for r in conn.execute("SELECT evidence, count(*) AS n, round(avg(confidence),2) AS c FROM ticket_commits "
                          "GROUP BY evidence ORDER BY n DESC"):
        console.print(f"  {r['evidence']:<16} {r['n']:>6}  avg conf {r['c']}")
    conn.close()


def _print_eval(summary: dict, title: str) -> None:
    console.print(f"[bold]{title}[/bold]  n={summary.get('n', 0)} errors={summary.get('errors', 0)}")
    if not summary.get("n"):
        return
    t = Table("metric", "@1", "@5", "@10")
    for m in ("hit", "recall", "ndcg"):
        t.add_row(m, *(f"{summary[f'{m}@{k}']:.3f}" for k in (1, 5, 10)))
    console.print(t)
    console.print(f"MRR {summary['mrr']:.3f}")
    if summary.get("by_language"):
        lt = Table("language", "n", "hit@5", "recall@10")
        for lang, v in summary["by_language"].items():
            lt.add_row(lang, str(v["n"]), f"{v['hit@5']:.3f}", f"{v['recall@10']:.3f}")
        console.print(lt)


@eval_app.command("agent")
def eval_agent(dataset: str = typer.Argument(..., help="ara bench로 가져온 데이터셋 이름"),
               limit: int = typer.Option(12, help="앞에서 N건"),
               tools: str = typer.Option("auto", help="auto | on | off"),
               no_triage: bool = typer.Option(False, "--no-triage"),
               out: Optional[Path] = typer.Option(None, help="결과 JSON 저장 경로")) -> None:
    """실제 로컬 모델로 언어 계층을 측정한다: 도구 호출 성공률, 인용 검증, 정답 파일 인용률."""
    from ..bench.swe import load_items
    from ..eval.agent import run

    ws = _ws()
    llm = _llm(ws, required=True)
    items, skipped = load_items(ws, dataset, limit=limit, log=lambda m: None)
    res = run(ws, llm, items, tools=tools, with_triage=not no_triage, log=lambda m: console.print(f"[dim]{m}[/dim]"))
    res["model"], res["tools"], res["dataset"] = llm.cfg.model, tools, dataset
    if out:
        out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print_json(json.dumps(res["summary"], ensure_ascii=False))


@eval_app.command("locate")
def eval_locate(mode: str = typer.Option("as-of", help="as-of (누수 없음) | current (빠름, 누수 있음)"),
                limit: Optional[int] = typer.Option(None, help="최근 N건만"),
                recent_days: Optional[int] = typer.Option(None, help="최근 N일 티켓만"),
                min_confidence: float = typer.Option(0.8, help="티켓↔커밋 연결 최소 신뢰도"),
                as_json: bool = typer.Option(False, "--json")) -> None:
    """workspace 이력(티켓↔커밋)으로 위치 찾기 정확도를 측정한다."""
    from ..eval.locate import evaluate, items_from_history, save_run

    if mode not in ("as-of", "current"):
        _fail("mode must be as-of or current")
    ws = _ws()
    conn = _index_conn(ws)
    items = items_from_history(ws, conn, min_confidence=min_confidence, recent_days=recent_days, limit=limit)
    conn.close()
    if not items:
        _fail("no evaluable tickets (need tickets linked to commits that modified source files); see `ara history stats`")
    sources = {}
    from ..connectors.git import repo_key_of
    for s in ws.config.sources:
        if s.type == "git":
            sources[repo_key_of(s.url)] = s
    summary, results = evaluate(ws, items, mode=mode, sources_by_repo=sources,
                                log=lambda m: err.print(f"[dim]{escape(m)}[/dim]"))
    eval_id = save_run(ws, "retrieval:rules", mode, summary, results, items)
    if as_json:
        print(json.dumps({"eval_id": eval_id, "mode": mode, **summary}, ensure_ascii=False, indent=2))
        return
    _print_eval(summary, f"locate ({mode}) — {eval_id}")


@bench_app.command("import")
def bench_import(files: list[Path] = typer.Argument(..., help="SWE-bench 형식 파일 (JSON/JSONL/datasets-server rows)"),
                 name: str = typer.Option(..., "--name")) -> None:
    """외부 벤치마크 파일을 가져온다 (ARA는 데이터셋을 직접 다운로드하지 않는다)."""
    from ..bench.swe import import_dataset

    ws = _ws()
    res = import_dataset(ws, [f.expanduser() for f in files], name)
    console.print(f"imported {res['imported']} items ({res['repos']} repos), skipped {res['skipped']} → {res['path']}")


@bench_app.command("list")
def bench_list() -> None:
    """가져온 벤치마크 목록."""
    from ..bench.swe import list_datasets

    for d in list_datasets(_ws()):
        console.print(f"{d['name']:<24} {d['items']:>5} items  {d['repos']:>3} repos")


@bench_app.command("run")
def bench_run(name: str = typer.Argument(...),
              limit: Optional[int] = typer.Option(None),
              repo: list[str] = typer.Option([], "--repo", help="owner/name 필터 (반복 가능)"),
              allow_clone: bool = typer.Option(False, "--allow-clone", help="벤치마크 저장소 clone/fetch 허용 (외부 연결)"),
              as_json: bool = typer.Option(False, "--json")) -> None:
    """벤치마크로 위치 찾기 정확도를 측정한다 (base_commit 시점 색인, 누수 없음)."""
    from ..bench.swe import load_items
    from ..eval.locate import evaluate, save_run

    ws = _ws()
    log = lambda m: err.print(f"[dim]{escape(m)}[/dim]")  # noqa: E731
    try:
        items, skipped = load_items(ws, name, limit=limit, repos=repo, allow_clone=allow_clone, log=log)
    except FileNotFoundError as e:
        _fail(str(e))
    if not items:
        _fail(f"no runnable items ({len(skipped)} skipped)")
    summary, results = evaluate(ws, items, mode="as-of", log=log)
    summary["skipped"] = len(skipped)
    eval_id = save_run(ws, f"bench:{name}", "as-of", summary, results, items)
    if as_json:
        print(json.dumps({"eval_id": eval_id, "dataset": name, **summary}, ensure_ascii=False, indent=2))
        return
    _print_eval(summary, f"bench {name} — {eval_id} (skipped {len(skipped)})")


@bench_app.command("overlay")
def bench_overlay(base: str = typer.Argument(..., help="기준 데이터셋 이름"),
                  overlay: Path = typer.Argument(..., help="번역 오버레이 (### <instance_id> 섹션, [[CODE:n]] 표시)"),
                  name: str = typer.Option(..., "--name", help="새 데이터셋 이름")) -> None:
    """문제 설명을 번역본으로 바꾼 데이터셋을 만든다 (원문 코드 블록은 그대로 유지)."""
    from ..bench.swe import overlay_dataset

    ws = _ws()
    try:
        r = overlay_dataset(ws, base, overlay, name)
    except (FileNotFoundError, ValueError) as e:
        _fail(str(e))
    console.print(f"[green]✓[/green] {r['name']}: {r['items']} items"
              + (f" ([yellow]{len(r['missing'])} not in base[/yellow])" if r["missing"] else ""))


# ============================================================================ rank (P3)

def _lexicon_expander(ws, mode: str):
    """none | packs (built-in + vault glossary + approved) | all (+ unapproved candidates)."""
    if mode == "none":
        return None
    from ..lexicon.lexicon import load_for_workspace

    lex = load_for_workspace(ws, include_candidates=(mode == "all"))
    return lambda it: lex.expansions(it.query)


@rank_app.command("features")
def rank_features(source: str = typer.Argument(..., help="bench:<dataset> 또는 history"),
                  name: Optional[str] = typer.Option(None, "--name", help="특징 데이터셋 이름 (기본: source 이름)"),
                  repo: list[str] = typer.Option([], "--repo", help="bench 저장소 필터 (반복 가능)"),
                  limit: Optional[int] = typer.Option(None),
                  lexicon: str = typer.Option("packs", help="none | packs | all"),
                  allow_clone: bool = typer.Option(False, "--allow-clone")) -> None:
    """정답이 있는 요구사항으로 후보·특징 데이터셋을 만든다 (변경 직전 시점 색인, 누수 없음)."""
    from ..rank.train import build_dataset

    ws = _ws()
    log = lambda m: err.print(f"[dim]{escape(m)}[/dim]")  # noqa: E731
    if source.startswith("bench:"):
        from ..bench.swe import load_items

        try:
            items, skipped = load_items(ws, source[6:], limit=limit, repos=repo, allow_clone=allow_clone, log=log)
        except FileNotFoundError as e:
            _fail(str(e))
        default = source[6:]
    elif source == "history":
        from ..eval.locate import items_from_history

        with _index_conn(ws) as conn:
            items = items_from_history(ws, conn, min_confidence=ws.config.history.min_link_confidence, limit=limit)
        default = "history"
    else:
        _fail("source must be bench:<dataset> or history")
    if not items:
        _fail("no labelled items")
    data = build_dataset(ws, items, name or default, expansions_for=_lexicon_expander(ws, lexicon), log=log)
    with_gold = sum(1 for q in data if q.y.any())
    console.print(f"[green]✓[/green] {name or default}: {len(data)} queries, gold among candidates {with_gold}")


def _print_compare(report: dict, title: str) -> None:
    t = Table(title=title)
    t.add_column("ranker")
    for m in ("hit@1", "hit@5", "hit@10", "recall@10", "mrr"):
        t.add_column(m, justify="right")
    for k, v in report.items():
        t.add_row(k, *[f"{v.get(m, 0):.3f}" for m in ("hit@1", "hit@5", "hit@10", "recall@10", "mrr")])
    console.print(t)


@rank_app.command("compare")
def rank_compare(train: list[str] = typer.Argument(..., help="학습 특징 데이터셋 (여러 개 가능)"),
                 test: list[str] = typer.Option([], "--test", help="평가 데이터셋 (기본: 학습 데이터셋)"),
                 as_json: bool = typer.Option(False, "--json")) -> None:
    """규칙 점수 vs 학습 순위 모델을 저장소 단위 교차검증으로 비교한다 (평가 저장소는 학습에서 제외)."""
    from ..rank.train import ceiling, compare, load_dataset

    ws = _ws()
    try:
        tr = [q for n in train for q in load_dataset(ws, n)]
        te = [q for n in test for q in load_dataset(ws, n)] if test else None
    except (FileNotFoundError, ValueError) as e:
        _fail(str(e))
    report = compare(ws, tr, te)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    _print_compare(report, f"leave-one-repository-out — n={len(te or tr)}, candidate ceiling {ceiling(te or tr):.3f}")


@rank_app.command("train")
def rank_train(datasets: list[str] = typer.Argument(..., help="특징 데이터셋 (여러 개 가능)"),
               force: bool = typer.Option(False, help="min_examples 미만이어도 기준선보다 나으면 승격")) -> None:
    """순위 모델을 학습하고, 기준선(규칙 점수)보다 나을 때만 승격한 뒤 컨포멀 보정값을 저장한다."""
    from ..rank.train import load_dataset, train_and_promote

    ws = _ws()
    try:
        data = [q for n in datasets for q in load_dataset(ws, n)]
    except (FileNotFoundError, ValueError) as e:
        _fail(str(e))
    r = train_and_promote(ws, data, ",".join(datasets), force=force,
                          log=lambda m: err.print(f"[dim]{escape(m)}[/dim]"))
    m = r["metrics"]
    _print_compare({"rule": m["rule"], **m["cv"]}, f"{r['ranker_id']} — {r['status']} ({r['model']}, "
                   f"{m['n_queries']} queries / {m['repos']} repos)")
    cal = r["calibration"]
    if cal:
        h = cal["held_out"]
        console.print(f"calibration {cal['calibration_id']}: α={ws.config.rank.calibration.alpha} "
                  f"q̂={cal['threshold']} T={cal['temperature']} — held-out coverage {h.get('coverage')}, "
                  f"READY {h.get('READY')} / AMBIGUOUS {h.get('AMBIGUOUS')} / NEEDS_INFO {h.get('NEEDS_INFO')}")
    if r["status"] != "promoted":
        console.print("[yellow]not promoted[/yellow]: rule scoring stays in charge"
                  + ("" if m["enough_examples"] else f" (needs ≥ {ws.config.rank.min_examples} queries or --force)"))


@rank_app.command("report")
def rank_report() -> None:
    """학습된 순위 모델과 보정 기록."""
    ws = _ws()
    t = Table(title="rankers")
    for c in ("ranker_id", "model", "status", "n", "MRR (cv)", "rule MRR", "coverage", "created"):
        t.add_column(c)
    for r in ws.state.execute("SELECT * FROM ranker_models ORDER BY created_at DESC LIMIT 20"):
        m = json.loads(r["metrics"])
        c = ws.state.execute("SELECT empirical_coverage FROM calibrations WHERE ranker_id=? ORDER BY created_at DESC",
                             (r["ranker_id"],)).fetchone()
        t.add_row(r["ranker_id"], r["model_type"], r["status"], str(r["n_train"]),
                  f"{m['cv'][m['best']].get('mrr', 0):.3f}", f"{m['rule'].get('mrr', 0):.3f}",
                  f"{c[0]:.3f}" if c and c[0] is not None else "-", r["created_at"][:16])
    console.print(t)


@app.command("triage")
def triage_cmd(requirement: str = typer.Argument(..., help="요구사항 텍스트 또는 @파일경로"),
               repo: list[str] = typer.Option([], "--repo", help="저장소 키로 제한 (반복 가능)"),
               no_llm: bool = typer.Option(False, "--no-llm", help="언어 계층(설명·질문·분할안)을 규칙으로만"),
               as_json: bool = typer.Option(False, "--json")) -> None:
    """요구사항을 READY / AMBIGUOUS / NEEDS_INFO로 판정하고 후보 집합·질문·분할안을 보여 준다."""
    from ..agent.triage_lang import explain
    from ..core.tools import Core
    from ..rank.triage import triage

    ws = _ws()
    text = Path(requirement[1:]).read_text(encoding="utf-8") if requirement.startswith("@") else requirement
    llm = None if no_llm else _llm(ws)
    core = Core(ws)
    try:
        r = triage(ws, core.conn, text, repo_keys=repo or None)
        lang = explain(ws, llm, core, text, r)
    finally:
        core.close()
    if as_json:
        print(json.dumps({**r.to_dict(), **lang}, ensure_ascii=False, indent=2))
        return
    if lang["status"] != r.status:
        console.print(f"[bold red]{lang['status']}[/bold red] {' '.join(lang['reasons'])} "
                      f"[dim](파이프라인 판정 {r.status} → 언어 계층이 하향)[/dim]")
    color = {"READY": "green", "AMBIGUOUS": "yellow", "NEEDS_INFO": "red"}[r.status]
    level = f" @ {r.confidence_level:.0%}" if r.confidence_level else ""
    console.print(f"[bold {color}]{r.status}[/bold {color}] ({r.decision_method}{level}) "
              f"{' '.join(r.reasons)}  lead repos: {', '.join(r.lead_repos) or '-'}")
    if r.expansions:
        console.print("[dim]용어 확장: " + ", ".join(f"{k}→{'/'.join(v)}" for k, v in list(r.expansions.items())[:8]) + "[/dim]")
    in_set = {(c.repo_key, c.path) for c in r.candidate_set}
    t = Table()
    for c in ("", "repo", "path", "score", "rule", "why"):
        t.add_column(c)
    for c in r.ranked[:10]:
        t.add_row("●" if (c.repo_key, c.path) in in_set else "", c.repo_key, c.path, f"{c.score:.3f}",
                  f"{c.rule_score:.1f}", ", ".join(c.top_features))
    console.print(t)
    _print_lang(lang)


def _print_lang(lang: dict) -> None:
    if len(lang["items"]) > 1:
        console.print("[bold]작업 항목[/bold]")
        for it in lang["items"]:
            console.print(f"  {it['item_id']}. {escape(it['text'])}")
    if lang["summary_markdown"]:
        console.print(f"\n{escape(lang['summary_markdown'])}")
    ni, am = lang.get("needs_info"), lang.get("ambiguous")
    if ni:
        for sp in ni["split_proposal"]:
            console.print(f"  [yellow]분할[/yellow] {escape(sp['title'])}  [dim]{', '.join(sp['expected_repos'])}[/dim]")
        for q in ni["questions"]:
            console.print(f"  [yellow]질문[/yellow] ({q['slot']}) {escape(q['question'])}")
    if am:
        for o in am["options"]:
            star = " ★" if am.get("recommendation") == o["option_id"] else ""
            console.print(f"  [yellow]{o['option_id']}{star}[/yellow] {escape(o['file'])} — {escape(o['approach'])}")
            if o["pros"] or o["cons"]:
                console.print(f"     [green]+[/green] {escape('; '.join(o['pros']))}  [red]-[/red] {escape('; '.join(o['cons']))}")
        if am.get("decision_hint"):
            console.print(f"  [bold]결정 필요:[/bold] {escape(am['decision_hint'])}")
    m = lang["language"]
    console.print(f"[dim]언어 계층: {m['method']}{' · ' + ' · '.join(m['warnings']) if m['warnings'] else ''}[/dim]")


def _llm(ws, *, required: bool = False):
    """LLM client if a local server is reachable (autostart per ~/.ara/config.yaml), else None."""
    from ..llm.client import LLMClient, LLMError

    try:
        llm = LLMClient(ws.global_config.llm, ws.guard, ws.state)
        llm.ensure_running()
        return llm
    except LLMError as e:
        if required:
            _fail(str(e))
        err.print(f"[yellow]LLM 없이 진행:[/yellow] {escape(str(e))}")
        return None


# ============================================================================ P5: ask / serve / mcp / llm / client

@app.command("ask")
def ask_cmd(question: str = typer.Argument(...),
            tools: Optional[str] = typer.Option(None, help="auto | on | off (기본: ara.yaml agent.use_tools)"),
            as_json: bool = typer.Option(False, "--json"),
            verbose: bool = typer.Option(False, "-v", help="도구 호출 표시")) -> None:
    """근거를 인용하는 Q&A (로컬 LLM + 사내 색인)."""
    from ..agent.ask import ask

    ws = _ws()
    out = ask(ws, _llm(ws), question, use_tools=tools, log=(lambda m: err.print(f"[dim]{m}[/dim]")) if verbose
              else (lambda m: None))
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    console.print(out["answer_markdown"])
    console.print()
    for ev in out["evidence"]:
        console.print(f"[cyan][{ev['evidence_id']}][/cyan] [dim]{escape(ev['label'])}[/dim]")
    s = out["stats"]
    console.print(f"[dim]신뢰도 {out['confidence']} · LLM {s['llm_calls']}회 · 도구 {s['tool_calls']}회"
                  f"{' (잘못된 호출 ' + str(s['invalid_tool_calls']) + ')' if s['invalid_tool_calls'] else ''}"
                  f" · {s['ms'] / 1000:.1f}s{' · ' + ' · '.join(out['warnings']) if out['warnings'] else ''}[/dim]")


@app.command("serve")
def serve_cmd(host: Optional[str] = typer.Option(None), port: Optional[int] = typer.Option(None)) -> None:
    """창구 서버: OpenAI 호환 API(맥락 주입) + MCP(HTTP) — 기본 127.0.0.1:8740."""
    import uvicorn

    from ..serve.app import create_app, load_token, token_path

    ws = _ws()
    host = host or ws.config.serve.host
    if host not in ("127.0.0.1", "localhost", "::1") and ws.global_config.mode != "team":
        _fail("personal 모드에서는 127.0.0.1에만 바인딩합니다 (팀 모드: P8)")
    token = load_token(ws)
    llm = _llm(ws)
    port = port or ws.config.serve.port
    console.print(f"[green]ara serve[/green] http://{host}:{port}  (OpenAI API: /v1 · MCP: /mcp)")
    console.print(f"[dim]토큰: {token_path(ws)}  — 클라이언트 설정: ara client setup <aider|opencode|mcp-json>[/dim]")
    uvicorn.run(create_app(ws, llm, token), host=host, port=port, log_level="warning")


@app.command("mcp")
def mcp_cmd() -> None:
    """MCP 서버 (stdio) — MCP 지원 CLI가 하위 프로세스로 실행한다."""
    from ..llm.client import LLMClient, LLMError
    from ..mcp_server.server import build_server

    ws = _ws()

    def llm_factory():
        try:
            c = LLMClient(ws.global_config.llm, ws.guard, ws.state)
            return c if c.healthy() else None
        except LLMError:
            return None
    build_server(ws, llm_factory).run("stdio")


@llm_app.command("check")
def llm_check() -> None:
    """로컬 LLM 서버 연결·도구 호출을 확인한다."""
    from ..llm.client import LLMError

    ws = _ws()
    llm = _llm(ws, required=True)
    try:
        res = llm.chat([{"role": "user", "content": "1+1은? 숫자만."}], max_tokens=200, purpose="check")
        console.print(f"[green]ok[/green] {llm.base} model={llm.cfg.model} → {escape(res.content[:60])}")
        tool = [{"type": "function", "function": {"name": "search", "description": "search the index",
                 "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}}]
        res = llm.chat([{"role": "user", "content": "search 도구로 '쿠폰'을 검색해."}], tools=tool, max_tokens=300,
                       purpose="check")
        ok = bool(res.tool_calls) and res.tool_calls[0].arguments is not None
        console.print(f"tool calling: {'[green]ok[/green]' if ok else '[yellow]no valid tool call[/yellow]'}")
    except LLMError as e:
        _fail(str(e))


@llm_app.command("stop")
def llm_stop() -> None:
    """ARA가 자동 기동한 로컬 LLM 서버를 끈다."""
    from ..llm.client import stop_server

    pid = stop_server()
    console.print(f"stopped pid {pid}" if pid else "ARA가 띄운 서버가 없습니다")


@client_app.command("setup")
def client_setup(tool: str = typer.Argument(..., help="aider | opencode | mcp-json")) -> None:
    """외부 CLI가 ara serve(로컬 모델 + 사내 맥락)를 쓰도록 설정 파일·실행 스크립트를 만든다."""
    from ..clients.setup import setup

    ws = _ws()
    try:
        out = setup(ws, tool)
    except ValueError as e:
        _fail(str(e))
    console.print(f"[green]생성[/green] {out['dir']}")
    for f in out["files"]:
        console.print(f"  {f}")
    for n in out["notes"]:
        console.print(f"[yellow]참고[/yellow] {escape(n)}")


# ============================================================================ lexicon (P3)

@lexicon_app.command("build")
def lexicon_build(source: str = typer.Argument("history", help="history 또는 bench:<dataset>"),
                  limit: Optional[int] = typer.Option(None)) -> None:
    """한국어 요구사항 × 실제 수정 파일에서 용어 후보를 학습한다 (승인 전에는 질의 확장에 쓰지 않음)."""
    from ..eval.locate import AsOfIndexCache, items_from_history
    from ..lexicon import pmi

    ws = _ws()
    tok = Tokenizer(list(ws.config.language_packs))
    log = lambda m: err.print(f"[dim]{escape(m)}[/dim]")  # noqa: E731
    if source.startswith("bench:"):
        from ..bench.swe import load_items

        items, _ = load_items(ws, source[6:], limit=limit, log=log)
    else:
        with _index_conn(ws) as conn:
            items = items_from_history(ws, conn, min_confidence=ws.config.history.min_link_confidence, limit=limit)
    cache = AsOfIndexCache(ws, log)
    pairs = []
    for it in items:
        ko = pmi.korean_terms(tok, it.query)
        if not ko:
            continue
        conn = snap.open_readonly(cache.get(it.repo_key, it.mirror_path, it.commit))
        try:
            q = ",".join("?" * len(it.gold_files))
            names = [r[0] for r in conn.execute(
                f"SELECT s.name FROM symbols s JOIN files f ON f.file_id=s.file_id WHERE f.repo_key=? "
                f"AND f.path IN ({q})", (it.repo_key, *it.gold_files))]
        finally:
            conn.close()
        pairs.append(pmi.PairItem(it.item_id, ko, pmi.code_terms(tok, it.gold_files, names)))
    cfg = ws.config.lexicon
    cands = pmi.learn(pairs, min_cooccurrence=cfg.min_cooccurrence, min_pmi=cfg.min_pmi,
                      max_candidates=cfg.max_candidates_per_term)
    n = pmi.save(ws.state, cands, source)
    console.print(f"[green]✓[/green] {len(pairs)} Korean items → {len(cands)} candidates ({n} new/updated). "
              "review: ara lexicon list / approve")


@lexicon_app.command("list")
def lexicon_list(status: str = typer.Option("candidate", help="candidate | approved | rejected | all"),
                 limit: int = typer.Option(50)) -> None:
    ws = _ws()
    q = "SELECT * FROM lexicon_candidates" + ("" if status == "all" else " WHERE status=?") + \
        " ORDER BY cooccurrence * pmi DESC LIMIT ?"
    rows = ws.state.execute(q, ((limit,) if status == "all" else (status, limit))).fetchall()
    t = Table(title=f"lexicon ({status})")
    for c in ("한국어", "코드 용어", "함께 나온 수", "PMI", "상태", "근거"):
        t.add_column(c)
    for r in rows:
        t.add_row(r["term_ko"], r["term_code"], str(r["cooccurrence"]), f"{r['pmi']:.2f}", r["status"],
                  ", ".join(json.loads(r["evidence"])[:3]))
    console.print(t)


def _lexicon_set(term_ko: str, term_code: str, status: str) -> None:
    ws = _ws()
    cur = ws.state.execute("UPDATE lexicon_candidates SET status=?, updated_at=? WHERE term_ko=? AND term_code=?",
                           (status, iso(), term_ko, term_code))
    if cur.rowcount == 0:
        if status != "approved":
            _fail("no such candidate")
        ws.state.execute("INSERT INTO lexicon_candidates(term_ko, term_code, cooccurrence, pmi, evidence, origin,"
                         " status, updated_at) VALUES (?,?,0,0,'[]','manual','approved',?)", (term_ko, term_code, iso()))
    console.print(f"[green]✓[/green] {term_ko} → {term_code}: {status}")


@lexicon_app.command("approve")
def lexicon_approve(term_ko: str, term_code: str) -> None:
    """용어 대응을 승인한다 (후보가 없으면 수동 항목으로 추가)."""
    _lexicon_set(term_ko, term_code, "approved")


@lexicon_app.command("reject")
def lexicon_reject(term_ko: str, term_code: str) -> None:
    _lexicon_set(term_ko, term_code, "rejected")


@lexicon_app.command("expand")
def lexicon_expand(text: str = typer.Argument(..., help="요구사항 문장")) -> None:
    """문장이 어떻게 확장되는지 보여 준다 (내장 사전 + vault glossary.md + 승인 항목)."""
    from ..lexicon.lexicon import load_for_workspace

    ws = _ws()
    lex = load_for_workspace(ws)
    exp = lex.expansions(text)
    for k, v in exp.items():
        console.print(f"{k} → {', '.join(v)}")
    if not exp:
        console.print("[dim](확장 없음)[/dim]")


# ============================================================================ setup / audit

@setup_app.command("grammars")
def setup_grammars(lang: list[str] = typer.Option([], "--lang", help="언어 (기본: 주요 언어 세트)"),
                   list_only: bool = typer.Option(False, "--list", help="캐시된 문법만 출력")) -> None:
    """tree-sitter 문법을 내려받는다. 색인 중에는 절대 다운로드하지 않으므로 최초 1회 필요."""
    from ..parse.languages import DEFAULT_GRAMMARS, cached_grammars, download_grammars

    if list_only:
        console.print(", ".join(cached_grammars()) or "(none)")
        return
    langs = lang or DEFAULT_GRAMMARS
    try:
        ws = _ws_optional()
        if ws is not None:
            # explicit, audited network action
            ws.guard._log("tree-sitter-language-pack", "grammar_download", "https", None, True)
    except Exception:
        pass
    n = download_grammars(langs)
    console.print(f"grammars ready ({n}): {', '.join(cached_grammars())}")


def _ws_optional() -> Workspace | None:
    try:
        return Workspace.open(state.workspace)
    except Exception:
        return None


@audit_app.command("egress")
def audit_egress(days: int = typer.Option(30, help="최근 N일"),
                 as_json: bool = typer.Option(False, "--json")) -> None:
    """외부 연결 기록 리포트 (보안 검토 제출용)."""
    ws = _ws()
    since = iso(utcnow() - timedelta(days=days))
    rows = ws.state.execute(
        "SELECT host, purpose, allowed, count(*) AS n, min(at) AS first, max(at) AS last "
        "FROM egress_log WHERE at >= ? GROUP BY host, purpose, allowed ORDER BY host", (since,)).fetchall()
    data = [dict(r) for r in rows]
    if as_json:
        print(json.dumps({"since": since, "policy": ws.global_config.egress.policy, "connections": data},
                         ensure_ascii=False, indent=2))
        return
    console.print(f"egress since {since} (policy={ws.global_config.egress.policy})")
    if not data:
        console.print("no outbound connections recorded")
        return
    t = Table("host", "purpose", "allowed", "count", "first", "last")
    for r in data:
        t.add_row(r["host"], r["purpose"], "yes" if r["allowed"] else "[red]BLOCKED[/red]", str(r["n"]),
                  r["first"], r["last"])
    console.print(t)


if __name__ == "__main__":
    app()
