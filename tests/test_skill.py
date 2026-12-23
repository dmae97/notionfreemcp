import asyncio
import json
from pathlib import Path

import pytest

from notionfreemcp import antislop, cli, server, skills


def test_embedded_skill_loads_and_passes_dogfood_gate():
    content = skills.load_antislop_skill()
    assert content.startswith("---\n")
    assert "name: notionfreemcp-anti-ai-slop" in content
    meta = skills.antislop_skill_metadata()
    assert meta["id"] == "notionfreemcp/anti-ai-slop"
    assert meta["version"] == "1.0.0"
    assert len(meta["sha256"]) == 64

    score = antislop.score_text(content, min_score=40)
    assert score.passed, f"SKILL.md failed dogfood gate: {score.violations}"
    assert score.high_count == 0
    assert score.grade in {"A", "B"}


def test_export_skill_and_build_report_prompt(tmp_path: Path):
    dest = tmp_path / "exported-skill"
    written = skills.export_antislop_skill(dest)
    assert written == dest / "SKILL.md"
    assert written.read_text(encoding="utf-8") == skills.load_antislop_skill()

    with pytest.raises(FileExistsError):
        skills.export_antislop_skill(dest)

    overwritten = skills.export_antislop_skill(dest, overwrite=True)
    assert overwritten == written

    prompt_ko = skills.build_report_prompt(topic="일지 검증", lang="ko", min_score=45)
    assert "일지 검증" in prompt_ko
    assert "45/50" in prompt_ko
    assert "notionfreemcp-anti-ai-slop" in prompt_ko

    prompt_en = skills.build_report_prompt(topic="Daily log", lang="en", min_score=42)
    assert "Daily log" in prompt_en
    assert "42/50" in prompt_en


def test_cli_skill_subcommands(tmp_path: Path, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["skill", "show"])
    assert exc.value.code == 0
    assert "notionfreemcp-anti-ai-slop" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        cli.main(["skill", "info", "--json"])
    assert exc.value.code == 0
    info = json.loads(capsys.readouterr().out)
    assert info["version"] == "1.0.0"
    assert info["rule_count"] >= 35
    assert "S1" in info["rules_by_tier"]

    with pytest.raises(SystemExit) as exc:
        cli.main(["skill", "rules", "--lang", "ko", "--json"])
    assert exc.value.code == 0
    rules_data = json.loads(capsys.readouterr().out)
    assert all(r["lang"] in {"ko", "both"} for r in rules_data["rules"])

    export_dir = tmp_path / "cli-export"
    with pytest.raises(SystemExit) as exc:
        cli.main(["skill", "export", "--out", str(export_dir)])
    assert exc.value.code == 0
    exported = json.loads(capsys.readouterr().out)
    assert Path(exported["exported"]).exists()


def test_mcp_server_exposes_skill_tool_resources_and_prompt():
    tools = asyncio.run(server.mcp.list_tools())
    resources = asyncio.run(server.mcp.list_resources())
    prompts = asyncio.run(server.mcp.list_prompts())

    assert len(tools) == 16
    assert any(t.name == "notion_antislop_skill" for t in tools)
    assert {str(r.uri) for r in resources} == {
        skills.SKILL_RESOURCE_URI,
        skills.RULES_RESOURCE_URI,
    }
    assert any(p.name == "notion_antislop_report" for p in prompts)

    md_out = server.notion_antislop_skill(format="markdown")
    assert md_out.startswith("---\n")
    json_out = json.loads(server.notion_antislop_skill(format="json"))
    assert json_out["id"] == skills.SKILL_ID
    assert "skill_markdown" in json_out
    rules_out = json.loads(server.notion_antislop_skill(format="rules"))
    assert len(rules_out["rules"]) == len(antislop.RULE_CATALOG)
    prompt_out = server.notion_antislop_report(topic="weekly", lang="en", min_score=44)
    assert "weekly" in prompt_out and "44/50" in prompt_out
