"""Daily Git work report generator and schema-adaptive idempotent Notion publisher."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import antislop, server
from .antislop import SlopScore

_ZERO_SHA = "0" * 40
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"
_GITHUB_SSH_RE = re.compile(r"^git@([^:]+):([^/]+/[^/]+?)(?:\.git)?$")
_GITHUB_HTTPS_RE = re.compile(r"^(https?://[^/]+/[^/]+/[^/]+?)(?:\.git)?/?$")

_AREA_LABELS_KO = {
    "core": "핵심 코드",
    "tests": "테스트",
    "docs": "문서",
    "ci": "CI",
    "config": "설정",
    "other": "기타",
}
_AREA_LABELS_EN = {
    "core": "Core code",
    "tests": "Tests",
    "docs": "Docs",
    "ci": "CI",
    "config": "Config",
    "other": "Other",
}

_PROP_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("날짜", "date", "일자"),
    "summary": ("내용", "summary", "요약", "description"),
    "commits": ("커밋 수", "커밋", "commits", "commit count"),
    "url": ("증빙", "url", "link", "링크"),
    "person": ("사람", "person", "author", "담당자", "owner"),
    "source": ("출처", "source"),
    "role": ("직무", "role"),
    "project": ("프로젝트", "project"),
}


@dataclass(frozen=True)
class FileChange:
    path: str
    added: int
    deleted: int
    area: str


@dataclass(frozen=True)
class CommitRecord:
    sha: str
    short_sha: str
    timestamp: str
    time_hm: str
    author: str
    subject: str
    body: str
    files: tuple[FileChange, ...]

    @property
    def added(self) -> int:
        return sum(f.added for f in self.files)

    @property
    def deleted(self) -> int:
        return sum(f.deleted for f in self.files)


@dataclass(frozen=True)
class GitActivity:
    repo_name: str
    branch: str
    date: str
    remote_url: str | None
    commits: tuple[CommitRecord, ...]
    files_touched: int
    total_added: int
    total_deleted: int
    area_stats: dict[str, tuple[int, int, int]]
    evidence_url: str | None = None


@dataclass(frozen=True)
class JournalConfig:
    target_id: str
    date: str | None = None
    lang: Literal["ko", "en"] = "ko"
    source: str | None = None
    role: str | None = None
    author: str | None = None
    project_id: str | None = None
    title_template: str | None = None
    min_antislop_score: int = 40
    as_subpage: bool = False
    test_summary: str | None = None
    extra_notes: str | None = None
    report_markdown: str | None = None
    include_antislop_audit: bool = True


@dataclass(frozen=True)
class JournalReport:
    date: str
    title: str
    summary: str
    markdown: str
    commit_count: int
    evidence_url: str | None
    antislop_score: SlopScore
    preservation: antislop.PreservationCheck


def _run_git(repo_path: Path, args: list[str], *, check: bool = True) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout


def _normalize_remote_url(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    m_ssh = _GITHUB_SSH_RE.match(s)
    if m_ssh:
        return f"https://{m_ssh.group(1)}/{m_ssh.group(2)}"
    m_http = _GITHUB_HTTPS_RE.match(s)
    if m_http:
        return m_http.group(1)
    return None


def _classify_area(path: str) -> str:
    norm = path.replace("\\", "/")
    lower = norm.lower()
    if lower.startswith(".github/") or lower.endswith((".gitlab-ci.yml", "jenkinsfile")):
        return "ci"
    if (
        lower.startswith(("tests/", "test/"))
        or lower.endswith(("_test.py", ".test.ts", ".spec.ts"))
        or "/test_" in lower
    ):
        return "tests"
    if lower.startswith("docs/") or lower.endswith((".md", ".rst", ".txt")) or lower == "license":
        return "docs"
    if lower in {"pyproject.toml", "package.json", "cargo.toml", "go.mod", "makefile", ".gitignore"} or lower.endswith(
        (".toml", ".json", ".yaml", ".yml", ".ini", ".cfg")
    ):
        return "config"
    if lower.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".go", ".java", ".kt", ".c", ".cpp", ".h", ".sh")):
        return "core"
    return "other"


def _parse_iso_local(raw: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(raw.strip())
    return parsed.astimezone()


def _parse_git_log(output: str) -> list[tuple[CommitRecord, dt.datetime, dt.datetime]]:
    records: list[tuple[CommitRecord, dt.datetime, dt.datetime]] = []
    for chunk in output.split(_RECORD_SEP):
        if not chunk.strip():
            continue
        lines = chunk.lstrip("\n").splitlines()
        if not lines:
            continue
        header_parts = lines[0].split(_FIELD_SEP)
        if len(header_parts) < 6:
            continue
        sha, author_iso, commit_iso, author, subject, body = header_parts[:6]
        if not sha.strip():
            continue
        files: list[FileChange] = []
        for line in lines[1:]:
            if not line.strip():
                continue
            cols = line.split("\t")
            if len(cols) < 3:
                continue
            add_s, del_s, path = cols[0], cols[1], cols[2]
            added = int(add_s) if add_s.isdigit() else 0
            deleted = int(del_s) if del_s.isdigit() else 0
            files.append(FileChange(path=path, added=added, deleted=deleted, area=_classify_area(path)))
        a_dt = _parse_iso_local(author_iso)
        c_dt = _parse_iso_local(commit_iso)
        records.append(
            (
                CommitRecord(
                    sha=sha.strip(),
                    short_sha=sha.strip()[:7],
                    timestamp=c_dt.isoformat(timespec="seconds"),
                    time_hm=c_dt.strftime("%H:%M"),
                    author=author.strip(),
                    subject=subject.strip(),
                    body=body.strip(),
                    files=tuple(files),
                ),
                a_dt,
                c_dt,
            )
        )
    return records


def _has_parent(repo_path: Path, sha: str) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", "--quiet", f"{sha}^"],
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _build_evidence_url(
    repo_path: Path,
    remote_url: str | None,
    branch: str,
    commits: tuple[CommitRecord, ...],
) -> str | None:
    if not remote_url:
        return None
    if not commits:
        return f"{remote_url}/commits/{branch}"
    if len(commits) == 1:
        return f"{remote_url}/commit/{commits[0].sha}"
    oldest = commits[-1].sha
    newest = commits[0].sha
    if _has_parent(repo_path, oldest):
        return f"{remote_url}/compare/{oldest}~1...{newest}"
    return f"{remote_url}/commits/{branch}"


def collect_git_activity(
    repo_path: Path,
    date: str | None = None,
    pushed_refs: list[tuple[str, str]] | None = None,
) -> GitActivity:
    """Collect commits and file statistics for one local calendar date."""
    target_date = date or dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    dt.date.fromisoformat(target_date)

    top_level = _run_git(repo_path, ["rev-parse", "--show-toplevel"]).strip()
    repo_root = Path(top_level)
    repo_name = repo_root.name
    branch = _run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"], check=False).strip() or "HEAD"
    raw_remote = _run_git(repo_path, ["remote", "get-url", "origin"], check=False).strip() or None
    remote_url = _normalize_remote_url(raw_remote)

    fmt = f"{_RECORD_SEP}%H{_FIELD_SEP}%aI{_FIELD_SEP}%cI{_FIELD_SEP}%an{_FIELD_SEP}%s{_FIELD_SEP}%b"
    revs: list[str] = ["HEAD"]
    if pushed_refs:
        for _, local_sha in pushed_refs:
            if local_sha and local_sha != _ZERO_SHA and local_sha not in revs:
                revs.append(local_sha)

    seen: set[str] = set()
    matched: list[CommitRecord] = []
    for rev in revs:
        log_out = _run_git(
            repo_root,
            ["log", rev, "--date=iso-strict", f"--format={fmt}", "--numstat", "-n", "200"],
            check=False,
        )
        for rec, a_dt, c_dt in _parse_git_log(log_out):
            if rec.sha in seen:
                continue
            seen.add(rec.sha)
            if c_dt.strftime("%Y-%m-%d") == target_date or a_dt.strftime("%Y-%m-%d") == target_date:
                matched.append(rec)

    matched.sort(key=lambda r: r.timestamp, reverse=True)
    file_set: set[str] = set()
    area_files: dict[str, set[str]] = {}
    area_add: dict[str, int] = {}
    area_del: dict[str, int] = {}
    total_added = 0
    total_deleted = 0
    for rec in matched:
        for fc in rec.files:
            file_set.add(fc.path)
            area_files.setdefault(fc.area, set()).add(fc.path)
            area_add[fc.area] = area_add.get(fc.area, 0) + fc.added
            area_del[fc.area] = area_del.get(fc.area, 0) + fc.deleted
            total_added += fc.added
            total_deleted += fc.deleted

    area_stats = {area: (len(paths), area_add[area], area_del[area]) for area, paths in area_files.items()}
    evidence_url = _build_evidence_url(repo_root, remote_url, branch, tuple(matched))
    return GitActivity(
        repo_name=repo_name,
        branch=branch,
        date=target_date,
        remote_url=remote_url,
        commits=tuple(matched),
        files_touched=len(file_set),
        total_added=total_added,
        total_deleted=total_deleted,
        area_stats=area_stats,
        evidence_url=evidence_url,
    )


def _clean_subject(subject: str) -> str:
    cleaned = antislop.clean_slop(subject).cleaned.strip()
    return cleaned.replace("|", "/")


def _escape_cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ")


def _format_title(activity: GitActivity, config: JournalConfig) -> str:
    _, mm, dd = activity.date.split("-")
    if config.title_template:
        return config.title_template.format(
            date=activity.date,
            mm=mm,
            dd=dd,
            repo=activity.repo_name,
            branch=activity.branch,
            author=config.author or "",
            role=config.role or "",
        ).strip()
    if config.lang == "ko":
        if config.author and config.role:
            return f"{mm}/{dd} {config.author} · {config.role} - {activity.repo_name}"
        return f"{activity.date} {activity.repo_name} 작업 보고서"
    return f"{activity.date} {activity.repo_name} work report"


def _format_file_list(paths: list[str], lang: str, limit: int = 5) -> str:
    unique = sorted(set(paths))
    shown = [f"`{p}`" for p in unique[:limit]]
    extra = len(unique) - len(shown)
    joined = ", ".join(shown)
    if extra > 0:
        return f"{joined} 외 {extra}개" if lang == "ko" else f"{joined} and {extra} more"
    return joined


def render_journal_report(activity: GitActivity, config: JournalConfig) -> JournalReport:
    """Render a deterministic, anti-AI-slop verified daily work report from Git activity."""
    title = _format_title(activity, config)
    evidence_url = activity.evidence_url
    labels = _AREA_LABELS_KO if config.lang == "ko" else _AREA_LABELS_EN
    ordered_areas = ("core", "tests", "docs", "ci", "config", "other")

    verified_test_summary: str | None = None
    if config.test_summary and config.test_summary.strip():
        verified_test_summary, _ = antislop.enforce_antislop(
            config.test_summary.strip(),
            min_score=config.min_antislop_score,
        )

    area_paths: dict[str, list[str]] = {}
    for rec in activity.commits:
        for fc in rec.files:
            area_paths.setdefault(fc.area, []).append(fc.path)

    subjects = [_clean_subject(c.subject) for c in activity.commits[:3]]
    area_fragments: list[str] = []
    for area in ordered_areas:
        if area not in activity.area_stats:
            continue
        f_cnt, a_cnt, d_cnt = activity.area_stats[area]
        if config.lang == "ko":
            area_fragments.append(f"{labels[area]} {f_cnt}개(+{a_cnt}/-{d_cnt})")
        else:
            area_fragments.append(f"{labels[area]} {f_cnt} files (+{a_cnt}/-{d_cnt})")

    if config.lang == "ko":
        summary_lines = [
            f"`{activity.repo_name}` `{activity.branch}` 브랜치에 커밋 {len(activity.commits)}건을 반영했다. 파일 {activity.files_touched}개(+{activity.total_added}/-{activity.total_deleted})를 바꿨다.",
        ]
        if area_fragments:
            summary_lines.append("변경 영역은 " + ", ".join(area_fragments) + "이다.")
        if subjects:
            summary_lines.append("주요 커밋은 " + ", ".join(subjects) + "이다.")
        summary_lines.append(
            verified_test_summary
            if verified_test_summary
            else "자동 훅이 커밋과 푸시 시점의 Git 이력을 기준으로 기록했다."
        )
        summary_raw = "\n".join(line.replace("`", "") for line in summary_lines)

        md_parts = [
            "## 작업 요약",
            "",
            (
                f"{activity.date} 기준 `{activity.repo_name}`의 `{activity.branch}` 브랜치에 "
                f"커밋 {len(activity.commits)}건을 반영했다. "
                f"총 {activity.files_touched}개 파일에서 {activity.total_added}줄을 추가하고 {activity.total_deleted}줄을 삭제했다."
            ),
            "",
        ]
        if area_fragments:
            md_parts.extend(["## 영역별 변경 내역", ""])
            for area in ordered_areas:
                if area not in activity.area_stats:
                    continue
                f_cnt, a_cnt, d_cnt = activity.area_stats[area]
                files_desc = _format_file_list(area_paths.get(area, []), "ko")
                md_parts.append(f"- {labels[area]} {f_cnt}개 (+{a_cnt}/-{d_cnt}). {files_desc}")
            md_parts.append("")
        if activity.commits:
            md_parts.extend(
                [
                    "## 커밋 이력",
                    "",
                    "| 시각 | 커밋 | 변경 내용 | 증감 |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for rec in activity.commits:
                subj = _escape_cell(_clean_subject(rec.subject))
                md_parts.append(
                    f"| {rec.time_hm} | `{rec.short_sha}` | {subj} | {len(rec.files)}개 (+{rec.added}/-{rec.deleted}) |"
                )
            md_parts.append("")
        if config.extra_notes and config.extra_notes.strip():
            md_parts.extend(["## 작업 메모", "", config.extra_notes.strip(), ""])
        md_parts.extend(["## 검증 및 후속 확인", ""])
        if verified_test_summary:
            md_parts.append(verified_test_summary)
        else:
            md_parts.append("푸시 훅은 Git 이력만 자동 수집한다. 테스트와 린트 결과는 별도로 실행한 기록으로 확인한다.")
        if evidence_url:
            md_parts.append(f"변경 범위는 [{activity.repo_name} 비교 링크]({evidence_url})에서 확인한다.")
    else:
        summary_lines = [
            f"Committed {len(activity.commits)} changes on {activity.repo_name} ({activity.branch}), touching {activity.files_touched} files (+{activity.total_added}/-{activity.total_deleted}).",
        ]
        if area_fragments:
            summary_lines.append("Areas touched include " + ", ".join(area_fragments) + ".")
        if subjects:
            summary_lines.append("Top commits are " + ", ".join(subjects) + ".")
        summary_lines.append(
            verified_test_summary if verified_test_summary else "Recorded from Git history at commit or push time."
        )
        summary_raw = "\n".join(summary_lines)

        md_parts = [
            "## Summary",
            "",
            (
                f"On {activity.date}, {len(activity.commits)} commits landed on `{activity.branch}` in `{activity.repo_name}`. "
                f"The diff touched {activity.files_touched} files, adding {activity.total_added} lines and deleting {activity.total_deleted} lines."
            ),
            "",
        ]
        if area_fragments:
            md_parts.extend(["## Changes by area", ""])
            for area in ordered_areas:
                if area not in activity.area_stats:
                    continue
                f_cnt, a_cnt, d_cnt = activity.area_stats[area]
                files_desc = _format_file_list(area_paths.get(area, []), "en")
                md_parts.append(f"- {labels[area]} {f_cnt} files (+{a_cnt}/-{d_cnt}). {files_desc}")
            md_parts.append("")
        if activity.commits:
            md_parts.extend(
                [
                    "## Commits",
                    "",
                    "| Time | SHA | Subject | Diff |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for rec in activity.commits:
                subj = _escape_cell(_clean_subject(rec.subject))
                md_parts.append(
                    f"| {rec.time_hm} | `{rec.short_sha}` | {subj} | {len(rec.files)} (+{rec.added}/-{rec.deleted}) |"
                )
            md_parts.append("")
        if config.extra_notes and config.extra_notes.strip():
            md_parts.extend(["## Notes", "", config.extra_notes.strip(), ""])
        md_parts.extend(["## Verification and follow-up", ""])
        if verified_test_summary:
            md_parts.append(verified_test_summary)
        else:
            md_parts.append("The push hook collects Git metadata only. Check test and lint output separately.")
        if evidence_url:
            md_parts.append(f"Inspect the diff at [{activity.repo_name} compare link]({evidence_url}).")

    summary_clean = antislop.clean_slop(summary_raw, min_score=config.min_antislop_score).cleaned.strip()
    is_custom = bool(config.report_markdown and config.report_markdown.strip())
    markdown_raw = (
        config.report_markdown.strip() + "\n"
        if is_custom and config.report_markdown
        else "\n".join(md_parts).strip() + "\n"
    )
    clean_res = antislop.clean_slop(markdown_raw, min_score=config.min_antislop_score)
    if not clean_res.after_score.passed or not clean_res.preservation.passed:
        raise antislop.SlopGateError(clean_res.after_score, preservation=clean_res.preservation)

    final_markdown = clean_res.cleaned
    final_score = clean_res.after_score
    if config.include_antislop_audit:
        if config.lang == "ko":
            audit_line = (
                f"내장 anti-AI-slop 스킬({final_score.skill_version}) 검사 결과 "
                f"{final_score.total}/50점(등급 {final_score.grade}, 고위험 위반 {final_score.high_count}건)으로 통과했다."
            )
        else:
            audit_line = (
                f"Embedded anti-AI-slop skill ({final_score.skill_version}) check passed at "
                f"{final_score.total}/50 (grade {final_score.grade}, {final_score.high_count} high violations)."
            )
        sep = "\n\n" if is_custom else "\n"
        candidate_md = final_markdown.rstrip("\n") + sep + audit_line + "\n"
        final_markdown, final_score = antislop.enforce_antislop(candidate_md, min_score=config.min_antislop_score)

    return JournalReport(
        date=activity.date,
        title=title,
        summary=summary_clean,
        markdown=final_markdown,
        commit_count=len(activity.commits),
        evidence_url=evidence_url,
        antislop_score=final_score,
        preservation=clean_res.preservation,
    )


def _with_notion(notion: server.Notion):
    class _Ctx:
        def __enter__(self_inner):
            self_inner.prev = server._notion
            server._notion = notion
            return notion

        def __exit__(self_inner, *_: object):
            server._notion = self_inner.prev

    return _Ctx()


def resolve_journal_target(
    notion: server.Notion,
    target_id: str,
    *,
    as_subpage: bool = False,
) -> tuple[Literal["database", "page"], dict[str, Any], dict[str, Any] | None]:
    """Resolve target ID to either a Notion database (direct or single inline DB) or plain page."""
    if notion is None:
        raise RuntimeError("A Notion client is required when dry_run is False.")

    with _with_notion(notion):
        rid = server.normalize_id(target_id)
        blk = notion.get("block", [rid]).get(rid)
        if blk and (blk.get("collection_id") or blk.get("type") in ("collection_view", "collection_view_page")):
            db_blk, col = server.database_ids(rid)
            return "database", db_blk, col
        col = notion.get("collection", [rid]).get(rid)
        if col:
            db_blk, resolved_col = server.database_ids(rid)
            return "database", db_blk, resolved_col
        page = notion.one("block", rid)
        if not as_subpage:
            child_ids = page.get("content") or []
            if child_ids:
                children = notion.get("block", child_ids)
                inline_dbs = [
                    children[cid]
                    for cid in child_ids
                    if cid in children
                    and children[cid].get("alive") is not False
                    and (
                        children[cid].get("collection_id")
                        or children[cid].get("type") in ("collection_view", "collection_view_page")
                    )
                ]
                if len(inline_dbs) == 1:
                    db_blk, resolved_col = server.database_ids(inline_dbs[0]["id"])
                    return "database", db_blk, resolved_col
        return "page", page, None


def _find_prop_name(col: dict[str, Any], role: str, allowed_types: set[str]) -> tuple[str, dict[str, Any]] | None:
    aliases = {a.lower() for a in _PROP_ALIASES[role]}
    for prop in col["schema"].values():
        if prop["type"] in allowed_types and prop["name"].strip().lower() in aliases:
            return prop["name"], prop
    return None


def _map_database_properties(
    col: dict[str, Any],
    report: JournalReport,
    config: JournalConfig,
    notion: server.Notion,
) -> tuple[dict[str, Any], dict[str, str]]:
    props: dict[str, Any] = {}
    matched_names: dict[str, str] = {}

    date_prop = _find_prop_name(col, "date", {"date"})
    if date_prop:
        props[date_prop[0]] = report.date
        matched_names["date"] = date_prop[0]

    summary_prop = _find_prop_name(col, "summary", {"text"})
    if summary_prop:
        props[summary_prop[0]] = report.summary
        matched_names["summary"] = summary_prop[0]

    commits_prop = _find_prop_name(col, "commits", {"number"})
    if commits_prop:
        props[commits_prop[0]] = report.commit_count
        matched_names["commits"] = commits_prop[0]

    url_prop = _find_prop_name(col, "url", {"url"})
    if url_prop and report.evidence_url:
        props[url_prop[0]] = report.evidence_url
        matched_names["url"] = url_prop[0]

    person_prop = _find_prop_name(col, "person", {"person"})
    if person_prop:
        props[person_prop[0]] = [notion.user_id]
        matched_names["person"] = person_prop[0]

    source_prop = _find_prop_name(col, "source", {"select", "status"})
    if source_prop:
        options = [o["value"] for o in source_prop[1].get("options") or []]
        if config.source:
            chosen_source = config.source
        elif "GitHub" in options:
            chosen_source = "GitHub"
        elif "자동" in options:
            chosen_source = "자동"
        else:
            chosen_source = "GitHub"
        props[source_prop[0]] = chosen_source
        matched_names["source"] = source_prop[0]

    role_prop = _find_prop_name(col, "role", {"select", "status"})
    if role_prop and config.role:
        props[role_prop[0]] = config.role
        matched_names["role"] = role_prop[0]

    project_prop = _find_prop_name(col, "project", {"relation"})
    if project_prop and config.project_id:
        props[project_prop[0]] = [server.normalize_id(config.project_id)]
        matched_names["project"] = project_prop[0]

    return props, matched_names


def _find_title_prop_name(col: dict[str, Any]) -> str:
    for prop in col["schema"].values():
        if prop["type"] == "title":
            return prop["name"]
    return "title"


def _find_existing_row(
    rows: list[dict[str, Any]],
    col: dict[str, Any],
    report: JournalReport,
    repo_name: str,
    matched_names: dict[str, str],
    chosen_source: str | None,
) -> dict[str, Any] | None:
    date_name = matched_names.get("date")
    url_name = matched_names.get("url")
    source_name = matched_names.get("source")
    title_name = _find_title_prop_name(col)
    repo_marker = f"/{repo_name}/".lower()
    repo_lower = repo_name.lower()

    for row in rows:
        row_date = str(row.get(date_name) or "") if date_name else ""
        if date_name and not row_date.startswith(report.date):
            continue
        row_url = str(row.get(url_name) or "").lower() if url_name else ""
        row_title = str(row.get(title_name) or "").lower()
        repo_match = (repo_marker in row_url) or (repo_lower in row_title)
        if not repo_match:
            continue
        if source_name and chosen_source:
            row_src = str(row.get(source_name) or "")
            if row_src and row_src not in {chosen_source, "GitHub", "자동"}:
                continue
        return row
    return None


def publish_journal(
    notion: server.Notion | None,
    repo_path: Path,
    config: JournalConfig,
    *,
    dry_run: bool = False,
    pushed_refs: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Collect today's Git activity, enforce anti-AI-slop, and upsert into Notion."""
    activity = collect_git_activity(repo_path, date=config.date, pushed_refs=pushed_refs)
    report = render_journal_report(activity, config)

    score_payload = {
        "total": report.antislop_score.total,
        "min_score": report.antislop_score.min_score,
        "passed": report.antislop_score.passed,
        "grade": report.antislop_score.grade,
        "skill_id": report.antislop_score.skill_id,
        "skill_version": report.antislop_score.skill_version,
        "high_count": report.antislop_score.high_count,
        "directness": report.antislop_score.directness,
        "rhythm": report.antislop_score.rhythm,
        "trust": report.antislop_score.trust,
        "authenticity": report.antislop_score.authenticity,
        "density": report.antislop_score.density,
        "preservation": report.preservation.to_dict(),
    }
    if dry_run:
        return {
            "action": "dry_run",
            "date": report.date,
            "repo": activity.repo_name,
            "branch": activity.branch,
            "title": report.title,
            "summary": report.summary,
            "markdown": report.markdown,
            "commit_count": report.commit_count,
            "evidence_url": report.evidence_url,
            "antislop_score": score_payload,
        }

    if notion is None:
        raise RuntimeError("A Notion client is required when dry_run is False.")

    with _with_notion(notion):
        kind, target_blk, col = resolve_journal_target(notion, config.target_id, as_subpage=config.as_subpage)
        if kind == "database" and col is not None:
            mapped_props, matched_names = _map_database_properties(col, report, config, notion)
            rows = json.loads(server.notion_query_database(target_blk["id"], view="all", limit=500))
            chosen_source = mapped_props.get(matched_names["source"]) if "source" in matched_names else None
            existing = _find_existing_row(rows, col, report, activity.repo_name, matched_names, chosen_source)
            if existing:
                row_id = existing["id"]
                server.notion_update_page(row_id, title=report.title, properties=mapped_props)
                diff_info = json.loads(server.notion_sync_page(row_id, report.markdown))
                return {
                    "action": "updated",
                    "target_kind": "database",
                    "database_id": target_blk["id"],
                    "page_id": row_id,
                    "url": f"https://app.notion.com/p/{row_id.replace('-', '')}",
                    "title": report.title,
                    "date": report.date,
                    "commit_count": report.commit_count,
                    "properties": mapped_props,
                    "antislop_score": score_payload,
                    "diff": diff_info,
                }
            created = json.loads(
                server.notion_create_page(
                    target_blk["id"],
                    title=report.title,
                    markdown=report.markdown,
                    properties=mapped_props,
                )
            )
            return {
                "action": "created",
                "target_kind": "database",
                "database_id": target_blk["id"],
                "page_id": created["id"],
                "url": created["url"],
                "title": report.title,
                "date": report.date,
                "commit_count": report.commit_count,
                "properties": mapped_props,
                "antislop_score": score_payload,
            }

        # Plain-page mode: match child subpage by exact title for idempotent updates.
        child_ids = target_blk.get("content") or []
        children = notion.get("block", child_ids) if child_ids else {}
        for cid in child_ids:
            child = children.get(cid)
            if (
                child
                and child.get("alive") is not False
                and child.get("type") == "page"
                and server.title_of(child) == report.title
            ):
                diff_info = json.loads(server.notion_sync_page(cid, report.markdown))
                return {
                    "action": "updated",
                    "target_kind": "page",
                    "page_id": cid,
                    "url": f"https://app.notion.com/p/{cid.replace('-', '')}",
                    "title": report.title,
                    "date": report.date,
                    "commit_count": report.commit_count,
                    "antislop_score": score_payload,
                    "diff": diff_info,
                }
        created = json.loads(server.notion_create_page(target_blk["id"], title=report.title, markdown=report.markdown))
        return {
            "action": "created",
            "target_kind": "page",
            "page_id": created["id"],
            "url": created["url"],
            "title": report.title,
            "date": report.date,
            "commit_count": report.commit_count,
            "antislop_score": score_payload,
        }
