"""Read release metadata or record a verified revision as an annotated local tag."""

import argparse
from dataclasses import dataclass
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = r"[1-9][0-9]{3}\.(?:0[1-9]|1[0-2])\.[1-9][0-9]*"
TAG = re.compile("v(" + VERSION + ")")


@dataclass(frozen=True)
class Release:
    version: str
    build: int

    @property
    def label(self):
        return f"Input Keel {self.version} · Build {self.build}"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def tags(repo, *args):
    # Sort the numeric components independently of the user's Git sort options.
    names = git(repo, "tag", "--list", *args).splitlines()
    return sorted((name for name in names if TAG.fullmatch(name)),
                  key=lambda name: tuple(map(int, name[1:].split("."))))


def record(repo, names):
    if not names:
        return Release("unreleased", 0)
    tag = names[-1]
    subject = git(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}")
    match = re.fullmatch(rf"Input Keel {re.escape(tag[1:])} · Build ([1-9][0-9]*)", subject)
    if not match or git(repo, "cat-file", "-t", tag) != "tag":
        raise ValueError(f"Invalid release tag {tag}")
    return Release(tag[1:], int(match[1]))


def current(repo=ROOT):
    if (repo / ".git").exists():
        names = tags(repo)
        return record(repo, tags(repo, "--merged", "HEAD") if names else [])
    manifest = repo / "RELEASE.json"
    if not manifest.is_file():
        return Release("unreleased", 0)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not re.fullmatch(VERSION, data["version"]) or type(data["build"]) is not int or data["build"] < 1:
        raise ValueError("Invalid RELEASE.json")
    return Release(data["version"], data["build"])


def finalize(repo, today, expected_head=None):
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    fd = os.open(common, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        head = git(repo, "rev-parse", "HEAD")
        if expected_head and head != expected_head:
            raise ValueError("HEAD changed during verification")
        if git(repo, "status", "--porcelain"):
            raise ValueError("The release requires a clean checkout")
        names = tags(repo)
        previous = record(repo, names)
        if (previous.build != len(names) or names != tags(repo, "--merged", head)
                or git(repo, "rev-parse", "--is-shallow-repository") == "true"):
            raise ValueError("The release requires the full official tag history")
        if tags(repo, "--points-at", head):
            raise ValueError("This revision is already released")
        month = today.strftime("%Y.%m")
        if previous.build and month < previous.version[:7]:
            raise ValueError("The release date is earlier than the last release")
        sequence = int(previous.version.split(".")[-1]) + 1 if previous.version[:7] == month else 1
        result = Release(f"{month}.{sequence}", previous.build + 1)
        git(repo, "tag", "-a", f"v{result.version}", head, "-m", result.label)
        return result
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("version", "manifest", "finalize"))
    args = parser.parse_args()
    if args.command == "finalize":
        head = git(ROOT, "rev-parse", "HEAD")
        subprocess.run(["make", "check"], cwd=ROOT, check=True)
        subprocess.run([sys.executable, "-B", "tools/install.py", "--check"], cwd=ROOT, check=True)
        print(finalize(ROOT, date.today(), head).label)
    else:
        release = current()
        if args.command == "manifest":
            if release.build < 1:
                raise ValueError("A distribution manifest requires an official tag")
            print(json.dumps({"version": release.version, "build": release.build}, indent=2))
        else:
            print(release.label)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"input-keel: {error}")
