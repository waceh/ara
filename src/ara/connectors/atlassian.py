"""Shared bits of the Jira and Confluence connectors."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from urllib.parse import urlencode

from ..net.http import GuardedHttp
from ..secrets import resolve


def auth_headers(auth: str | None, user: str | None) -> dict[str, str]:
    """Cloud: Basic e-mail:API-token. Server/DC: Bearer personal access token."""
    h: dict[str, str] = {}
    token = resolve(auth) if auth else None
    if token:
        if user:
            h["Authorization"] = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()
        else:
            h["Authorization"] = f"Bearer {token}"
    return h


def parse_dt(value: str | None) -> datetime | None:
    """Atlassian timestamps: 2026-11-30T09:12:44.123+0900 / 2026-11-30T00:12:44.123Z"""
    if not value:
        return None
    v = value.replace("Z", "+00:00")
    if len(v) >= 5 and v[-5] in "+-" and v[-3] != ":":
        v = v[:-2] + ":" + v[-2:]
    try:
        return datetime.fromisoformat(v).astimezone(UTC)
    except ValueError:
        return None


class AtlassianClient:
    def __init__(self, http: GuardedHttp, base_url: str, auth: str | None, user: str | None, source_id: str):
        self.http, self.base, self.source_id = http, base_url.rstrip("/"), source_id
        self.headers = auth_headers(auth, user)

    def get(self, path: str, params: dict | None = None, purpose: str = "tickets_fetch"):
        url = path if path.startswith("http") else f"{self.base}{path}"
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        return self.http.get_json(url, headers=self.headers, purpose=purpose, source_id=self.source_id)
