"""Call Notion's web API (/api/v3) from inside a logged-in Chrome tab over CDP.

No token, no integration: requests run as `fetch()` in a notion.so tab, so they
carry the user's own session cookies, like chrome-devtools does.
"""

from __future__ import annotations

import itertools
import json
import os
import time
import urllib.request
from typing import Any

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

CDP_URL = os.environ.get("NOTION_CDP_URL", "http://127.0.0.1:9222").rstrip("/")
if not CDP_URL.startswith(("http://", "https://")):
    raise SystemExit(f"NOTION_CDP_URL must be http(s): {CDP_URL!r}")
NOTION_HOSTS = ("://www.notion.so", "://app.notion.com", "://www.notion.com")


class NotionError(RuntimeError):
    pass


def _json(path: str, method: str = "GET") -> Any:
    try:
        with urllib.request.urlopen(urllib.request.Request(CDP_URL + path, method=method), timeout=5) as r:
            return json.load(r)
    except OSError as e:
        raise NotionError(
            f"Chrome DevTools not reachable at {CDP_URL} ({e}). Start Chrome with "
            "--remote-debugging-port=9222 (or set NOTION_CDP_URL) and log into notion.so."
        ) from e


class Tab:
    def __init__(self) -> None:
        self._ws: Any = None
        self._ids = itertools.count(1)

    def _target(self) -> dict[str, Any]:
        for t in _json("/json/list"):
            if t["type"] == "page" and any(h in t["url"] for h in NOTION_HOSTS):
                return t
        t = _json("/json/new?https://www.notion.so/", method="PUT")
        time.sleep(4)  # let the app load before the first same-origin fetch
        return t

    def _send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._ws is None:
            self._ws = connect(self._target()["webSocketDebuggerUrl"], max_size=None, open_timeout=10)
        mid = next(self._ids)
        self._ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self._ws.recv(timeout=60))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise NotionError(f"CDP {method}: {msg['error']}")
                return msg["result"]

    def evaluate(self, expression: str) -> Any:
        params = {"expression": expression, "awaitPromise": True, "returnByValue": True}
        try:
            res = self._send("Runtime.evaluate", params)
        except (WebSocketException, OSError, TimeoutError):
            self._ws = None  # tab closed or navigated: reconnect once
            res = self._send("Runtime.evaluate", params)
        if "exceptionDetails" in res:
            raise NotionError(f"page script failed: {res['exceptionDetails'].get('text')}")
        return res["result"].get("value")

    def api(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        js = (
            f'fetch("/api/v3/{endpoint}",{{method:"POST",credentials:"include",'
            f'headers:{{"content-type":"application/json"}},body:{json.dumps(json.dumps(body))}}})'
            ".then(async r=>[r.status, await r.text()])"
        )
        status, text = self.evaluate(js)
        for attempt in range(2):
            if status != 429 and status < 500:
                break
            time.sleep(2**attempt)
            status, text = self.evaluate(js)
        if status == 401:
            raise NotionError("Notion session is logged out. Log into notion.so in the debugged Chrome, then retry.")
        if status != 200:
            raise NotionError(f"/api/v3/{endpoint} -> {status}: {text[:300]}")
        try:
            return json.loads(text) if text else {}
        except ValueError as e:
            raise NotionError(f"/api/v3/{endpoint}: non-JSON response {text[:200]!r}") from e


def unwrap(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """recordMap entries are {value:{value:rec, role}} (new) or {value:rec, role} (old).

    Returns None for records the user cannot see ({value:{role:"none"}}).
    """
    v = (entry or {}).get("value")
    if isinstance(v, dict) and "role" in v and "value" in v:
        v = v["value"]
    return v if isinstance(v, dict) and "id" in v else None
