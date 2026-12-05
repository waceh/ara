"""External benchmarks in SWE-bench format (SWE-bench, Lite, Verified, Multilingual …).

Only the fields needed for localization are used: repo, instance_id, base_commit, problem_statement,
patch. Gold files = files modified or deleted by the gold patch (new files cannot be "found").

Datasets are imported from a local file (JSON array, JSONL, or a Hugging Face datasets-server
`rows` response); ARA itself never downloads them. Cloning benchmark repositories is a network
action and requires --allow-clone (recorded in the egress audit log).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..config.models import GitSource
from ..connectors.base import ConnectorContext
from ..connectors.git import GitConnector, repo_key_of
from ..eval.locate import EvalItem, gold_filter
from ..net.egress import host_of

_DIFF_RE = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


def gold_from_patch(patch: str) -> list[str]:
    files = []
    for block in re.split(r"(?=^diff --git )", patch, flags=re.M):
        m = _DIFF_RE.match(block)
        if not m:
            continue
        if re.search(r"^--- /dev/null$", block, re.M) or re.search(r"^new file mode", block, re.M):
            continue  # added file: not locatable
        files.append(m.group(1))
    return gold_filter(files)


def _load_rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    s = text.lstrip()
    if s.startswith("{") and '"rows"' in s[:2000]:
        data = json.loads(text)
        return [r.get("row", r) for r in data["rows"]]
    if s.startswith("["):
        data = json.loads(text)
        return [r.get("row", r) if isinstance(r, dict) else r for r in data]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def datasets_dir(ws) -> Path:
    d = ws.paths.root / "bench" / "datasets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def import_dataset(ws, paths: list[Path], name: str) -> dict:
    rows: list[dict] = []
    for p in paths:
        rows.extend(_load_rows(p))
    out, skipped = [], 0
    for r in rows:
        patch = r.get("patch") or ""
        gold = gold_from_patch(patch)
        query = r.get("problem_statement") or ""
        if not (r.get("repo") and r.get("base_commit") and gold and query.strip()):
            skipped += 1
            continue
        repo_url = r.get("repo_url") or f"https://github.com/{r['repo']}.git"
        out.append({"id": r.get("instance_id") or f"{r['repo']}@{r['base_commit'][:8]}", "repo": r["repo"],
                    "repo_url": repo_url, "base_commit": r["base_commit"], "query": query, "gold_files": gold})
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        raise ValueError("dataset name must be [A-Za-z0-9_.-]+")
    target = datasets_dir(ws) / f"{name}.jsonl"
    with target.open("w", encoding="utf-8") as f:
        for row in out:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"name": name, "imported": len(out), "skipped": skipped, "repos": len({r["repo"] for r in out}),
            "path": str(target)}


_FENCE_RE = re.compile(r"```.*?```", re.S)
_MARK_RE = re.compile(r"\[\[CODE:(\d+)\]\]")


def parse_overlay(text: str) -> dict[str, str]:
    """`### <instance_id>` sections; the body is the replacement problem statement."""
    out: dict[str, str] = {}
    cur, buf = None, []
    for line in text.splitlines():
        if line.startswith("### "):
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = line[4:].strip(), []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def apply_overlay(original: str, translated: str) -> str:
    """Re-insert the original fenced code blocks at [[CODE:n]] markers; unreferenced blocks are appended,
    so code, logs and stack traces stay byte-identical to the source issue."""
    blocks = _FENCE_RE.findall(original)
    used: set[int] = set()

    def sub(m: re.Match) -> str:
        n = int(m.group(1))
        if 1 <= n <= len(blocks):
            used.add(n)
            return blocks[n - 1]
        return ""

    text = _MARK_RE.sub(sub, translated)
    rest = [b for i, b in enumerate(blocks, 1) if i not in used]
    return "\n\n".join([text, *rest]) if rest else text


def overlay_dataset(ws, base: str, overlay_path: Path, name: str) -> dict:
    """New dataset = `base` restricted to the items in the overlay, with translated problem statements."""
    src = datasets_dir(ws) / f"{base}.jsonl"
    if not src.exists():
        raise FileNotFoundError(f"dataset '{base}' not imported")
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        raise ValueError("dataset name must be [A-Za-z0-9_.-]+")
    ov = parse_overlay(overlay_path.read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in src.read_text(encoding="utf-8").splitlines() if line.strip()]
    out = []
    for r in rows:
        if r["id"] in ov:
            out.append({**r, "query": apply_overlay(r["query"], ov[r["id"]]), "overlay": overlay_path.name})
    missing = sorted(set(ov) - {r["id"] for r in out})
    with (datasets_dir(ws) / f"{name}.jsonl").open("w", encoding="utf-8") as f:
        for row in out:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"name": name, "items": len(out), "missing": missing}


def list_datasets(ws) -> list[dict]:
    out = []
    for p in sorted(datasets_dir(ws).glob("*.jsonl")):
        rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        out.append({"name": p.stem, "items": len(rows), "repos": len({r["repo"] for r in rows})})
    return out


def load_items(ws, name: str, *, limit: int | None = None, repos: list[str] | None = None,
               allow_clone: bool = False, log=print) -> tuple[list[EvalItem], dict[str, str]]:
    path = datasets_dir(ws) / f"{name}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"dataset '{name}' not imported (ara bench import …)")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if repos:
        wanted = {r.lower() for r in repos}
        rows = [r for r in rows if r["repo"].lower() in wanted]
    if limit:
        rows = rows[:limit]

    ctx = ConnectorContext(paths=ws.paths, guard=ws.guard, git=ws.git, log=log)
    items, skipped = [], {}
    ready: dict[str, GitConnector] = {}
    for r in rows:
        url = r["repo_url"]
        key = repo_key_of(url)
        try:
            conn = ready.get(key)
            if conn is None:
                conn = GitConnector(GitSource(id="bench", type="git", url=url), ctx)
                host = host_of(url)
                if not (conn.mirror / "HEAD").exists():
                    if host and not allow_clone:
                        raise RuntimeError(f"{key} is not cloned; re-run with --allow-clone")
                    if host:
                        ws.guard.source_hosts.add(host)
                    conn.ensure_mirror()
                ready[key] = conn
            try:
                conn.ensure_commit(r["base_commit"])
            except Exception:
                if not allow_clone:
                    raise RuntimeError(f"commit {r['base_commit'][:10]} missing; re-run with --allow-clone")
                if (h := host_of(url)):
                    ws.guard.source_hosts.add(h)
                conn.ensure_commit(r["base_commit"])
            items.append(EvalItem(item_id=r["id"], query=r["query"][:4000], repo_key=key, mirror_path=conn.mirror,
                                  commit=r["base_commit"], gold_files=r["gold_files"], source="bench",
                                  meta={"repo": r["repo"]}))
        except Exception as e:
            skipped[r["id"]] = str(e)
            log(f"[skip] {r['id']}: {e}")
    return items, skipped
