"""Unified CLI for notionfreemcp: MCP server, doctor, anti-AI-slop, journal, and git hooks."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import antislop, cdp, journal, server, skills

_HOOK_START = "# >>> notionfreemcp journal hook >>>"
_HOOK_END = "# <<< notionfreemcp journal hook <<<"


def _git_config_get(repo: Path, key: str) -> str | None:
    res = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "--get", f"notionfreemcp.{key}"],
        capture_output=True,
        text=True,
        check=False,
    )
    val = res.stdout.strip()
    return val if res.returncode == 0 and val else None


def _git_config_set(repo: Path, key: str, value: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "config", "--local", f"notionfreemcp.{key}", value],
        check=True,
    )


def _git_config_list(repo: Path) -> dict[str, str]:
    res = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "--get-regexp", r"^notionfreemcp\."],
        capture_output=True,
        text=True,
        check=False,
    )
    out: dict[str, str] = {}
    if res.returncode != 0:
        return out
    for line in res.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            out[parts[0]] = parts[1]
    return out


def _git_config_purge(repo: Path) -> None:
    res = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "--remove-section", "notionfreemcp"],
        capture_output=True,
        check=False,
    )
    _ = res.returncode


def _git_common_dir(repo: Path) -> Path:
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    )
    p = Path(res.stdout.strip())
    return p if p.is_absolute() else (repo / p).resolve()


def _parse_bool(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes"}


def _build_chrome_config(args: argparse.Namespace, repo: Path | None = None) -> cdp.ChromeConfig:
    base = cdp.ChromeConfig.from_env()
    cdp_url = getattr(args, "cdp_url", None) or (repo and _git_config_get(repo, "cdp-url")) or base.cdp_url
    user_data_dir = (
        getattr(args, "user_data_dir", None) or (repo and _git_config_get(repo, "user-data-dir")) or base.user_data_dir
    )
    chrome_bin = getattr(args, "chrome_bin", None) or (repo and _git_config_get(repo, "chrome-bin")) or base.chrome_bin
    launcher = getattr(args, "launcher", None) or (repo and _git_config_get(repo, "launcher")) or base.launcher
    cfg_headless = _parse_bool(_git_config_get(repo, "headless")) if repo else False
    auto_headless = bool(getattr(args, "headless", False) or cfg_headless or base.auto_headless)
    return cdp.ChromeConfig(
        cdp_url=cdp_url,
        auto_headless=auto_headless,
        user_data_dir=user_data_dir,
        chrome_bin=chrome_bin,
        launcher=launcher,
        ready_timeout=base.ready_timeout,
    )


def _append_hook_log(repo: Path, payload: dict[str, Any]) -> None:
    try:
        log_path = _git_common_dir(repo) / "notionfreemcp-journal.log"
        entry = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"), **payload}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _parse_pre_push_stdin(raw: str) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            refs.append((parts[0], parts[1]))
    return refs


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _build_chrome_config(args)
    try:
        cdp.ensure_browser(cfg)
        with cdp.Tab(cfg) as tab:
            notion = server.Notion(tab, config=cfg)
            user_id = notion.user_id
            prev = server._notion
            server._notion = notion
            try:
                spaces = json.loads(server.notion_workspaces())
            finally:
                server._notion = prev
            payload = {
                "ok": True,
                "cdp_url": cfg.cdp_url,
                "host": tab._current_host,
                "user_id": user_id,
                "spaces": spaces,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
    except (cdp.NotionError, server.ToolError, antislop.SlopGateError, RuntimeError, OSError, ValueError) as e:
        print(json.dumps({"ok": False, "cdp_url": cfg.cdp_url, "error": str(e)}, ensure_ascii=False, indent=2))
        return 1


def _cmd_antislop(args: argparse.Namespace) -> int:
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    else:
        text = sys.stdin.read()

    if args.clean:
        res = antislop.clean_slop(text, min_score=args.min_score)
        if args.json:
            print(
                json.dumps(
                    {
                        "before_total": res.before_score.total,
                        "after_total": res.after_score.total,
                        "grade": res.after_score.grade,
                        "skill_id": res.after_score.skill_id,
                        "skill_version": res.after_score.skill_version,
                        "passed": res.after_score.passed,
                        "high_count": res.after_score.high_count,
                        "edits_applied": list(res.edits_applied),
                        "cleaned": res.cleaned,
                        "preservation": res.preservation.to_dict(),
                        "violations": [v.__dict__ for v in res.after_score.violations],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            sys.stdout.write(res.cleaned)
        return 0 if res.after_score.passed and res.preservation.passed else 1

    score = antislop.score_text(text, min_score=args.min_score)
    if args.json:
        print(json.dumps(score.to_dict(), ensure_ascii=False, indent=2))
    else:
        status = "PASS" if score.passed else "FAIL"
        print(
            f"{status} {score.total}/50 (grade={score.grade}, skill={score.skill_version}, "
            f"min={score.min_score}, high={score.high_count}) "
            f"[directness={score.directness} rhythm={score.rhythm} trust={score.trust} "
            f"authenticity={score.authenticity} density={score.density}]"
        )
        for v in score.violations[:20]:
            print(f"  L{v.line} [{v.severity}] {v.rule}: {v.match!r} -> {v.message}")
    return 0 if score.passed else 1


def _cmd_skill(args: argparse.Namespace) -> int:
    if args.skill_action == "show":
        sys.stdout.write(skills.load_antislop_skill())
        return 0

    if args.skill_action == "info":
        rules = antislop.list_rules()
        by_tier: dict[str, int] = {}
        by_lang: dict[str, int] = {}
        for r in rules:
            by_tier[r["tier"]] = by_tier.get(r["tier"], 0) + 1
            by_lang[r["lang"]] = by_lang.get(r["lang"], 0) + 1
        meta = {
            **skills.antislop_skill_metadata(),
            "rule_count": len(rules),
            "rules_by_tier": by_tier,
            "rules_by_lang": by_lang,
        }
        if args.json:
            print(json.dumps(meta, ensure_ascii=False, indent=2))
        else:
            print(f"{meta['id']} v{meta['version']} (sha256={meta['sha256'][:12]}, rules={meta['rule_count']})")
            print(f"  uri={meta['uri']} tiers={by_tier} langs={by_lang}")
        return 0

    if args.skill_action == "rules":
        rules = antislop.list_rules(lang=args.lang)
        if args.json:
            print(json.dumps({**skills.antislop_skill_metadata(), "rules": rules}, ensure_ascii=False, indent=2))
        else:
            for r in rules:
                fix = "auto" if r["auto_fixable"] else "manual"
                print(
                    f"[{r['tier']}/{r['severity']}] {r['id']} ({r['lang']}, {r['dimension']}, {fix}) - {r['message']}"
                )
        return 0

    if args.skill_action == "export":
        try:
            target = skills.export_antislop_skill(Path(args.out), overwrite=args.force)
        except (FileExistsError, OSError) as e:
            print(f"[notionfreemcp] skill export failed: {e}", file=sys.stderr)
            return 1
        print(
            json.dumps(
                {
                    "exported": str(target),
                    "skill_id": skills.SKILL_ID,
                    "version": skills.SKILL_VERSION,
                },
                ensure_ascii=False,
            )
        )
        return 0

    return 1


def _cmd_journal(args: argparse.Namespace) -> int:
    if _parse_bool(os.environ.get("NOTION_JOURNAL_SKIP")):
        return 0
    repo = Path(args.repo).resolve()
    target = args.target or _git_config_get(repo, "target") or os.environ.get("NOTION_JOURNAL_TARGET")
    if not target and not args.dry_run:
        msg = "No journal target configured. Pass --target or run `notionfreemcp hook install --target <id>`."
        if args.fail_open:
            print(f"[notionfreemcp] {msg}", file=sys.stderr)
            return 0
        print(f"[notionfreemcp] {msg}", file=sys.stderr)
        return 1

    lang = args.lang or _git_config_get(repo, "lang") or "ko"
    source = args.source or _git_config_get(repo, "source")
    role = args.role or _git_config_get(repo, "role")
    author = args.author or _git_config_get(repo, "author")
    project = args.project or _git_config_get(repo, "project")
    title_template = args.title_template or _git_config_get(repo, "title-template")
    cfg_min_score = _git_config_get(repo, "min-score")
    min_score = args.min_score if args.min_score is not None else int(cfg_min_score or "40")
    as_subpage = bool(args.as_subpage or _parse_bool(_git_config_get(repo, "as-subpage")))

    pushed_refs: list[tuple[str, str]] | None = None
    if args.from_pre_push:
        raw_stdin = sys.stdin.read() if not sys.stdin.isatty() else ""
        pushed_refs = _parse_pre_push_stdin(raw_stdin)

    report_markdown: str | None = None
    if args.report_file:
        try:
            report_markdown = Path(args.report_file).read_text(encoding="utf-8")
        except OSError as e:
            print(f"[notionfreemcp] failed to read --report-file: {e}", file=sys.stderr)
            return 0 if args.fail_open else 1

    jcfg = journal.JournalConfig(
        target_id=target or "dry-run",
        date=args.date,
        lang="en" if lang == "en" else "ko",
        source=source,
        role=role,
        author=author,
        project_id=project,
        title_template=title_template,
        min_antislop_score=min_score,
        as_subpage=as_subpage,
        test_summary=args.test_summary,
        extra_notes=args.notes,
        report_markdown=report_markdown,
        include_antislop_audit=not args.no_antislop_audit,
    )

    try:
        if args.dry_run:
            result = journal.publish_journal(
                None,
                repo,
                jcfg,
                dry_run=True,
                pushed_refs=pushed_refs,
            )
        else:
            chrome_cfg = _build_chrome_config(args, repo=repo)
            cdp.ensure_browser(chrome_cfg)
            with cdp.Tab(chrome_cfg) as tab:
                notion = server.Notion(tab, config=chrome_cfg)
                result = journal.publish_journal(notion, repo, jcfg, dry_run=False, pushed_refs=pushed_refs)
    except (cdp.NotionError, server.ToolError, antislop.SlopGateError, RuntimeError, OSError, ValueError) as e:
        if args.from_pre_push:
            _append_hook_log(repo, {"ok": False, "error": str(e)})
        print(f"[notionfreemcp] journal failed: {e}", file=sys.stderr)
        return 0 if args.fail_open else 1

    if args.from_pre_push:
        _append_hook_log(
            repo,
            {
                "ok": True,
                "action": result.get("action"),
                "page_id": result.get("page_id"),
                "date": result.get("date"),
                "commit_count": result.get("commit_count"),
                "antislop_total": (result.get("antislop_score") or {}).get("total"),
            },
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        score_obj = result.get("antislop_score") or {}
        score = score_obj.get("total")
        grade = score_obj.get("grade") or "?"
        print(
            f"[notionfreemcp] journal {result.get('action')}: {result.get('title')} "
            f"(commits={result.get('commit_count')}, antislop={score}/50 ({grade})) {result.get('url') or ''}".strip()
        )
    return 0


def _strip_managed_block(content: str) -> str:
    start = content.find(_HOOK_START)
    if start == -1:
        return content
    end = content.find(_HOOK_END, start)
    if end == -1:
        return content
    end += len(_HOOK_END)
    if end < len(content) and content[end : end + 1] == "\n":
        end += 1
    before = content[:start].rstrip("\n")
    after = content[end:].lstrip("\n")
    if before and after:
        return before + "\n\n" + after
    if before:
        return before + "\n"
    if after:
        return after
    return ""


def _resolve_hook_command(event: str, *, headless: bool, fail_open: bool) -> str:
    py_exe = Path(sys.executable)
    cli_bin = py_exe.parent / "notionfreemcp"
    if cli_bin.exists():
        base = shlex.quote(str(cli_bin.absolute()))
    else:
        base = f"{shlex.quote(str(py_exe.absolute()))} -B -m notionfreemcp.cli"
    parts = [base, "journal"]
    if event == "pre-push":
        parts.append("--from-pre-push")
    if headless:
        parts.append("--headless")
    if fail_open:
        parts.append("--fail-open")
    return " ".join(parts)


def _write_hook_block(hook_path: Path, command: str) -> None:
    block = f"{_HOOK_START}\n{command}\n{_HOOK_END}\n"
    if hook_path.exists():
        existing = hook_path.read_text(encoding="utf-8")
        cleaned = _strip_managed_block(existing)
        if not cleaned.strip():
            new_content = "#!/bin/sh\n\n" + block
        else:
            new_content = cleaned.rstrip("\n") + "\n\n" + block
    else:
        hook_path.parent.mkdir(parents=True, exist_ok=True)
        new_content = "#!/bin/sh\n\n" + block
    hook_path.write_text(new_content, encoding="utf-8")
    mode = hook_path.stat().st_mode
    hook_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _cmd_hook(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    hooks_dir = _git_common_dir(repo) / "hooks"

    if args.hook_action == "install":
        if not args.target:
            print("hook install requires --target <notion-page-or-db-id>", file=sys.stderr)
            return 1
        _git_config_set(repo, "target", args.target)
        _git_config_set(repo, "headless", "true" if args.headless else "false")
        _git_config_set(repo, "lang", args.lang)
        _git_config_set(repo, "min-score", str(args.min_score))
        for key, attr in (
            ("cdp-url", "cdp_url"),
            ("user-data-dir", "user_data_dir"),
            ("chrome-bin", "chrome_bin"),
            ("launcher", "launcher"),
            ("source", "source"),
            ("role", "role"),
            ("author", "author"),
            ("project", "project"),
            ("title-template", "title_template"),
        ):
            val = getattr(args, attr, None)
            if val:
                _git_config_set(repo, key, str(val))
        if args.as_subpage:
            _git_config_set(repo, "as-subpage", "true")

        events = ["pre-push", "post-commit"] if args.event == "both" else [args.event]
        for ev in events:
            cmd = _resolve_hook_command(ev, headless=args.headless, fail_open=args.fail_open)
            _write_hook_block(hooks_dir / ev, cmd)
        print(json.dumps({"installed": events, "hooks_dir": str(hooks_dir)}, ensure_ascii=False))
        return 0

    if args.hook_action == "status":
        installed = []
        for ev in ("pre-push", "post-commit"):
            hp = hooks_dir / ev
            if hp.exists() and _HOOK_START in hp.read_text(encoding="utf-8"):
                installed.append(ev)
        print(json.dumps({"installed": installed, "config": _git_config_list(repo)}, ensure_ascii=False, indent=2))
        return 0

    if args.hook_action == "uninstall":
        removed = []
        for ev in ("pre-push", "post-commit"):
            hp = hooks_dir / ev
            if not hp.exists():
                continue
            existing = hp.read_text(encoding="utf-8")
            if _HOOK_START not in existing:
                continue
            cleaned = _strip_managed_block(existing)
            body_lines = [ln for ln in cleaned.splitlines() if ln.strip() and not ln.startswith("#!")]
            if not body_lines:
                hp.unlink()
            else:
                hp.write_text(cleaned, encoding="utf-8")
            removed.append(ev)
        if args.purge_config:
            _git_config_purge(repo)
        print(json.dumps({"removed": removed, "purged_config": bool(args.purge_config)}, ensure_ascii=False))
        return 0

    return 1


def _add_chrome_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--headless", action="store_true", help="Auto-launch headless Chrome if CDP is unreachable.")
    parser.add_argument("--cdp-url", default=None, help="Override NOTION_CDP_URL.")
    parser.add_argument("--user-data-dir", default=None, help="Chrome profile directory for headless launch.")
    parser.add_argument("--chrome-bin", default=None, help="Chrome executable path.")
    parser.add_argument("--launcher", choices=["auto", "native", "wsl-windows"], default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="notionfreemcp", description="Notion MCP server and headless journal CLI.")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="Run the MCP stdio server (default when no subcommand is given).")

    p_doc = sub.add_parser("doctor", help="Check CDP connectivity, Notion app host, and logged-in workspaces.")
    _add_chrome_flags(p_doc)

    p_slop = sub.add_parser("antislop", help="Score or clean prose against anti-AI-slop rules.")
    p_slop.add_argument("--file", default=None, help="Read text from file instead of stdin.")
    p_slop.add_argument("--min-score", type=int, default=35)
    p_slop.add_argument("--clean", action="store_true")
    p_slop.add_argument("--json", action="store_true")

    p_skill = sub.add_parser("skill", help="Inspect or export the embedded anti-AI-slop skill.")
    p_skill_sub = p_skill.add_subparsers(dest="skill_action", required=True)
    p_skill_sub.add_parser("show", help="Print bundled SKILL.md to stdout.")
    p_si = p_skill_sub.add_parser("info", help="Print embedded skill metadata and rule counts.")
    p_si.add_argument("--json", action="store_true")
    p_sr = p_skill_sub.add_parser("rules", help="List embedded anti-AI-slop rules.")
    p_sr.add_argument("--lang", choices=["all", "ko", "en"], default="all")
    p_sr.add_argument("--json", action="store_true")
    p_se = p_skill_sub.add_parser("export", help="Write bundled SKILL.md to a target directory.")
    p_se.add_argument("--out", required=True)
    p_se.add_argument("--force", action="store_true")

    p_jrn = sub.add_parser("journal", help="Generate and upsert today's anti-AI-slop Git work report to Notion.")
    p_jrn.add_argument("--repo", default=".")
    p_jrn.add_argument("--target", default=None)
    p_jrn.add_argument("--date", default=None)
    p_jrn.add_argument("--lang", choices=["ko", "en"], default=None)
    p_jrn.add_argument("--source", default=None)
    p_jrn.add_argument("--role", default=None)
    p_jrn.add_argument("--author", default=None)
    p_jrn.add_argument("--project", default=None)
    p_jrn.add_argument("--title-template", default=None)
    p_jrn.add_argument("--test-summary", default=None)
    p_jrn.add_argument("--notes", default=None)
    p_jrn.add_argument("--report-file", default=None)
    p_jrn.add_argument("--no-antislop-audit", action="store_true")
    p_jrn.add_argument("--min-score", type=int, default=None)
    p_jrn.add_argument("--as-subpage", action="store_true")
    p_jrn.add_argument("--from-pre-push", action="store_true")
    p_jrn.add_argument("--dry-run", action="store_true")
    p_jrn.add_argument("--fail-open", action="store_true")
    p_jrn.add_argument("--json", action="store_true")
    _add_chrome_flags(p_jrn)

    p_hook = sub.add_parser("hook", help="Install, inspect, or remove the local git journal hook.")
    p_hook_sub = p_hook.add_subparsers(dest="hook_action", required=True)

    p_hi = p_hook_sub.add_parser("install")
    p_hi.add_argument("--repo", default=".")
    p_hi.add_argument("--event", choices=["pre-push", "post-commit", "both"], default="pre-push")
    p_hi.add_argument("--target", required=True)
    p_hi.add_argument("--lang", choices=["ko", "en"], default="ko")
    p_hi.add_argument("--source", default=None)
    p_hi.add_argument("--role", default=None)
    p_hi.add_argument("--author", default=None)
    p_hi.add_argument("--project", default=None)
    p_hi.add_argument("--title-template", default=None)
    p_hi.add_argument("--min-score", type=int, default=40)
    p_hi.add_argument("--as-subpage", action="store_true")
    p_hi.add_argument("--fail-open", action="store_true")
    _add_chrome_flags(p_hi)

    p_hs = p_hook_sub.add_parser("status")
    p_hs.add_argument("--repo", default=".")

    p_hu = p_hook_sub.add_parser("uninstall")
    p_hu.add_argument("--repo", default=".")
    p_hu.add_argument("--purge-config", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> None:
    raw_argv = sys.argv[1:] if argv is None else argv
    if not raw_argv or raw_argv[0] == "serve":
        server.main()
        return
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.command == "doctor":
        raise SystemExit(_cmd_doctor(args))
    if args.command == "antislop":
        raise SystemExit(_cmd_antislop(args))
    if args.command == "skill":
        raise SystemExit(_cmd_skill(args))
    if args.command == "journal":
        raise SystemExit(_cmd_journal(args))
    if args.command == "hook":
        raise SystemExit(_cmd_hook(args))
    server.main()


if __name__ == "__main__":
    main()
