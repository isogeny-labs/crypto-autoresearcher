#!/usr/bin/env python3
"""Fail if any workflow job targets a GitHub-hosted runner.

Runner policy (owner decision, 2026-12-20): jobs run on the self-hosted
fleets only -- `wrx90` by default, redirectable with the `RUNS_ON` repository
variable, or an EKS/GKE runner scale set. A bare hosted label such as
`runs-on: ubuntu-latest` is an error: it sends the job to GitHub's runners,
which this organization does not use.

Expressions that merely name a hosted label in a fallback branch, such as
`${{ github.event.repository.private && (vars.RUNS_ON || 'wrx90')
|| 'ubuntu-24.04' }}`, resolve to a self-hosted label in a private
repository, and in a public repository guard the self-hosted fleets\nagainst pull requests from forks. They are reported, and are errors\nunder --strict.

Stdlib only, so it runs in any repository without a pip install.
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import sys

HOSTED = re.compile(
    r"\b(?:ubuntu|macos|windows)-"
    r"(?:latest|\d+(?:\.\d+)?)"
    r"(?:-arm|-large|-xlarge|-arm64)?\b"
)
RUNS_ON = re.compile(r"^(?P<indent>\s*)runs-on:[ \t]*(?P<value>.*?)[ \t]*$")
QUOTED = re.compile(r"^(['\"])(?P<inner>.*)\1$")


def workflow_files(root: str) -> list[str]:
    base = os.path.join(root, ".github", "workflows")
    return sorted(
        glob.glob(os.path.join(base, "*.yml"))
        + glob.glob(os.path.join(base, "*.yaml"))
    )


def classify(value: str) -> str:
    """Return 'bare', 'fallback' or 'ok' for a runs-on scalar."""
    if not value:
        return "ok"
    match = QUOTED.match(value)
    if match:
        value = match.group("inner")
    if "${{" in value:
        return "fallback" if HOSTED.search(value) else "ok"
    return "bare" if HOSTED.fullmatch(value.strip()) else "ok"


def scan(paths: list[str]) -> tuple[list[str], list[str]]:
    bare, fallback = [], []
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                match = RUNS_ON.match(line.rstrip("\n"))
                if not match:
                    continue
                value = match.group("value")
                if value.startswith("#"):
                    continue
                verdict = classify(value)
                where = "%s:%d: %s" % (path, number, value)
                if verdict == "bare":
                    bare.append(where)
                elif verdict == "fallback":
                    fallback.append(where)
    return bare, fallback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="repository root")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="also fail on expressions with a hosted fallback branch",
    )
    args = parser.parse_args(argv)

    paths = workflow_files(args.root)
    if not paths:
        print("check_runner_labels: no workflows under %s/.github/workflows" % args.root)
        return 0

    bare, fallback = scan(paths)

    print("check_runner_labels: %d workflow file(s) scanned" % len(paths))
    if bare:
        print("\nERROR: %d job(s) target a GitHub-hosted runner directly." % len(bare))
        print("Use ${{ vars.RUNS_ON || 'wrx90' }} (Linux) or the MACOS_RUNS_ON")
        print("expression (macOS) instead. See .github/actionlint.yaml.\n")
        for item in bare:
            print("  " + item)
    if fallback:
        head = "ERROR" if args.strict else "note"
        print(
            "\n%s: %d job(s) name a hosted label only in a fallback branch, "
            "reached when the guarding condition is false." % (head, len(fallback))
        )
        if args.strict:
            for item in fallback:
                print("  " + item)
    if not bare and not fallback:
        print("check_runner_labels: no GitHub-hosted runner label found.")

    return 1 if bare or (args.strict and fallback) else 0


if __name__ == "__main__":
    sys.exit(main())
