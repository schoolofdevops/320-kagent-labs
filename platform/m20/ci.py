"""Onboard Payments and exercise a local, committed-data CI review."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

LABS = Path(__file__).resolve().parents[2]
CHECKPOINT = LABS / "m20/checkpoint.json"
MATRIX = LABS / "platform/m17/matrix.py"
CHECKOUT = {"repo": "checkout", "tool": "checkout-tool", "release": "checkout-42"}
PAYMENTS = {"repo": "payments", "tool": "payments-tool", "release": "payments-17"}
EXPECTED = 17
BASELINES = {
    "checkout": "2c3d56f8789fe6552c9678f338abde7cd7f1a933",
    "payments": "57c5731364d805a2379fb31356d3f987222cedab",
}
FAILURE = "444809bf46ea327caf780e51943f7d9f6b8bd740"


def git(repo, *args, date=None):
    env = {
        "PATH": os.defpath, "HOME": str(repo), "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "AgentHub Lab", "GIT_AUTHOR_EMAIL": "lab@example.invalid",
        "GIT_COMMITTER_NAME": "AgentHub Lab", "GIT_COMMITTER_EMAIL": "lab@example.invalid",
    }
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        env=env, text=True, stderr=subprocess.PIPE).strip()


def read_value(repo: Path, commit: str):
    """Compute the result from strictly validated data in a committed tree."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("commit must be a full SHA")
    data = json.loads(git(Path(repo).absolute(), "show", commit + ":app.json"))
    if (not isinstance(data, dict) or set(data) != {"left", "right"}
            or any(type(data[k]) is not int for k in ("left", "right"))):
        raise ValueError("invalid app data")
    return data["left"] + data["right"]


def write_json(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2)
        output.write("\n")


def onboard(core):
    if core.is_symlink() or not core.is_dir() or any(core.iterdir()):
        raise ValueError("core must be an existing empty directory")
    checkpoint = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
    if (not isinstance(checkpoint, dict) or type(checkpoint.get("version")) is not int
            or checkpoint != {"version": 1, "teams": {"checkout": CHECKOUT}}):
        raise ValueError("invalid checkpoint")
    teams = {"version": 1, "teams": {"checkout": CHECKOUT, "payments": PAYMENTS}}
    for name, data in (("checkout", {"left": 20, "right": 22}),
                       ("payments", {"left": 10, "right": 7})):
        repo = core / name
        repo.mkdir()
        git(repo, "init", "-q", "--template=" + str(repo))
        (repo / "app.json").write_text(json.dumps(data) + "\n", encoding="utf-8")
        git(repo, "add", "app.json")
        git(repo, "commit", "-q", "-m", "Initial application",
            date="2000-01-01T00:00:00+0000")
    write_json(core / "teams.json", teams)
    (core / ".m20-owned").write_text("AgentHub M20 checkpoint v1\n", encoding="utf-8")
    print("Onboarded checkout and payments from checkpoint v1.")


def access_request(core):
    access = core / "access"
    result = subprocess.run([sys.executable, "-B", str(MATRIX), str(access), "--verify"],
                            text=True, capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError("M17 access verification failed")
    evidence = json.loads((access / "matrix.json").read_text(encoding="utf-8"))
    receipts = evidence["tool_logs"]["payments"]
    own = [r for r in receipts if r["tool"] == "payments-tool"
           and r["target"] == "payments" and r["status"] == 200
           and r["release"] == "payments-17"]
    denied = [r for r in receipts if r["tool"] == "payments-tool"
              and r["target"] == "checkout" and r["status"] == 403
              and r["release"] is None]
    if len(own) != 1 or len(denied) != 1:
        raise ValueError("missing Payments access evidence")
    return own[0]["request_id"]


def validate_core(core, recovering=False):
    marker = core / ".m20-owned"
    if (core.is_symlink() or not core.is_dir() or marker.is_symlink()
            or not marker.is_file()
            or marker.read_text(encoding="utf-8") != "AgentHub M20 checkpoint v1\n"):
        raise ValueError("core is not an owned M20 directory")
    inventory = json.loads((core / "teams.json").read_text(encoding="utf-8"))
    if (not isinstance(inventory, dict) or type(inventory.get("version")) is not int
            or inventory != {"version": 1, "teams": {"checkout": CHECKOUT, "payments": PAYMENTS}}):
        raise ValueError("invalid team inventory")
    if not recovering:
        if any((core / name).exists() or (core / name).is_symlink()
               for name in ("ci.json", "reviews.json")):
            raise ValueError("exercise evidence already exists")
    for name, data in (("checkout", {"left": 20, "right": 22}),
                       ("payments", {"left": 10, "right": 8 if recovering else 7})):
        candidate = core / name
        dotgit = candidate / ".git"
        app = candidate / "app.json"
        if (candidate.is_symlink() or not candidate.is_dir()
                or dotgit.is_symlink() or not dotgit.is_dir()
                or app.is_symlink() or not app.is_file() or app.stat().st_nlink != 1):
            raise ValueError("invalid repository paths")
        if (Path(git(candidate, "rev-parse", "--show-toplevel")).resolve() != candidate.resolve()
                or Path(git(candidate, "rev-parse", "--absolute-git-dir")).resolve() != dotgit.resolve()
                or git(candidate, "rev-parse", "HEAD") !=
                (FAILURE if recovering and name == "payments" else BASELINES[name])
                or git(candidate, "rev-list", "--count", "--all") !=
                ("2" if recovering and name == "payments" else "1")
                or git(candidate, "status", "--porcelain")
                or git(candidate, "ls-tree", "HEAD") != "100644 blob "
                + git(candidate, "rev-parse", "HEAD:app.json") + "\tapp.json"
                or app.read_text(encoding="utf-8") != json.dumps(data) + "\n"
                or json.loads(git(candidate, "show", "HEAD:app.json")) != data):
            raise ValueError("repository is not a clean initial baseline")
    return access_request(core)


def exercise(core):
    request_id = validate_core(core)
    repo = core / "payments"
    if git(repo, "status", "--porcelain") or read_value(repo, git(repo, "rev-parse", "HEAD")) != EXPECTED:
        raise ValueError("payments repository is not at a clean baseline")
    rows, reviews = [], []

    def record(stage):
        commit = git(repo, "rev-parse", "HEAD")
        actual = read_value(repo, commit)
        passed = actual == EXPECTED
        rows.append(dict(stage=stage, commit=commit, release="payments-17",
                         expected=EXPECTED, actual=actual, passed=passed))
        reviews.append(dict(stage=stage, commit=commit, release="payments-17",
                            decision="approve" if passed else "block", request_id=request_id))
        print(f"{stage}: payments-17 expected={EXPECTED} actual={actual} "
              f"review={reviews[-1]['decision']} commit={commit}")

    record("baseline")
    (repo / "app.json").write_text('{"left": 10, "right": 8}\n', encoding="utf-8")
    git(repo, "add", "app.json")
    git(repo, "commit", "-q", "-m", "Seed incorrect payment result",
        date="2000-01-01T00:01:00+0000")
    record("failure")
    write_json(core / "ci.json", rows)
    write_json(core / "reviews.json", reviews)


def recover(core):
    request_id = validate_core(core, recovering=True)
    repo = core / "payments"
    paths = [core / "ci.json", core / "reviews.json"]
    if any(path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
           for path in paths):
        raise ValueError("missing or unsafe exercise evidence")
    rows, reviews = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    expected_rows = [
        dict(stage=stage, commit=commit, release="payments-17", expected=17,
             actual=actual, passed=passed)
        for stage, commit, actual, passed in (
            ("baseline", BASELINES["payments"], 17, True),
            ("failure", FAILURE, 18, False))]
    expected_reviews = [
        dict(stage=row["stage"], commit=row["commit"], release="payments-17",
             decision="approve" if row["passed"] else "block", request_id=request_id)
        for row in expected_rows]
    if (json.dumps(rows, sort_keys=True) != json.dumps(expected_rows, sort_keys=True)
            or json.dumps(reviews, sort_keys=True) != json.dumps(expected_reviews, sort_keys=True)
            or read_value(repo, BASELINES["payments"]) != 17
            or read_value(repo, FAILURE) != 18
            or git(repo, "rev-parse", FAILURE + "^") != BASELINES["payments"]):
        raise ValueError("inconsistent exercise evidence")
    git(repo, "revert", "--no-edit", "HEAD", date="2000-01-01T00:02:00+0000")
    commit = git(repo, "rev-parse", "HEAD")
    actual = read_value(repo, commit)
    passed = actual == EXPECTED
    rows.append(dict(stage="recovery", commit=commit, release="payments-17",
                     expected=EXPECTED, actual=actual, passed=passed))
    reviews.append(dict(stage="recovery", commit=commit, release="payments-17",
                        decision="approve" if passed else "block", request_id=request_id))
    for path, data in zip(paths, (rows, reviews)):
        with path.open("w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
    print(f"recovery: payments-17 expected={EXPECTED} actual={actual} "
          f"review={reviews[-1]['decision']} commit={commit}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("onboard", "exercise", "recover"))
    parser.add_argument("core", type=Path)
    args = parser.parse_args()
    try:
        {"onboard": onboard, "exercise": exercise, "recover": recover}[args.action](args.core.absolute())
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"ci: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
