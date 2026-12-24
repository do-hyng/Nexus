"""Publisher for a protected vX.Y.Z tag. Pull only the tested main build."""

from pathlib import Path
import argparse
import json
import os
import re
import subprocess
import tempfile

from verify_release import ROOT, __version__, require, verify


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, encoding="utf8").strip()


def api(path):
    return json.loads(gh("api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"))


def number_from_subject(subject):
    match = re.fullmatch(
        r"(?:feat|fix|chore|docs|build|ci|test|refactor|perf|revert)(?:\([a-z0-9_-]+\))?!?: [A-Za-z][ -~]+ \(#([1-9][0-9]*)\)",
        subject,
    )
    require(match is not None, "The main commit needs its actual pull request number")
    return int(match[1])


def verify_main(sha):
    commit = api("commits/" + sha)
    number = number_from_subject(commit["commit"]["message"].splitlines()[0])
    pr = api("pulls/" + str(number))
    require(
        commit["sha"] == sha
        and pr["merged"]
        and pr["base"]["ref"] == "main"
        and pr["merge_commit_sha"] == sha,
        "The PR does not match this exact commit",
    )
    return number


def same_target(sha, tag):
    require(api("branches/main")["commit"]["sha"] == sha, "Release must point to the current main commit")
    require(api("commits/" + tag)["sha"] == sha, "The tag moved")


def release(sha, tag):
    require(tag == "v" + __version__, "Use the version in nexus_desktop/__init__.py")
    require(
        os.environ.get("GITHUB_REF") in ("refs/heads/main", "refs/tags/" + tag),
        "Use main or the exact release tag",
    )
    require(os.environ.get("GITHUB_REPOSITORY") == "do-hyng/Nexus", "Only the upstream repository publishes")
    same_target(sha, tag)
    number = verify_main(sha)
    runs = api("actions/workflows/ci.yml/runs?event=push&branch=main&head_sha=" + sha)["workflow_runs"]
    require(
        runs and runs[0]["conclusion"] == "success" and runs[0]["head_sha"] == sha,
        "No successful main CI run for this tag",
    )
    run = runs[0]
    jobs = api(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    require(
        any(x["name"] == "check" and x["conclusion"] == "success" for x in jobs), "Missing required check"
    )
    artifact = f"windows-{sha}-{run['run_attempt']}"
    duplicates = [r for r in api("releases?per_page=100") if r["tag_name"] == tag]
    require(not duplicates, "A draft or release already exists. Inspect it without overwriting files.")
    notes = ROOT / "docs" / "releases" / (tag + ".md")
    require(notes.is_file(), "Release notes are missing")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        gh("run", "download", str(run["id"]), "--name", artifact, "--dir", tmp)
        hashes = verify(dest, tag)
        same_target(sha, tag)
        gh(
            "release",
            "create",
            tag,
            "--draft",
            "--verify-tag",
            "--target",
            sha,
            "--title",
            f"Nexus v{__version__}",
            "--notes-file",
            str(notes),
            *[str(dest / f) for f in hashes],
        )
        drafts = [r for r in api("releases?per_page=100") if r["tag_name"] == tag and r["draft"]]
        require(len(drafts) == 1, "Missing draft")
        assets = api(f"releases/{drafts[0]['id']}/assets")
        require(
            {a["name"]: a.get("digest") for a in assets} == {k: "sha256:" + v for k, v in hashes.items()}
            and all(a["state"] == "uploaded" for a in assets),
            "GitHub asset digests differ. Draft retained.",
        )
        same_target(sha, tag)
        gh("release", "edit", tag, "--draft=false", "--latest")
        print(f"Published {tag} for PR #{number} from verified CI run {run['id']}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--tag")
    params = p.parse_args()
    actual = os.environ["GITHUB_SHA"]
    require(bool(re.fullmatch("[a-f0-9]{40}", actual)), "Invalid SHA")
    if params.tag:
        release(actual, params.tag)
    else:
        print("Verified merged PR", verify_main(actual))
