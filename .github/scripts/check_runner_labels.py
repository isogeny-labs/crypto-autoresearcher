#!/usr/bin/env python3
"""Fail if any workflow job can reach a GitHub-hosted runner.

Runner policy (owner decision, 2026-12-20): jobs run on the self-hosted
fleets only -- `wrx90` by default, redirectable with the `RUNS_ON` repository
variable, or an EKS/GKE runner scale set.

Three things are errors:

* a bare hosted label, `runs-on: ubuntu-latest`;
* an expression with no self-hosted branch at all, so its only route is
  hosted, e.g. `${{ ... && 'crypto-eks-linux' || 'ubuntu-latest' }}`, which
  sends the job to GitHub whenever the scale-set condition is false;
* with --require-fork-guard, a self-hosted route in a public repository that
  any pull request from a fork can reach.

An expression that keeps a hosted label only as the fallback of a
self-hosted branch is reported, and is an error under --strict.

A path listed in .github/runner-policy-exemptions.txt (one path per line,
`#` comments allowed) is reported but never fails, so a known gap is visible
instead of silently passing.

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
    r"(?:-arm|-arm64|-intel|-large|-xlarge)?\b"
)
RUNS_ON = re.compile(r"^(?P<indent>[ \t]*)runs-on:(?P<rest>.*)$")
SEQ_ITEM = re.compile(r"^(?P<indent>[ \t]*)-[ \t]+(?P<item>.+?)[ \t]*$")
SELF_HOSTED = re.compile(r"vars\.RUNS_ON|wrx90|MACOS_RUNS_ON|self-hosted")
FORK_GUARD = "head.repo.full_name == github.repository"
EXEMPTIONS = ".github/runner-policy-exemptions.txt"


def strip_comment(value: str) -> str:
    """Drop a trailing YAML comment, keeping `#` inside quotes or ${{ }}."""
    out, quote, depth = [], None, 0
    index = 0
    while index < len(value):
        char = value[index]
        if quote:
            if char == quote:
                quote = None
            out.append(char)
        elif char in "'\"":
            quote = char
            out.append(char)
        elif value.startswith("${{", index):
            depth += 1
            out.append(value[index:index + 3])
            index += 3
            continue
        elif value.startswith("}}", index) and depth:
            depth -= 1
            out.append(value[index:index + 2])
            index += 2
            continue
        elif char == "#" and depth == 0 and (not out or out[-1] in " \t"):
            break
        else:
            out.append(char)
        index += 1
    return "".join(out).strip()


def unquote(value: str) -> str:
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def flow_items(value: str) -> list[str] | None:
    if not (value.startswith("[") and value.endswith("]")):
        return None
    return [unquote(part.strip()) for part in value[1:-1].split(",") if part.strip()]


def classify(value: str, public: bool = False,
             target_trigger: bool = False) -> str:
    """Return bare, hosted-only, unguarded, fallback or ok."""
    value = strip_comment(value)
    if not value:
        return "ok"

    items = flow_items(value)
    if items is not None:
        return "bare" if any(HOSTED.fullmatch(i) for i in items) else "ok"

    if "${{" in value:
        if not HOSTED.search(value):
            return ("unguarded" if public and not _guarded(value, target_trigger)
                    else "ok")
        # A hosted label inside an expression with no conditional at all is
        # just a hosted label spelled the long way.
        if not re.search(r"&&|\|\||\?", value):
            return "bare"
        if not SELF_HOSTED.search(value):
            return "hosted-only"
        return ("unguarded" if public and not _guarded(value, target_trigger)
                else "fallback")

    label = unquote(value)
    if HOSTED.fullmatch(label):
        return "bare"
    return ("unguarded" if public and SELF_HOSTED.search(label)
            else "ok")


# `github.event_name != 'pull_request'` is true for pull_request_target, which
# pairs a fork's code with the base repository's secrets, so a guard written
# that way short-circuits straight past the fork check.
BYPASS = re.compile(r"github\.event_name\s*!=\s*'pull_request'")


def _guarded(value: str, target_trigger: bool = False) -> bool:
    if not SELF_HOSTED.search(value):
        return True
    if FORK_GUARD not in value or BYPASS.search(value):
        return False
    if target_trigger and "pull_request_target" not in value:
        return False
    return True


def workflow_files(root: str) -> list[str]:
    base = os.path.join(root, ".github", "workflows")
    return sorted(
        glob.glob(os.path.join(base, "*.yml"))
        + glob.glob(os.path.join(base, "*.yaml"))
    )


def read_exemptions(root: str) -> set[str]:
    path = os.path.join(root, EXEMPTIONS)
    if not os.path.exists(path):
        return set()
    out = set()
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line)
    return out


def scan(paths: list[str], root: str, public: bool) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in paths:
        text = open(path, encoding="utf-8").read()
        lines = text.splitlines()
        target_trigger = re.search(r"^\s+pull_request_target:", text, re.M) is not None
        for number, line in enumerate(lines, start=1):
            match = RUNS_ON.match(line)
            if not match:
                continue
            value = match.group("rest").strip()
            if not value:
                # Block sequence: the labels are on the lines that follow.
                value = "[%s]" % ",".join(
                    SEQ_ITEM.match(nxt).group("item")
                    for nxt in lines[number:]
                    if SEQ_ITEM.match(nxt)
                    and len(SEQ_ITEM.match(nxt).group("indent"))
                    > len(match.group("indent"))
                ) if any(SEQ_ITEM.match(n) for n in lines[number:number + 1]) else ""
                if not value or value == "[]":
                    continue
            verdict = classify(value, public=public,
                               target_trigger=target_trigger)
            if verdict != "ok":
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                found.setdefault(verdict, []).append(
                    "%s:%d: %s" % (rel, number, value)
                )
    return found


LABELS = {
    "bare": "target a GitHub-hosted runner directly",
    "hosted-only": "have no self-hosted branch at all, so their only route is hosted",
    "unguarded": "expose a self-hosted runner to pull requests from forks",
    "fallback": "keep a hosted label as the fallback of a self-hosted branch",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="repository root")
    parser.add_argument("--strict", action="store_true",
                        help="also fail on hosted fallback branches")
    parser.add_argument("--require-fork-guard", action="store_true",
                        help="for a public repository: every self-hosted route "
                             "must be unreachable from a fork's pull request")
    parser.add_argument("--allow-empty", action="store_true",
                        help="do not fail when no workflow file is found")
    args = parser.parse_args(argv)

    paths = workflow_files(args.root)
    if not paths:
        print("check_runner_labels: no workflow file under "
              "%s/.github/workflows" % args.root)
        if args.allow_empty:
            return 0
        print("ERROR: nothing was scanned. If that is expected, pass "
              "--allow-empty; otherwise the checkout is incomplete.")
        return 1

    exempt = read_exemptions(args.root)
    found = scan(paths, args.root, public=args.require_fork_guard)
    print("check_runner_labels: %d workflow file(s) scanned" % len(paths))

    failing = {"bare", "hosted-only"}
    if args.require_fork_guard:
        failing.add("unguarded")
    if args.strict:
        failing.add("fallback")

    status = 0
    for verdict in ("bare", "hosted-only", "unguarded", "fallback"):
        items = found.get(verdict, [])
        if not items:
            continue
        live = [i for i in items if i.split(":", 1)[0] not in exempt]
        skipped = len(items) - len(live)
        fatal = verdict in failing and live
        head = "ERROR" if fatal else "note"
        print("\n%s: %d job(s) %s." % (head, len(items), LABELS[verdict]))
        if skipped:
            print("       %d exempt via %s." % (skipped, EXEMPTIONS))
        if fatal or verdict in ("bare", "hosted-only"):
            for item in live[:60]:
                print("  " + item)
            if len(live) > 60:
                print("  ... and %d more" % (len(live) - 60))
        if fatal:
            status = 1

    if not found:
        print("check_runner_labels: no GitHub-hosted runner label found.")
    if status:
        print("\nUse ${{ vars.RUNS_ON || 'wrx90' }} (Linux) or the MACOS_RUNS_ON")
        print("expression (macOS). See .github/actionlint.yaml.")
    return status


if __name__ == "__main__":
    sys.exit(main())
