import datetime as dt
import json
import os
import subprocess
from pathlib import Path

import pytest

from notionfreemcp import cli, journal, server

SID = "11111111-1111-4111-8111-111111111111"
UID = "22222222-2222-4222-8222-222222222222"
WRAPPER_PAGE = "10000000-0000-4000-8000-000000000000"
DB_BLOCK = "20000000-0000-4000-8000-000000000000"
COL_ID = "30000000-0000-4000-8000-000000000000"
V_MAIN = "40000000-0000-4000-8000-000000000000"
V_AUTO = "50000000-0000-4000-8000-000000000000"


def _git(repo: Path, *args: str, env_extra: dict[str, str] | None = None) -> str:
    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Dev",
            "GIT_AUTHOR_EMAIL": "dev@example.com",
            "GIT_COMMITTER_NAME": "Dev",
            "GIT_COMMITTER_EMAIL": "dev@example.com",
        }
    )
    if env_extra:
        env.update(env_extra)
    res = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
    return res.stdout.strip()


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "remote", "add", "origin", "git@github.com:example/demo-repo.git")

    old_file = repo / "old.py"
    old_file.write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "old.py")
    _git(
        repo,
        "commit",
        "-m",
        "feat: old commit",
        env_extra={"GIT_AUTHOR_DATE": "2026-01-01T10:00:00+09:00", "GIT_COMMITTER_DATE": "2026-01-01T10:00:00+09:00"},
    )

    today = dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    (repo / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("def test_run():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "app.py", "tests/test_app.py")
    _git(
        repo,
        "commit",
        "-m",
        "feat: add core runner and test",
        env_extra={"GIT_AUTHOR_DATE": f"{today}T09:15:00+09:00", "GIT_COMMITTER_DATE": f"{today}T09:15:00+09:00"},
    )

    (repo / "README.md").write_text("# Demo\nUsage guide.\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(
        repo,
        "commit",
        "-m",
        "docs: add README usage",
        env_extra={"GIT_AUTHOR_DATE": f"{today}T11:30:00+09:00", "GIT_COMMITTER_DATE": f"{today}T11:30:00+09:00"},
    )
    return repo


class FakeJournalTab:
    def __init__(self) -> None:
        meta = {"alive": True, "space_id": SID}
        self.db: dict[tuple[str, str], dict] = {
            ("block", WRAPPER_PAGE): {
                "id": WRAPPER_PAGE,
                "type": "page",
                "parent_id": "root",
                "parent_table": "space",
                "content": [DB_BLOCK],
                "properties": {"title": [["Journal Page"]]},
                **meta,
            },
            ("block", DB_BLOCK): {
                "id": DB_BLOCK,
                "type": "collection_view",
                "collection_id": COL_ID,
                "view_ids": [V_MAIN, V_AUTO],
                "parent_id": WRAPPER_PAGE,
                "parent_table": "block",
                **meta,
            },
            ("collection_view", V_MAIN): {"id": V_MAIN, "name": "Manual", "type": "table", **meta},
            ("collection_view", V_AUTO): {"id": V_AUTO, "name": "Auto", "type": "table", **meta},
            ("collection", COL_ID): {
                "id": COL_ID,
                "parent_id": DB_BLOCK,
                "name": [["Journal"]],
                **meta,
                "schema": {
                    "title": {"name": "제목", "type": "title"},
                    "dt": {"name": "날짜", "type": "date"},
                    "sm": {"name": "내용", "type": "text"},
                    "cm": {"name": "커밋 수", "type": "number"},
                    "ur": {"name": "증빙", "type": "url"},
                    "ps": {"name": "사람", "type": "person"},
                    "sr": {
                        "name": "출처",
                        "type": "select",
                        "options": [
                            {"id": "o1", "value": "폼"},
                            {"id": "o2", "value": "GitHub"},
                            {"id": "o3", "value": "자동"},
                        ],
                    },
                    "rl": {
                        "name": "직무",
                        "type": "select",
                        "options": [{"id": "r1", "value": "개발"}],
                    },
                },
            },
        }

    def api(self, endpoint: str, body: dict) -> dict:
        if endpoint == "loadUserContent":
            return {"recordMap": {"notion_user": {UID: {}}}}
        if endpoint == "syncRecordValuesMain":
            rm: dict = {}
            for req in body["requests"]:
                p = req["pointer"]
                rec = self.db.get((p["table"], p["id"]))
                rm.setdefault(p["table"], {})[p["id"]] = {
                    "value": {"value": rec, "role": "editor"} if rec else {"role": "none"}
                }
            return {"recordMap": rm}
        if endpoint.startswith("queryCollection"):
            vid = body["collectionView"]["id"]
            if vid == V_MAIN:
                return {"result": {"reducerResults": {"collection_group_results": {"blockIds": []}}}, "recordMap": {}}
            row_ids = [
                rid
                for (tbl, rid), rec in self.db.items()
                if tbl == "block" and rec.get("parent_id") == COL_ID and rec.get("alive") is not False
            ]
            return {"result": {"reducerResults": {"collection_group_results": {"blockIds": row_ids}}}, "recordMap": {}}
        if endpoint == "saveTransactionsFanout":
            for o in body["transactions"][0]["operations"]:
                self._apply(o)
            return {}
        raise AssertionError(endpoint)

    def _apply(self, o: dict) -> None:
        key = (o["pointer"]["table"], o["pointer"]["id"])
        cmd, args, path = o["command"], o["args"], o["path"]
        if cmd in ("updateBlockPropertyValue", "updateCollectionPropertySchema"):
            cmd, args = args["primitiveOp"]["command"], args["primitiveOp"]["args"]
        if not path and cmd == "set":
            self.db[key] = dict(args)
            return
        node = self.db[key]
        if not path and cmd == "update":
            node.update(args)
            return
        for part in path[:-1]:
            node = node.setdefault(part, {})
        last = path[-1]
        if cmd == "set":
            node[last] = args
        elif cmd == "listAfter":
            lst = node.setdefault(last, [])
            if "after" in args and args["after"] in lst:
                lst.insert(lst.index(args["after"]) + 1, args["id"])
            else:
                lst.append(args["id"])
        elif cmd == "listBefore":
            lst = node.setdefault(last, [])
            if "before" in args and args["before"] in lst:
                lst.insert(lst.index(args["before"]), args["id"])
            else:
                lst.insert(0, args["id"])
        elif cmd == "listRemove":
            node[last].remove(args["id"])
        elif cmd == "keyedObjectListAfter":
            node.setdefault(last, []).append(args["value"])
        else:
            raise AssertionError(cmd)


def test_collect_git_activity_filters_today_and_normalizes_remote(sample_repo: Path):
    today = dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    activity = journal.collect_git_activity(sample_repo, date=today)
    assert activity.repo_name == "demo-repo"
    assert activity.branch == "main"
    assert activity.remote_url == "https://github.com/example/demo-repo"
    assert len(activity.commits) == 2
    assert activity.files_touched == 3
    assert activity.total_added == 6
    assert set(activity.area_stats.keys()) == {"core", "tests", "docs"}


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_render_report_passes_antislop_gate(sample_repo: Path, lang: str):
    activity = journal.collect_git_activity(sample_repo)
    cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang=lang,  # type: ignore[arg-type]
        role="개발",
        author="tester",
        min_antislop_score=40,
    )
    report = journal.render_journal_report(activity, cfg)
    assert report.antislop_score.passed
    assert report.antislop_score.total >= 40
    assert report.antislop_score.high_count == 0
    assert "| " in report.markdown


def test_publish_journal_discovers_inline_db_and_is_idempotent(sample_repo: Path):
    tab = FakeJournalTab()
    notion = server.Notion(tab)
    cfg = journal.JournalConfig(target_id=WRAPPER_PAGE, lang="ko", source="GitHub", role="개발", min_antislop_score=40)

    first = journal.publish_journal(notion, sample_repo, cfg)
    assert first["action"] == "created"
    assert first["target_kind"] == "database"
    assert first["database_id"] == DB_BLOCK
    assert first["commit_count"] == 2
    assert first["properties"]["출처"] == "GitHub"
    assert first["properties"]["직무"] == "개발"
    assert first["properties"]["증빙"].startswith("https://github.com/example/demo-repo/compare/")
    assert first["properties"]["사람"] == [UID]

    second = journal.publish_journal(notion, sample_repo, cfg)
    assert second["action"] == "updated"
    assert second["page_id"] == first["page_id"]
    assert second["diff"]["deleted"] == 0
    assert second["diff"]["inserted"] == 0

    rows = [
        rid
        for (tbl, rid), rec in tab.db.items()
        if tbl == "block" and rec.get("parent_id") == COL_ID and rec.get("alive") is not False
    ]
    assert len(rows) == 1


def test_hook_install_status_preserves_existing_and_uninstall(sample_repo: Path, capsys):
    hook_path = sample_repo / ".git" / "hooks" / "pre-push"
    hook_path.write_text("#!/bin/sh\necho custom-hook\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        cli.main(
            [
                "hook",
                "install",
                "--repo",
                str(sample_repo),
                "--event",
                "pre-push",
                "--target",
                WRAPPER_PAGE,
                "--headless",
                "--source",
                "GitHub",
                "--fail-open",
            ]
        )
    assert exc.value.code == 0
    installed_text = hook_path.read_text(encoding="utf-8")
    assert "echo custom-hook" in installed_text
    assert cli._HOOK_START in installed_text
    assert "--from-pre-push --headless --fail-open" in installed_text
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        cli.main(["hook", "status", "--repo", str(sample_repo)])
    assert exc.value.code == 0
    status = json.loads(capsys.readouterr().out)
    assert status["installed"] == ["pre-push"]
    assert status["config"]["notionfreemcp.target"] == WRAPPER_PAGE

    with pytest.raises(SystemExit) as exc:
        cli.main(["hook", "uninstall", "--repo", str(sample_repo), "--purge-config"])
    assert exc.value.code == 0
    restored = hook_path.read_text(encoding="utf-8")
    assert "echo custom-hook" in restored
    assert cli._HOOK_START not in restored


def test_cli_antislop_and_journal_dry_run(sample_repo: Path, capsys):
    report_file = sample_repo / "sample.md"
    report_file.write_text("커밋 2건에서 파일 3개를 수정했다. 테스트 4건이 모두 통과했다.\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        cli.main(["antislop", "--file", str(report_file), "--min-score", "35", "--json"])
    assert exc.value.code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is True

    with pytest.raises(SystemExit) as exc:
        cli.main(["journal", "--repo", str(sample_repo), "--dry-run", "--json"])
    assert exc.value.code == 0
    jdata = json.loads(capsys.readouterr().out)
    assert jdata["action"] == "dry_run"
    assert jdata["commit_count"] == 2
    assert jdata["antislop_score"]["passed"] is True


def test_zero_commit_date_report_passes_antislop(sample_repo: Path):
    activity = journal.collect_git_activity(sample_repo, date="2020-01-01")
    assert len(activity.commits) == 0
    assert activity.evidence_url == "https://github.com/example/demo-repo/commits/main"
    cfg = journal.JournalConfig(target_id=WRAPPER_PAGE, lang="ko", min_antislop_score=40)
    report = journal.render_journal_report(activity, cfg)
    assert report.antislop_score.passed
    assert report.antislop_score.total >= 40
    assert report.evidence_url == activity.evidence_url


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_embedded_audit_line_toggle(sample_repo: Path, lang: str):
    activity = journal.collect_git_activity(sample_repo)
    marker = "내장 anti-AI-slop 스킬(" if lang == "ko" else "Embedded anti-AI-slop skill ("
    on_cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang=lang,  # type: ignore[arg-type]
        include_antislop_audit=True,
    )
    off_cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang=lang,  # type: ignore[arg-type]
        include_antislop_audit=False,
    )
    rep_on = journal.render_journal_report(activity, on_cfg)
    rep_off = journal.render_journal_report(activity, off_cfg)
    assert marker in rep_on.markdown
    assert marker not in rep_off.markdown
    assert rep_on.antislop_score.grade in {"A", "B"}
    assert rep_on.preservation.passed


def test_custom_report_markdown_and_notes_enforced(sample_repo: Path):
    from notionfreemcp.antislop import SlopGateError

    activity = journal.collect_git_activity(sample_repo)
    good_cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang="ko",
        report_markdown="## 보고\n\n커밋 2건에서 파일 3개를 바꿨다. 테스트 8건이 통과했다.\n",
    )
    rep = journal.render_journal_report(activity, good_cfg)
    assert "커밋 2건에서" in rep.markdown
    assert "내장 anti-AI-slop 스킬(" in rep.markdown

    bad_report_cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang="ko",
        report_markdown="획기적 혁신적 시너지 패러다임 도모했습니다.\n",
    )
    with pytest.raises(SlopGateError):
        journal.render_journal_report(activity, bad_report_cfg)

    bad_notes_cfg = journal.JournalConfig(
        target_id=WRAPPER_PAGE,
        lang="ko",
        extra_notes="획기적 혁신적 시너지 패러다임 도모했습니다.",
    )
    with pytest.raises(SlopGateError):
        journal.render_journal_report(activity, bad_notes_cfg)


def test_cli_journal_notes_and_report_file(sample_repo: Path, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["journal", "--repo", str(sample_repo), "--notes", "테스트 2건 확인했다.", "--dry-run", "--json"])
    assert exc.value.code == 0
    j1 = json.loads(capsys.readouterr().out)
    assert "테스트 2건 확인했다." in j1["markdown"]
    assert j1["antislop_score"]["grade"] in {"A", "B"}

    report_file = sample_repo / "custom_report.md"
    report_file.write_text("## 요약\n\n파일 2개를 고쳤고 테스트 5건이 통과했다.\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        cli.main(["journal", "--repo", str(sample_repo), "--report-file", str(report_file), "--dry-run", "--json"])
    assert exc.value.code == 0
    j2 = json.loads(capsys.readouterr().out)
    assert "파일 2개를 고쳤고" in j2["markdown"]
    assert "내장 anti-AI-slop 스킬(" in j2["markdown"]
