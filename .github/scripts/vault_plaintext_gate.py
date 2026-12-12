#!/usr/bin/env python3
"""Fail a branch that commits a vault path as plaintext.

Every non-bootstrap file in this repository is stored as AES-256-SIV
ciphertext (VAULT.md). `tools/vault/vaultctl.py verify` already proves that
invariant over a whole tree, but no workflow ran it, so plaintext records
accumulated on main unnoticed -- 6,897 files by 2026-12-04, including ledger
decisions, proposals and handoffs, in a public repository.  This gate is the
missing check.

IT NEEDS NO `KEY`.  Classifying a blob reads only its four-byte magic, so this
runs on any ref, in any fork, with no secret and without `cryptography`.  That
is deliberate: a gate that needs the deployment secret cannot run everywhere
the leak can happen.

SCOPE follows the repository's convention for whole-corpus checks.  The
existing backlog is DISCLOSED DEBT: reported exactly, never grown.  The gate
fails only on what a branch ADDS, because a check that is red for everyone is
a check everyone learns to ignore, and the first failure then masks the rest.
A branch that touches an already-plaintext file is reported, not failed: it
inherited that file, and fixing it needs the key the branch may not hold.

The rules come from vaultctl itself, so the bootstrap set is defined in exactly
one place.  If `.gitattributes` and vaultctl ever disagree, vaultctl is what
the filter actually applies, and so is what this gate must apply too.
"""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

VAULTCTL = Path("tools/vault/vaultctl.py")


class GateError(RuntimeError):
    """The gate could not establish the invariant either way."""


def load_vaultctl(repo: Path):
    """Import the vault's own classifier so the exempt set has one definition."""
    script = repo / VAULTCTL
    if not script.is_file():
        raise GateError(
            f"{VAULTCTL} is missing from the checkout; the gate cannot classify "
            "paths without it (add it to the job's sparse-checkout)"
        )
    spec = importlib.util.spec_from_file_location("_vaultctl_for_gate", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("_is_plaintext_path", "is_ciphertext", "_is_lfs_pointer"):
        if not hasattr(module, name):
            raise GateError(f"{VAULTCTL} has no {name}; the gate and the filter have drifted")
    return module


def _git(repo: Path, *args: str, binary: bool = False):
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=False
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise GateError(f"git {' '.join(args)} failed: {detail or 'unknown error'}")
    return result.stdout if binary else result.stdout.decode("utf-8", "surrogateescape")


def tree_blobs(repo: Path, ref: str) -> dict[str, tuple[str, str]]:
    """Map path -> (mode, oid) for every blob in `ref`."""
    raw = _git(repo, "ls-tree", "-r", "-z", "--full-tree", ref, binary=True)
    blobs: dict[str, tuple[str, str]] = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        mode, kind, oid = meta.split(b" ")
        if kind == b"blob":
            blobs[path.decode("utf-8", "surrogateescape")] = (mode.decode(), oid.decode())
    return blobs


def changed_paths(repo: Path, base: str, ref: str) -> set[str]:
    """Paths added, copied, modified or renamed between `base` and `ref`."""
    raw = _git(
        repo, "diff", "--name-only", "-z", "--no-renames",
        "--diff-filter=ACMR", f"{base}...{ref}", binary=True,
    )
    return {p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p}


def leaked(repo: Path, blobs: dict[str, tuple[str, str]], vc, candidates=None) -> list[str]:
    """Paths in `blobs` that must be ciphertext but are not.

    Symlinks and submodules carry no file content, and LFS pointers are
    plaintext by a `filter=lfs` rule that overrides the vault filter, so all
    three are exempt exactly as `vaultctl verify` treats them.
    """
    wanted = sorted(blobs if candidates is None else (p for p in candidates if p in blobs))
    inspect = [p for p in wanted
               if blobs[p][0] not in ("160000", "120000") and not vc._is_plaintext_path(p)]
    if not inspect:
        return []
    found: list[str] = []
    with subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as batch:
        assert batch.stdin and batch.stdout
        try:
            for path in inspect:
                batch.stdin.write(blobs[path][1].encode() + b"\n")
                batch.stdin.flush()
                header = batch.stdout.readline().split()
                if len(header) < 3 or header[1] == b"missing":
                    raise GateError(f"cannot read the committed object for {path}")
                size = int(header[2])
                data = batch.stdout.read(size)
                batch.stdout.read(1)  # trailing LF
                if not vc._is_lfs_pointer(data) and not vc.is_ciphertext(data):
                    found.append(path)
        finally:
            # Closing stdin lets git exit; Popen as a context manager then closes
            # stdout and reaps it, so a long run cannot accumulate descriptors.
            batch.stdin.close()
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="repository to inspect")
    parser.add_argument("--ref", default="HEAD", help="ref under test")
    parser.add_argument("--base", help="comparison ref; without it the whole tree is reported")
    parser.add_argument("--max-report", type=int, default=40)
    args = parser.parse_args(argv)
    repo = Path(args.repo)

    try:
        vc = load_vaultctl(repo)
        head = tree_blobs(repo, args.ref)
        if args.base is None:
            backlog = leaked(repo, head, vc)
            print(f"vault-gate: {args.ref} tracked={len(head)} plaintext={len(backlog)}")
            for path in backlog[: args.max_report]:
                print(f"vault-gate: PLAINTEXT {path}")
            if len(backlog) > args.max_report:
                print(f"vault-gate: ... and {len(backlog) - args.max_report} more")
            return 0

        touched = changed_paths(repo, args.base, args.ref)
        now = set(leaked(repo, head, vc, candidates=touched))
        if not now:
            print(f"vault-gate: OK -- {len(touched)} changed path(s), none committed as plaintext")
            return 0
        before = set(leaked(repo, tree_blobs(repo, args.base), vc, candidates=now))
        added = sorted(now - before)
        inherited = sorted(now & before)
        print(
            f"vault-gate: {len(touched)} changed path(s); plaintext added={len(added)} "
            f"inherited={len(inherited)}"
        )
        for path in inherited[: args.max_report]:
            print(f"vault-gate: still plaintext (pre-existing, not this branch) {path}")
        for path in added[: args.max_report]:
            print(f"vault-gate: PLAINTEXT ADDED {path}")
        if len(added) > args.max_report:
            print(f"vault-gate: ... and {len(added) - args.max_report} more")
        if added:
            print(
                "vault-gate: these paths must be AES-256-SIV ciphertext (VAULT.md). They are "
                "plaintext because this branch's Git had no vault clean filter: Git only fails "
                "closed once the filter is configured, and commits plaintext silently otherwise. "
                "Run `python3 tools/vault/vaultctl.py setup` with KEY set, then "
                "`git add --renormalize <paths>` and commit the ciphertext.",
            )
            return 1
        return 0
    except GateError as exc:
        print(f"vault-gate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
