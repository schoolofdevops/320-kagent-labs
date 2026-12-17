"""Create and inspect a small, isolated Git rollback fixture."""

import json
import os
from pathlib import Path
import subprocess


def _git(repo, *args, date=None):
    # Do not inherit repository selectors, configuration, credentials, or hooks.
    env = {
        "PATH": os.defpath,
        "HOME": str(repo),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "AgentHub Lab",
        "GIT_AUTHOR_EMAIL": "lab@example.invalid",
        "GIT_COMMITTER_NAME": "AgentHub Lab",
        "GIT_COMMITTER_EMAIL": "lab@example.invalid",
    }
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
         *args], env=env, text=True, stderr=subprocess.PIPE
    ).strip()


def read(repo: Path, commit: str) -> bool:
    """Read the strict agent configuration from a committed tree."""
    if not isinstance(commit, str) or not commit or commit.startswith("-") or ":" in commit:
        raise ValueError("invalid commit")
    value = json.loads(_git(Path(repo).absolute(), "show", f"{commit}:agent.json"))
    if (not isinstance(value, dict) or set(value) != {"lookup_release"}
            or type(value["lookup_release"]) is not bool):
        raise ValueError("invalid agent.json schema")
    return value["lookup_release"]


def revisions(repo: Path):
    """Yield baseline, regression and reverted commits from a new local repo."""
    repo = Path(repo).absolute()
    repo.mkdir()
    _git(repo, "init", "-q", "--template=" + str(repo))
    agent = repo / "agent.json"
    for stage, enabled, subject, date in (
        ("baseline", True, "Baseline: enable lookup_release tool", "2000-01-01T00:00:00+0000"),
        ("regression", False, "Disable lookup_release tool", "2000-01-01T00:01:00+0000"),
    ):
        agent.write_text(json.dumps({"lookup_release": enabled}) + "\n", encoding="utf-8")
        _git(repo, "add", "agent.json")
        _git(repo, "commit", "-q", "-m", subject, date=date)
        commit = _git(repo, "rev-parse", "HEAD")
        yield stage, commit, read(repo, commit)
    _git(repo, "revert", "--no-edit", "HEAD", date="2000-01-01T00:02:00+0000")
    commit = _git(repo, "rev-parse", "HEAD")
    yield "rollback", commit, read(repo, commit)
