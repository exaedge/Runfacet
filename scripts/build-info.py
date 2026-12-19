#!/usr/bin/env python3
"""Stamp the Web and macOS packages with their version and build identity."""

import argparse
import fcntl
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile
import tomllib
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ("stable", "internal", "test")
META_NAME = "runfacet-build"


def product_version():
    with (ROOT / "pyproject.toml").open("rb") as project:
        version = tomllib.load(project)["project"]["version"]
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("The Runfacet version must be MAJOR.MINOR.PATCH.")
    return version


def valid_number(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None


def next_local_number():
    directory = ROOT / "build"
    directory.mkdir(exist_ok=True)
    counter = directory / "runfacet-build-number"
    with (directory / "runfacet-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = counter.read_text(encoding="ascii").strip() if counter.exists() else "0"
        if previous != "0" and not valid_number(previous):
            raise ValueError("Invalid local Runfacet build counter.")
        number = str(int(previous) + 1)
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=directory, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            try:
                temporary.write(number + "\n")
                temporary.close()
                temporary_path.replace(counter)
            finally:
                temporary_path.unlink(missing_ok=True)
    return number


def git_output(*arguments):
    try:
        return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def new_build(channel):
    revision = git_output("rev-parse", "--short=7", "HEAD")
    # Regenerating checked-in browser assets alone does not change the source provenance.
    changes = git_output("status", "--porcelain", "--untracked-files=normal", "--", ".",
                         ":(exclude)src/agent_usage_insights/static",
                         ":(exclude)frontend/public/third-party-notices.html")
    number = os.environ.get("RUNFACET_BUILD_NUMBER")
    if number is not None and not valid_number(number):
        raise ValueError("RUNFACET_BUILD_NUMBER must be a positive integer.")
    return dict(version=product_version(), number=number or next_local_number(),
                revision=revision, channel=channel, dirty=bool(changes))


class BuildMetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "meta" and fields.get("name") == META_NAME:
            self.values.append(fields.get("content") or "")


def existing_web_build(path):
    parser = BuildMetaParser()
    parser.feed(path.read_text(encoding="utf-8"))
    if len(parser.values) != 1:
        raise ValueError("Expected one Runfacet build identity. Regenerate the Web bundle with pnpm build.")
    info = json.loads(unquote(parser.values[0]))
    if (not isinstance(info, dict) or info.get("version") != product_version()
            or not valid_number(info.get("number")) or info.get("channel") not in CHANNELS
            or type(info.get("dirty")) is not bool):
        raise ValueError("Invalid or stale Runfacet Web build identity. Regenerate with pnpm build.")
    revision = info.get("revision")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{7,64}", revision)):
        raise ValueError("Invalid Runfacet build revision.")
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--reuse-web-build", type=Path)
    output.add_argument("--plist", type=Path)
    parser.add_argument("--default-channel", choices=CHANNELS, default="internal")
    args = parser.parse_args()
    channel = os.environ.get("RUNFACET_CHANNEL", args.default_channel)
    if channel not in CHANNELS:
        parser.error("RUNFACET_CHANNEL must be stable, internal, or test.")

    try:
        info = existing_web_build(args.reuse_web_build) if args.reuse_web_build else new_build(channel)
        if args.plist:
            plist = plistlib.loads(args.plist.read_bytes())
            plist.update(CFBundleShortVersionString=info["version"], CFBundleVersion=info["number"],
                         RunfacetBuildRevision=info["revision"] or "", RunfacetBuildChannel=info["channel"],
                         RunfacetBuildDirty=info["dirty"])
            args.plist.write_bytes(plistlib.dumps(plist, sort_keys=False))
        else:
            print(json.dumps(info, separators=(",", ":")))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
