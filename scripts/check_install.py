#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check the installed Aether Ledger writer without changing local state."""

from __future__ import annotations

import plistlib
import shutil
import sys
from pathlib import Path

from install_launchd import LABEL

REQUIRED_BINARIES = ("uv", "ccusage")


def installation_issues(home: Path = Path.home()) -> list[str]:
    issues = []
    for binary in REQUIRED_BINARIES:
        if shutil.which(binary) is None:
            issues.append(f"required command is missing: {binary}")

    node_name = home / ".config" / "token-activity" / "node_name"
    try:
        role = node_name.read_text(encoding="utf-8").strip()
    except OSError:
        role = ""
    if role not in {"work", "personal", "devbox"}:
        issues.append("node_name is missing or invalid")

    plist_path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    try:
        with plist_path.open("rb") as stream:
            plist = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException):
        issues.append("launchd agent is missing or invalid")
        return issues

    environment = plist.get("EnvironmentVariables", {})
    if any(key.startswith("MULTICA_") for key in environment):
        issues.append("retired Multica environment is installed; run make install")
    arguments = plist.get("ProgramArguments", [])
    if any(flag in arguments for flag in ("--include-statistics", "--include-multica-tasks")):
        issues.append("retired collection flags are installed; run make install")
    script = next((Path(arg) for arg in arguments if Path(arg).name == "sync_usage.py"), None)
    if script is None or script.name != "sync_usage.py" or not script.is_file():
        issues.append("launchd writer script is missing")
    return issues


def main() -> int:
    issues = installation_issues()
    if issues:
        for issue in issues:
            print(f"FAIL: {issue}", file=sys.stderr)
        return 1
    print("Installation checks passed; they do not verify a completed sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
