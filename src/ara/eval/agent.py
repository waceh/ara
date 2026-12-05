"""`ara eval agent` — measure the language layer with a real local model (P5 completion criteria):

- tool calling: share of model tool calls that were well-formed (known tool, JSON-object arguments)
- citations: answers with >= 1 citation, answers that needed the correction round, invalid
  citations left after it (must be 0 — they are stripped)
- grounding: the answer cites (or names) a gold file of the benchmark item
- triage explanation: JSON accepted (LLM) vs fallback to rules
Items run against leakage-free as-of indexes (same as `ara eval locate`).
"""

from __future__ import annotations

import statistics
import time

from ..agent.ask import ask
from ..agent.triage_lang import explain
from ..core.tools import Core
from ..index import snapshot as snap
from ..rank.triage import triage
from .locate import AsOfIndexCache

PROMPT = "다음 요구사항을 구현하거나 고치려면 어느 파일의 어떤 코드를 수정해야 하나요? 근거를 인용해 답하세요.\n\n"


def run(ws, llm, items, *, tools: str = "auto", with_triage: bool = True, log=print) -> dict:
    cache = AsOfIndexCache(ws, log=lambda m: None)
    rows = []
    for n, it in enumerate(items, 1):
        conn = snap.open_readonly(cache.get(it.repo_key, it.mirror_path, it.commit))
        core = Core(ws, conn=conn)
        t0 = time.time()
        try:
            out = ask(ws, llm, PROMPT + it.query[:1500], channel="eval", use_tools=tools, core=core)
            cited_paths = {e.get("path") for e in out["evidence"]}
            gold = set(it.gold_files)
            row = {"id": it.item_id, **{k: out["stats"][k] for k in ("llm_calls", "tool_calls", "invalid_tool_calls")},
                   "cited": len(out["evidence"]), "fixed": any(w.startswith("INVALID") for w in out["warnings"]),
                   "no_citation": "NO_CITATIONS" in out["warnings"],
                   "cites_gold": bool(cited_paths & gold),
                   "names_gold": any(g in out["answer_markdown"] or g.rsplit("/", 1)[-1] in out["answer_markdown"]
                                     for g in gold),
                   "prefetch_gold": any(ev.path in gold for ev in core.evidence.list()[:ws.config.agent.prefetch]),
                   "ask_s": round(time.time() - t0, 1), "error": None}
            if with_triage:
                t1 = time.time()
                r = triage(ws, conn, it.query)
                lang = explain(ws, llm, Core(ws, conn=conn), it.query, r)
                row.update(triage_llm=lang["language"]["method"] == "llm",
                           triage_warnings=lang["language"]["warnings"], triage_s=round(time.time() - t1, 1))
        except Exception as e:
            row = {"id": it.item_id, "error": f"{type(e).__name__}: {e}"}
        finally:
            conn.close()
        rows.append(row)
        log(f"[{n}/{len(items)}] {it.item_id} {row.get('ask_s', '-')}s tools={row.get('tool_calls')} "
            f"gold={'Y' if row.get('cites_gold') else 'n'} {row.get('error') or ''}")
    return {"summary": summarize(rows), "items": rows}


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("error")]
    if not ok:
        return {"n": 0, "errors": len(rows)}
    calls = sum(r["tool_calls"] for r in ok)
    bad = sum(r["invalid_tool_calls"] for r in ok)
    avg = lambda k: round(sum(1 for r in ok if r.get(k)) / len(ok), 3)  # noqa: E731
    out = {
        "n": len(ok), "errors": len(rows) - len(ok),
        "tool_calls": calls, "tool_call_valid_rate": round(1 - bad / calls, 3) if calls else None,
        "answers_using_tools": avg("tool_calls"),
        "answers_with_citation": round(1 - avg("no_citation"), 3),
        "needed_citation_fix": avg("fixed"),
        "cites_gold_file": avg("cites_gold"), "names_gold_file": avg("names_gold"),
        "prefetch_has_gold": avg("prefetch_gold"),
        "ask_seconds_median": statistics.median(r["ask_s"] for r in ok),
    }
    tri = [r for r in ok if "triage_llm" in r]
    if tri:
        out["triage_json_ok"] = round(sum(r["triage_llm"] for r in tri) / len(tri), 3)
        out["triage_seconds_median"] = statistics.median(r["triage_s"] for r in tri)
    return out
