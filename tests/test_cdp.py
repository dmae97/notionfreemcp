import json
import subprocess
from unittest.mock import MagicMock

import pytest

from notionfreemcp import cdp


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://app.notion.com/", True),
        ("https://app.notion.com/p/1234", True),
        ("https://www.notion.so/workspace/Page-1234", True),
        ("https://www.notion.com/ko", False),
        ("https://www.notion.com/", False),
        ("https://app.notion.com/login", False),
        ("https://app.notion.com/login/verify", False),
        ("https://www.notion.so/signup", False),
        ("https://www.notion.so/product/ai", False),
        ("https://www.notion.so/pricing", False),
        ("https://www.notion.so/templates", False),
        ("https://www.notion.so/ko/home", False),
        ("about:blank", False),
        ("", False),
    ],
)
def test_is_app_url(url, expected):
    assert cdp._is_app_url(url) is expected


def test_chrome_config_rejects_invalid_scheme_and_launcher():
    with pytest.raises(cdp.NotionError, match="http"):
        cdp.ChromeConfig(cdp_url="ws://127.0.0.1:9222")
    with pytest.raises(cdp.NotionError, match="NOTION_CHROME_LAUNCHER"):
        cdp.ChromeConfig(launcher="invalid")  # type: ignore[arg-type]


def test_ensure_browser_refuses_non_loopback_auto_launch(monkeypatch):
    monkeypatch.setattr(cdp, "_cdp_reachable", lambda url, timeout=2.0: False)
    cfg = cdp.ChromeConfig(cdp_url="http://192.168.1.50:9222", auto_headless=True)
    with pytest.raises(cdp.NotionError, match="non-loopback"):
        cdp.ensure_browser(cfg)


def test_ensure_browser_skips_launch_when_reachable(monkeypatch):
    monkeypatch.setattr(cdp, "_cdp_reachable", lambda url, timeout=2.0: True)
    cfg = cdp.ChromeConfig(auto_headless=True)
    assert cdp.ensure_browser(cfg) is None


def test_build_native_chrome_args(tmp_path):
    profile = tmp_path / "chrome-profile"
    cfg = cdp.ChromeConfig(
        cdp_url="http://127.0.0.1:9333",
        auto_headless=True,
        user_data_dir=str(profile),
        chrome_bin="/usr/bin/google-chrome",
        launcher="native",
    )
    args = cdp._build_native_chrome_args(cfg)
    assert args[0] == "/usr/bin/google-chrome"
    assert "--headless=new" in args
    assert "--remote-debugging-port=9333" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert f"--user-data-dir={profile}" in args
    assert profile.is_dir()


def test_wsl_powershell_script_contains_headless_flags():
    cfg = cdp.ChromeConfig(
        cdp_url="http://127.0.0.1:9222",
        auto_headless=True,
        user_data_dir=r"%LOCALAPPDATA%\test-chrome-profile",
        launcher="wsl-windows",
    )
    script = cdp._build_wsl_powershell_script(cfg)
    assert "--headless=new" in script
    assert "--remote-debugging-port=9222" in script
    assert "ExpandEnvironmentVariables" in script
    assert "test-chrome-profile" in script
    assert "-WindowStyle Hidden" in script


def test_ensure_browser_wsl_decodes_non_utf8_stderr(monkeypatch):
    calls = {"reach": 0}

    def fake_reach(url, timeout=2.0):
        calls["reach"] += 1
        return False

    monkeypatch.setattr(cdp, "_cdp_reachable", fake_reach)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: MagicMock(returncode=1, stderr=b"bad cp949 \xc0\xaf error"),
    )
    cfg = cdp.ChromeConfig(auto_headless=True, launcher="wsl-windows")
    with pytest.raises(cdp.NotionError, match="bad cp949"):
        cdp.ensure_browser(cfg)


def test_parse_retry_after():
    assert cdp._parse_retry_after(None) is None
    assert cdp._parse_retry_after("") is None
    assert cdp._parse_retry_after("1.5") == 1.5
    assert cdp._parse_retry_after("999") == cdp._MAX_RETRY_AFTER
    assert cdp._parse_retry_after("-2") == 0.0
    assert cdp._parse_retry_after("not-a-date") is None


def test_api_failover_on_html_404(monkeypatch):
    tab = cdp.Tab(cdp.ChromeConfig(cdp_url="http://127.0.0.1:9222"))
    tab._current_host = "www.notion.so"
    responses = iter(
        [
            [404, None, "<!DOCTYPE html><html><title>Page not found</title></html>"],
            [200, None, json.dumps({"ok": True})],
        ]
    )
    monkeypatch.setattr(tab, "evaluate", lambda expr: next(responses))
    monkeypatch.setattr(
        tab,
        "_target",
        lambda exclude_hosts=None: {"webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/2"},
    )
    monkeypatch.setattr(tab, "_connect_ws", lambda ws_url: MagicMock())

    result = tab.api("getSpaces", {})
    assert result == {"ok": True}
    assert "www.notion.so" in tab._excluded_hosts


def test_api_retries_429_with_retry_after(monkeypatch):
    tab = cdp.Tab(cdp.ChromeConfig(cdp_url="http://127.0.0.1:9222"))
    responses = iter(
        [
            [429, "0.5", "rate limited"],
            [503, None, "upstream error"],
            [200, None, json.dumps({"done": 1})],
        ]
    )
    slept: list[float] = []
    monkeypatch.setattr(tab, "evaluate", lambda expr: next(responses))
    monkeypatch.setattr(cdp.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(cdp.random, "uniform", lambda a, b: 0.3)

    assert tab.api("search", {}) == {"done": 1}
    assert slept == [0.5, 0.3]


def test_target_prefers_app_notion_com_over_www_notion_so(monkeypatch):
    tab = cdp.Tab(cdp.ChromeConfig(cdp_url="http://127.0.0.1:9222"))
    monkeypatch.setattr(cdp, "ensure_browser", lambda cfg: None)
    monkeypatch.setattr(
        tab,
        "_list_tabs",
        lambda: [
            {"id": "1", "type": "page", "url": "https://www.notion.com/ko", "webSocketDebuggerUrl": "ws://m"},
            {"id": "2", "type": "page", "url": "https://www.notion.so/home", "webSocketDebuggerUrl": "ws://so"},
            {"id": "3", "type": "page", "url": "https://app.notion.com/p/abc", "webSocketDebuggerUrl": "ws://app"},
        ],
    )
    chosen = tab._target()
    assert chosen["id"] == "3"
    assert tab._current_host == "app.notion.com"
