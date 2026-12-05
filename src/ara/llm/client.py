"""Local LLM client (P0 §12.1): OpenAI-compatible /v1/chat/completions only.

- The endpoint host must be one of `egress.llm_hosts` — a remote API is refused before any
  connection (accidental use of a hosted model would send source code out).
- `chat(..., response_schema=Model)` asks for JSON, validates it with pydantic and makes one
  correction request on failure; the caller falls back to rule-based output if it still fails.
- Tool calls use the OpenAI `tools` format. Calls whose arguments are not valid JSON are counted
  (`invalid_tool_calls`) — small local models do this, and P5 measures the rate.
- Every call is recorded in state.llm_calls (no prompt text, only counts and timing).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from ..config.models import LLMConfig
from ..net.egress import EgressGuard
from ..util import iso, utcnow


class LLMError(Exception):
    pass


class LLMUnavailable(LLMError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict | None          # None = arguments were not valid JSON
    raw_arguments: str = ""


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict = field(default_factory=dict)
    parsed: BaseModel | None = None
    raw: dict = field(default_factory=dict)

    def assistant_message(self) -> dict:
        msg: dict = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.name, "arguments": c.raw_arguments or "{}"}}
                                 for c in self.tool_calls]
        return msg


_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


def strip_thinking(text: str) -> str:
    """Reasoning models (Qwen3 …) may emit <think>…</think> before the answer."""
    text = _THINK_RE.sub("", text or "")
    if "<think>" in text:                      # unterminated: drop everything up to it
        text = text.split("<think>", 1)[0]
    return text.strip()


def extract_json(text: str):
    text = strip_thinking(text)
    m = re.search(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", text, re.S)
    if m:
        text = m.group(1)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no JSON object in output")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj


def check_endpoint(endpoint: str, guard: EgressGuard) -> str:
    host = (urlparse(endpoint).hostname or "").lower()
    if host not in {h.lower() for h in guard.config.llm_hosts}:
        raise LLMError(f"LLM endpoint host '{host}' is not in egress.llm_hosts — refusing to send prompts "
                       f"(which contain source code) to it")
    guard.check(host, purpose="llm", method="POST")
    return host


class LLMClient:
    def __init__(self, config: LLMConfig, guard: EgressGuard, state=None):
        self.cfg = config
        self.guard = guard
        self.state = state
        self.base = config.endpoint.rstrip("/")
        check_endpoint(self.base, guard)
        self._proc: subprocess.Popen | None = None

    # ------------------------------------------------------------------ lifecycle

    def healthy(self) -> bool:
        try:
            r = httpx.get(f"{self.base}/models", timeout=3)
            return r.status_code < 500
        except httpx.HTTPError:
            return False

    def start_command(self) -> list[str] | None:
        port = str(urlparse(self.base).port or 8080)
        if self.cfg.backend == "mlx" and shutil.which("mlx_lm.server"):
            return ["mlx_lm.server", "--model", self.cfg.model, "--host", "127.0.0.1", "--port", port,
                    *self.cfg.server_args]
        if self.cfg.backend == "llamacpp" and shutil.which("llama-server"):
            return ["llama-server", "-m", self.cfg.model, "--host", "127.0.0.1", "--port", port, "--jinja",
                    "-c", str(self.cfg.context_tokens), *self.cfg.server_args]
        return None

    def ensure_running(self, wait_seconds: int = 180) -> None:
        if self.healthy():
            return
        cmd = self.start_command() if self.cfg.autostart else None
        if not cmd:
            raise LLMUnavailable(f"no LLM server at {self.base} (start one, e.g. `mlx_lm.server --model …`, "
                                 f"or set llm.endpoint in ~/.ara/config.yaml)")
        # HF_HUB_OFFLINE: the server must not download anything on its own
        env = {**__import__("os").environ, "HF_HUB_OFFLINE": "1"}
        # detached on purpose: later commands reuse the loaded model; `ara llm stop` ends it
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                      start_new_session=True)
        pid_file().write_text(f"{self._proc.pid}\n{' '.join(cmd)}\n")
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self.healthy():
                return
            if self._proc.poll() is not None:
                raise LLMUnavailable(f"LLM server exited ({' '.join(cmd)})")
            time.sleep(1)
        raise LLMUnavailable(f"LLM server did not become ready in {wait_seconds}s")

    # ------------------------------------------------------------------ chat

    def _record(self, purpose: str, ok: bool, ms: int, usage: dict, n_tools=0, n_bad=0, error=None) -> None:
        if self.state is None:
            return
        try:
            self.state.execute(
                "INSERT INTO llm_calls(at, purpose, model, ok, tool_calls, invalid_tool_calls, prompt_tokens,"
                " completion_tokens, ms, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (iso(utcnow()), purpose, self.cfg.model, int(ok), n_tools, n_bad, usage.get("prompt_tokens"),
                 usage.get("completion_tokens"), ms, (error or "")[:300] or None))
        except Exception:
            pass

    def raw_chat(self, payload: dict, purpose: str = "chat") -> dict:
        payload = {"model": self.cfg.model, **payload}
        t0 = time.time()
        try:
            r = httpx.post(f"{self.base}/chat/completions", json=payload, timeout=self.cfg.request_timeout_seconds)
        except httpx.HTTPError as e:
            self._record(purpose, False, int((time.time() - t0) * 1000), {}, error=str(e))
            raise LLMUnavailable(f"LLM server unreachable at {self.base}: {e}") from None
        if r.status_code >= 400:
            self._record(purpose, False, int((time.time() - t0) * 1000), {}, error=r.text)
            raise LLMError(f"LLM HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None,
             response_schema: type[BaseModel] | None = None, max_tokens: int = 2048,
             temperature: float = 0.1, purpose: str = "chat") -> ChatResult:
        payload: dict = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        if tools:
            payload["tools"] = tools
        t0 = time.time()
        data = self.raw_chat(payload, purpose)
        res = self._parse(data)
        n_bad = sum(1 for c in res.tool_calls if c.arguments is None)
        self._record(purpose, True, int((time.time() - t0) * 1000), res.usage, len(res.tool_calls), n_bad)
        if response_schema is None:
            return res
        try:
            res.parsed = response_schema.model_validate(extract_json(res.content))
            return res
        except (ValueError, ValidationError) as e:
            err = str(e)[:800]
        retry = [*messages, {"role": "assistant", "content": res.content},
                 {"role": "user", "content": "출력이 요구한 JSON 스키마에 맞지 않습니다. 오류:\n" + err
                  + "\n설명 없이 JSON 객체 하나만 다시 출력하세요."}]
        data = self.raw_chat({"messages": retry, "max_tokens": max_tokens, "temperature": 0.0}, purpose + ":retry")
        res = self._parse(data)
        try:
            res.parsed = response_schema.model_validate(extract_json(res.content))
        except (ValueError, ValidationError) as e:
            raise LLMError(f"LLM output does not match {response_schema.__name__}: {str(e)[:300]}") from None
        return res

    @staticmethod
    def _parse(data: dict) -> ChatResult:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(args, dict):
                    args = None
            except json.JSONDecodeError:
                args = None
            calls.append(ToolCall(tc.get("id") or f"call_{i}", fn.get("name", ""), args,
                                  raw if isinstance(raw, str) else json.dumps(raw)))
        return ChatResult(content=strip_thinking(msg.get("content") or ""), tool_calls=calls,
                          finish_reason=choice.get("finish_reason"), usage=data.get("usage") or {}, raw=data)


def pid_file():
    from ..paths import ara_home
    return ara_home() / "llm-server.pid"


def stop_server() -> int | None:
    """Stop a server that ARA autostarted (never touches servers started by the user)."""
    import os
    import signal

    p = pid_file()
    if not p.exists():
        return None
    pid = int(p.read_text().split()[0])
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid = None
    p.unlink(missing_ok=True)
    return pid


def client_for(ws) -> LLMClient:
    return LLMClient(ws.global_config.llm, ws.guard, ws.state)
