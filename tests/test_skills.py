"""Keep the skills honest: valid frontmatter, and only CLI commands that exist."""

from __future__ import annotations

import re

import pytest

from conftest import ROOT

SKILLS = ["release-plan", "release-run", "release-status", "release-rollback", "release-postmortem"]
COMMANDS = {"init", "plan", "run", "resume", "status", "approve", "deny", "pause",
            "rollback", "report"}


@pytest.mark.parametrize("name", SKILLS)
def test_skill_frontmatter_and_commands(name):
    text = (ROOT / ".claude" / "skills" / name / "SKILL.md").read_text()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert match, "SKILL.md must start with YAML frontmatter"
    fields = dict(line.split(": ", 1) for line in match.group(1).splitlines() if ": " in line)
    assert fields.get("name") == name
    assert len(fields.get("description", "")) > 40
    used = set(re.findall(r"(?:^|`)\s*releaseflow ([a-z]+)", text, re.M))
    assert used, "a skill should drive the CLI"
    assert used <= COMMANDS, f"unknown commands: {used - COMMANDS}"


def test_cli_offers_every_command():
    from releaseflow.cli import main
    for cmd in COMMANDS - {"init"}:
        with pytest.raises(SystemExit) as info:
            main([cmd, "--help"])
        assert info.value.code == 0
