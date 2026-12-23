"""Call Notion's web API (/api/v3) from inside a logged-in Chrome tab over CDP.

No token, no integration: requests run as `fetch()` in a Notion app tab, so they
carry the user's own session cookies, like chrome-devtools does.
"""

from __future__ import annotations

import base64
import email.utils
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

CDP_URL = os.environ.get("NOTION_CDP_URL", "http://127.0.0.1:9222").rstrip("/")
if not CDP_URL.startswith(("http://", "https://")):
    raise SystemExit(f"NOTION_CDP_URL must be http(s): {CDP_URL!r}")

NOTION_APP_HOSTS = ("https://app.notion.com", "https://www.notion.so")
_APP_HOSTNAMES = frozenset({"app.notion.com", "www.notion.so"})
_NON_APP_PATH_PREFIXES = ("/login", "/signup", "/ko", "/product", "/pricing", "/templates")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DETACHED_CONTEXT_MARKERS = ("Cannot find context", "Execution context was destroyed")
_WSL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_MAX_RETRY_AFTER = 30.0
_MAX_RETRIES = 3

LauncherKind = Literal["auto", "native", "wsl-windows"]


class NotionError(RuntimeError):
    pass


def _is_env_true(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _parse_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as e:
        raise NotionError(f"{name} must be a positive number: {raw!r}") from e
    if value <= 0:
        raise NotionError(f"{name} must be a positive number: {raw!r}")
    return value


@dataclass(frozen=True)
class ChromeConfig:
    """Connection and optional headless-bootstrap settings for CDP."""

    cdp_url: str = CDP_URL
    auto_headless: bool = False
    user_data_dir: str | None = None
    chrome_bin: str | None = None
    launcher: LauncherKind = "auto"
    ready_timeout: float = 15.0

    def __post_init__(self) -> None:
        normalized = self.cdp_url.rstrip("/")
        parsed = urllib.parse.urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise NotionError(f"NOTION_CDP_URL must be http(s): {self.cdp_url!r}")
        if self.launcher not in {"auto", "native", "wsl-windows"}:
            raise NotionError(f"NOTION_CHROME_LAUNCHER must be auto, native, or wsl-windows: {self.launcher!r}")
        if self.ready_timeout <= 0:
            raise NotionError(f"ready_timeout must be positive: {self.ready_timeout!r}")
        object.__setattr__(self, "cdp_url", normalized)

    @classmethod
    def from_env(cls) -> ChromeConfig:
        raw_launcher = os.environ.get("NOTION_CHROME_LAUNCHER", "auto").strip().lower() or "auto"
        launcher: LauncherKind = raw_launcher  # type: ignore[assignment]
        return cls(
            cdp_url=os.environ.get("NOTION_CDP_URL", CDP_URL).rstrip("/"),
            auto_headless=_is_env_true("NOTION_AUTO_HEADLESS"),
            user_data_dir=os.environ.get("NOTION_CHROME_USER_DATA_DIR") or None,
            chrome_bin=os.environ.get("NOTION_CHROME_BIN") or None,
            launcher=launcher,
            ready_timeout=_parse_float_env("NOTION_TAB_READY_TIMEOUT", 15.0),
        )


def _is_app_url(url: str) -> bool:
    """Return True only for Notion app origins on non-marketing, non-auth paths."""
    if not url:
        return False
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in _APP_HOSTNAMES:
        return False
    path = parsed.path or "/"
    return not any(path == p or path.startswith(p + "/") for p in _NON_APP_PATH_PREFIXES)


def _host_of(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def _is_loopback_url(cdp_url: str) -> bool:
    host = _host_of(cdp_url)
    return host in _LOOPBACK_HOSTS


def _port_of(cdp_url: str) -> int:
    parsed = urllib.parse.urlparse(cdp_url)
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme == "https" else 80


def _is_wsl() -> bool:
    if os.name != "posix":
        return False
    try:
        with open("/proc/version", encoding="utf-8", errors="ignore") as f:
            return "microsoft" in f.read().lower() or "wsl" in f.read().lower()
    except OSError:
        return False


def _looks_like_windows_path(path: str | None) -> bool:
    if not path:
        return False
    if path.startswith("%") and "%" in path[1:]:
        return True
    return len(path) >= 3 and path[1] == ":" and path[2] in {"\\", "/"}


def _resolve_launcher(config: ChromeConfig) -> Literal["native", "wsl-windows"]:
    if config.launcher == "wsl-windows":
        return "wsl-windows"
    if config.launcher == "native":
        return "native"
    if _is_wsl() and _looks_like_windows_path(config.user_data_dir):
        return "wsl-windows"
    return "native"


def _find_native_chrome(config: ChromeConfig) -> str:
    if config.chrome_bin:
        return config.chrome_bin
    for candidate in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(candidate)
        if found:
            return found
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if os.path.exists(mac_chrome):
        return mac_chrome
    raise NotionError(
        "No Chrome/Chromium binary found for headless auto-launch. "
        "Set NOTION_CHROME_BIN or start Chrome with --remote-debugging-port=9222."
    )


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _build_wsl_powershell_script(config: ChromeConfig) -> str:
    port = _port_of(config.cdp_url)
    raw_dir = config.user_data_dir or r"%LOCALAPPDATA%\notionfreemcp-chrome"
    chrome_override = _ps_single_quote(config.chrome_bin) if config.chrome_bin else "$null"
    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"$dir = [Environment]::ExpandEnvironmentVariables({_ps_single_quote(raw_dir)})",
            "if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }",
            f"$chrome = {chrome_override}",
            "if (-not $chrome) {",
            "  $candidates = @(",
            "    (Join-Path $env:ProgramFiles 'Google\\Chrome\\Application\\chrome.exe'),",
            "    (Join-Path ${env:ProgramFiles(x86)} 'Google\\Chrome\\Application\\chrome.exe'),",
            "    (Join-Path $env:LOCALAPPDATA 'Google\\Chrome\\Application\\chrome.exe')",
            "  )",
            "  $chrome = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1",
            "}",
            "if (-not $chrome) { throw 'Windows Chrome executable not found.' }",
            "$args = @(",
            "  '--headless=new',",
            f"  '--remote-debugging-port={port}',",
            "  '--remote-debugging-address=127.0.0.1',",
            '  "--user-data-dir=`"$dir`"",',
            "  '--no-first-run',",
            "  '--no-default-browser-check',",
            "  '--hide-crash-restore-bubble',",
            "  'about:blank'",
            ")",
            "Start-Process -FilePath $chrome -ArgumentList $args -WindowStyle Hidden | Out-Null",
        ]
    )


def _build_native_chrome_args(config: ChromeConfig) -> list[str]:
    chrome_bin = _find_native_chrome(config)
    port = _port_of(config.cdp_url)
    user_data_dir = config.user_data_dir or os.path.expanduser("~/.notionfreemcp-chrome")
    os.makedirs(user_data_dir, exist_ok=True)
    return [
        chrome_bin,
        "--headless=new",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "about:blank",
    ]


def _json(path: str, method: str = "GET", *, base_url: str | None = None, timeout: float = 5.0) -> Any:
    url = (base_url or CDP_URL).rstrip("/") + path
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=timeout) as r:
            return json.load(r)
    except OSError as e:
        target = (base_url or CDP_URL).rstrip("/")
        raise NotionError(
            f"Chrome DevTools not reachable at {target} ({e}). Start Chrome with "
            "--remote-debugging-port=9222 (or set NOTION_CDP_URL) and log into app.notion.com."
        ) from e


def _cdp_reachable(cdp_url: str, timeout: float = 2.0) -> bool:
    try:
        _json("/json/version", base_url=cdp_url, timeout=timeout)
        return True
    except NotionError:
        return False


def ensure_browser(config: ChromeConfig) -> subprocess.Popen[bytes] | None:
    """Ensure a CDP browser is reachable, optionally launching headless Chrome on loopback."""
    if _cdp_reachable(config.cdp_url, timeout=2.0):
        return None
    if not config.auto_headless:
        # Trigger the standard actionable error message.
        _json("/json/version", base_url=config.cdp_url, timeout=2.0)
        return None
    if not _is_loopback_url(config.cdp_url):
        raise NotionError(f"Refusing headless auto-launch for non-loopback CDP URL: {config.cdp_url!r}")

    launcher = _resolve_launcher(config)
    proc: subprocess.Popen[bytes] | None = None
    if launcher == "wsl-windows":
        script = _build_wsl_powershell_script(config)
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        res = subprocess.run(
            [_WSL_POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=20,
            check=False,
        )
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()[:300]
            raise NotionError(f"Failed to launch headless Windows Chrome: {err or f'exit {res.returncode}'}")
    else:
        cmd = _build_native_chrome_args(config)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as e:
            raise NotionError(f"Failed to launch headless Chrome ({cmd[0]}): {e}") from e

    deadline = time.monotonic() + config.ready_timeout
    while time.monotonic() < deadline:
        if _cdp_reachable(config.cdp_url, timeout=1.5):
            return proc
        time.sleep(0.25)
    raise NotionError(f"Headless Chrome did not expose CDP at {config.cdp_url} within {config.ready_timeout:.1f}s.")


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse HTTP Retry-After header (delta seconds or HTTP date) clamped to [0, _MAX_RETRY_AFTER]."""
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        delay = float(raw)
        return max(0.0, min(delay, _MAX_RETRY_AFTER))
    except ValueError:
        pass
    try:
        target_dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if target_dt is None:
        return None
    delay = target_dt.timestamp() - time.time()
    return max(0.0, min(delay, _MAX_RETRY_AFTER))


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    parsed = _parse_retry_after(retry_after)
    if parsed is not None:
        return parsed
    return random.uniform(0.25, min(8.0, float(2**attempt)))


def _is_html_404(status: int, text: str) -> bool:
    if status != 404:
        return False
    lead = text.lstrip()[:64].lower()
    return lead.startswith(("<!doctype", "<html"))


def _is_detached_context_error(exc: Exception) -> bool:
    if isinstance(exc, (WebSocketException, OSError, TimeoutError)):
        return True
    msg = str(exc)
    return any(marker in msg for marker in _DETACHED_CONTEXT_MARKERS)


class Tab:
    def __init__(self, config: ChromeConfig | None = None) -> None:
        self.config: ChromeConfig = config or ChromeConfig.from_env()
        self._ws: Any = None
        self._ws_url: str | None = None
        self._current_host: str | None = None
        self._ids = itertools.count(1)
        self._excluded_hosts: set[str] = set()

    def close(self, *, clear_host: bool = True) -> None:
        ws = self._ws
        self._ws = None
        self._ws_url = None
        if clear_host:
            self._current_host = None
        if ws is not None:
            with suppress(WebSocketException, OSError):
                ws.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _connect_ws(self, ws_url: str) -> Any:
        if self._ws is not None and self._ws_url == ws_url:
            return self._ws
        self.close(clear_host=False)
        self._ws = connect(ws_url, max_size=None, open_timeout=10)
        self._ws_url = ws_url
        return self._ws

    def _send_on_ws(self, ws: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
        mid = next(self._ids)
        ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(ws.recv(timeout=60))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise NotionError(f"CDP {method}: {msg['error']}")
                return msg["result"]

    def _preferred_app_origins(self, pages: list[dict[str, Any]]) -> list[str]:
        """Inspect cookie presence (never values) to order app.notion.com vs www.notion.so."""
        default_order = [origin + "/" for origin in NOTION_APP_HOSTS]
        page = next((t for t in pages if t.get("webSocketDebuggerUrl")), None)
        if not page:
            return default_order
        try:
            with connect(page["webSocketDebuggerUrl"], max_size=None, open_timeout=5) as ws:
                res = self._send_on_ws(ws, "Storage.getCookies", {})
        except (WebSocketException, OSError, TimeoutError, NotionError, ValueError):
            return default_order
        cookies = res.get("cookies") or []
        has_app_token = any(
            c.get("name") == "token_v2" and "app.notion.com" in (c.get("domain") or "") for c in cookies
        )
        has_so_token = any(c.get("name") == "token_v2" and "notion.so" in (c.get("domain") or "") for c in cookies)
        if has_so_token and not has_app_token:
            return ["https://www.notion.so/", "https://app.notion.com/"]
        return default_order

    def _list_tabs(self) -> list[dict[str, Any]]:
        return _json("/json/list", base_url=self.config.cdp_url)

    def _wait_tab_ready(self, tab_id: str, ws_url: str) -> str:
        """Poll tab document readiness and return the final URL."""
        deadline = time.monotonic() + self.config.ready_timeout
        ws = self._connect_ws(ws_url)
        last_url = ""
        while time.monotonic() < deadline:
            try:
                res = self._send_on_ws(
                    ws,
                    "Runtime.evaluate",
                    {
                        "expression": "[document.readyState, location.href]",
                        "awaitPromise": False,
                        "returnByValue": True,
                    },
                )
                val = res.get("result", {}).get("value")
                if isinstance(val, list) and len(val) == 2:
                    ready_state, last_url = val[0], str(val[1] or "")
                    if ready_state == "complete" and last_url and last_url != "about:blank":
                        if _is_app_url(last_url):
                            return last_url
                        host = _host_of(last_url)
                        if host and host not in _APP_HOSTNAMES:
                            return last_url
                        if not _is_app_url(last_url):
                            return last_url
            except (WebSocketException, OSError, TimeoutError):
                ws = self._connect_ws(ws_url)
            except NotionError:
                pass
            time.sleep(0.25)
        if not last_url:
            for t in self._list_tabs():
                if t.get("id") == tab_id:
                    return str(t.get("url") or "")
        return last_url

    def _target(self, exclude_hosts: set[str] | None = None) -> dict[str, Any]:
        ensure_browser(self.config)
        excluded = set(self._excluded_hosts)
        if exclude_hosts:
            excluded |= exclude_hosts
        tabs = self._list_tabs()
        pages = [t for t in tabs if t.get("type") == "page"]

        preferred_hosts = ("app.notion.com", "www.notion.so")
        for host in preferred_hosts:
            if host in excluded:
                continue
            for t in pages:
                url = str(t.get("url") or "")
                if _is_app_url(url) and _host_of(url) == host:
                    self._current_host = host
                    return t

        origins = self._preferred_app_origins(pages)
        last_redirect: str | None = None
        for origin in origins:
            origin_host = _host_of(origin)
            if origin_host in excluded:
                continue
            created = _json(f"/json/new?{origin}", method="PUT", base_url=self.config.cdp_url)
            final_url = self._wait_tab_ready(created["id"], created["webSocketDebuggerUrl"])
            if _is_app_url(final_url):
                self._current_host = _host_of(final_url)
                return created
            last_redirect = final_url
            self.close()
            excluded.add(origin_host)

        if last_redirect:
            raise NotionError(
                f"Notion session redirected away from the app ({last_redirect}). "
                "Log into app.notion.com in the debugged Chrome profile, then retry."
            )
        raise NotionError("No available Notion app origin (all candidate hosts were rejected).")

    def _send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._ws is None:
            target = self._target()
            self._connect_ws(target["webSocketDebuggerUrl"])
        return self._send_on_ws(self._ws, method, params)

    def evaluate(self, expression: str) -> Any:
        params = {"expression": expression, "awaitPromise": True, "returnByValue": True}
        try:
            res = self._send("Runtime.evaluate", params)
        except Exception as exc:
            if not _is_detached_context_error(exc):
                raise
            self.close()
            res = self._send("Runtime.evaluate", params)
        if "exceptionDetails" in res:
            text = res["exceptionDetails"].get("text")
            if text and any(marker in text for marker in _DETACHED_CONTEXT_MARKERS):
                self.close()
                res = self._send("Runtime.evaluate", params)
                if "exceptionDetails" not in res:
                    return res["result"].get("value")
                text = res["exceptionDetails"].get("text")
            raise NotionError(f"page script failed: {text}")
        return res["result"].get("value")

    def _fetch_raw(self, endpoint: str, body: dict[str, Any]) -> tuple[int, str | None, str]:
        js = (
            f'fetch("/api/v3/{endpoint}",{{method:"POST",credentials:"include",'
            f'headers:{{"content-type":"application/json"}},body:{json.dumps(json.dumps(body))}}})'
            '.then(async r=>[r.status, r.headers.get("retry-after"), await r.text()])'
        )
        raw = self.evaluate(js)
        status, retry_after, text = raw[0], raw[1], raw[2]
        return int(status), retry_after, str(text or "")

    def api(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        status, retry_after, text = self._fetch_raw(endpoint, body)
        host_failed_over = False
        if _is_html_404(status, text) and not host_failed_over:
            host_failed_over = True
            failed_host = self._current_host
            if failed_host:
                self._excluded_hosts.add(failed_host)
            self.close()
            target = self._target()
            self._connect_ws(target["webSocketDebuggerUrl"])
            status, retry_after, text = self._fetch_raw(endpoint, body)

        for attempt in range(_MAX_RETRIES):
            if status != 429 and status < 500:
                break
            time.sleep(_retry_delay(attempt, retry_after))
            status, retry_after, text = self._fetch_raw(endpoint, body)

        if status == 401:
            raise NotionError(
                "Notion session is logged out. Log into app.notion.com in the debugged Chrome, then retry."
            )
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
