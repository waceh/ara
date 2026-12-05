"""GuardedHttp: minimal JSON-over-HTTP client that passes every request through the egress guard."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

from .. import __version__
from .egress import EgressGuard


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


@dataclass
class GuardedHttp:
    guard: EgressGuard
    max_retries: int = 4
    max_wait_seconds: int = 60

    def get_json(self, url: str, *, headers: dict[str, str] | None = None, purpose: str,
                 source_id: str | None = None, timeout: int = 60):
        return self.get_json_with_headers(url, headers=headers, purpose=purpose, source_id=source_id,
                                          timeout=timeout)[0]

    def get_json_with_headers(self, url: str, *, headers: dict[str, str] | None = None, purpose: str,
                              source_id: str | None = None, timeout: int = 60):
        host = urlparse(url).hostname
        self.guard.check(host, purpose=purpose, method="GET", source_id=source_id)
        hdrs = {"Accept": "application/json", "User-Agent": f"ara/{__version__}"}
        hdrs.update(headers or {})
        delay = 1.0
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, headers=hdrs, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read()
                    return (json.loads(body.decode("utf-8")) if body else None), dict(resp.headers)
            except urllib.error.HTTPError as e:
                retry_after = e.headers.get("Retry-After")
                reset = e.headers.get("X-RateLimit-Reset")
                remaining = e.headers.get("X-RateLimit-Remaining")
                retryable = e.code in (429, 500, 502, 503, 504) or (e.code == 403 and remaining == "0")
                if not retryable or attempt == self.max_retries:
                    detail = e.read().decode("utf-8", "replace")[:300]
                    if e.code == 403 and remaining == "0":
                        detail = "rate limit exhausted; configure 'auth' for a higher limit. " + detail
                    raise HttpError(e.code, detail) from None
                wait = delay
                if retry_after and retry_after.isdigit():
                    wait = int(retry_after)
                elif reset and reset.isdigit():
                    wait = max(1, int(reset) - int(time.time()))
                if wait > self.max_wait_seconds:
                    raise HttpError(e.code, f"rate limited; retry after {wait}s") from None
                time.sleep(wait)
                delay *= 2
            except urllib.error.URLError as e:
                if attempt == self.max_retries:
                    raise HttpError(0, str(e.reason)) from None
                time.sleep(delay)
                delay *= 2
        raise HttpError(0, "unreachable")


_LINK_NEXT_RE = __import__("re").compile(r'<([^>]+)>;\s*rel="next"')


def next_link(headers: dict) -> str | None:
    """RFC 5988 Link header → URL of rel="next" (cursor pagination)."""
    for k, v in headers.items():
        if k.lower() == "link":
            m = _LINK_NEXT_RE.search(v)
            if m:
                return m.group(1)
    return None
