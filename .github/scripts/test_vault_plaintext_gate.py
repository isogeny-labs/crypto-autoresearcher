"""Vault-gate regressions exercise real Git histories, with no KEY and no cryptography.

The gate must run wherever a leak can happen, which includes a fork with no
access to the deployment secret.  Every case below therefore builds a real
repository, commits real blobs, and never derives a key: `VLT1` + bytes stands
in for ciphertext, because the four-byte magic is all the classifier reads.
"""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "vault_plaintext_gate", Path(__file__).with_name("vault_plaintext_gate.py")
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

REPO_ROOT = Path(__file__).resolve().parents[2]
VAULTCTL = REPO_ROOT / "tools" / "vault" / "vaultctl.py"


class GateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="vault-gate-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "gate@example.invalid")
        self.git("config", "user.name", "gate")
        # The gate imports the real classifier, so the exempt set under test is
        # the one the filter actually applies.
        target = self.dir / "tools" / "vault"
        target.mkdir(parents=True)
        shutil.copy(VAULTCTL, target / "vaultctl.py")
        self.write("README.md", b"VLT1ciphertext-stand-in")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.dir), *args],
            capture_output=True, check=True, text=True,
        ).stdout

    def write(self, rel: str, data: bytes) -> None:
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def commit(self, rel: str, data: bytes, message: str = "change") -> None:
        self.write(rel, data)
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def run_gate(self, *extra: str) -> int:
        # -B and a fresh cwd: the gate must not depend on being run from the repo.
        return gate.main(["--repo", str(self.dir), "--ref", "HEAD", *extra])

    # -- what must fail -----------------------------------------------------

    def test_added_plaintext_record_fails(self):
        self.commit("ledger/decisions/DEC-20261206-aaaaaa.yaml", b"coordinator_decision:\n  id: X\n")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 1)

    def test_added_plaintext_source_fails(self):
        self.commit("tools/check_something.py", b"print('hi')\n")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 1)

    def test_empty_plaintext_file_fails(self):
        # An empty vault file is still 20 bytes of ciphertext (magic + SIV tag),
        # so a zero-byte blob at a vault path is a leak, not an exemption.
        self.commit("experiments/EXP-X-1/runs/.keep", b"")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 1)

    # -- what must pass -----------------------------------------------------

    def test_added_ciphertext_passes(self):
        self.commit("ledger/decisions/DEC-20261206-bbbbbb.yaml", b"VLT1\x00\x01\x02opaque")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 0)

    def test_bootstrap_paths_stay_plaintext(self):
        for rel in (
            "VAULT.md",
            ".gitignore",
            ".gitattributes",
            "experiments/EXP-X-1/.gitattributes",
            ".github/workflows/x.yml",
            ".artifacts/config.json",
            "experiments/EXP-X-1/.artifacts.json",
            ".codex/environments/environment.toml",
            "tools/vault/helper.py",
        ):
            with self.subTest(path=rel):
                self.commit(rel, b"plainly readable\n", f"add {rel}")
                self.assertEqual(self.run_gate("--base", "HEAD~1"), 0)

    def test_lfs_pointer_passes(self):
        pointer = (b"version https://git-lfs.github.com/spec/v1\n"
                   b"oid sha256:" + b"0" * 64 + b"\nsize 1\n")
        self.commit("experiments/EXP-X-1/runs/big.npy", pointer)
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 0)

    def test_inherited_leak_is_reported_not_failed(self):
        """A branch that edits a file it did not leak is not the branch at fault."""
        self.commit("ledger/decisions/DEC-20261206-cccccc.yaml", b"first: plaintext\n", "leak")
        base = self.git("rev-parse", "HEAD").strip()
        self.commit("ledger/decisions/DEC-20261206-cccccc.yaml", b"second: plaintext\n", "edit")
        self.assertEqual(self.run_gate("--base", base), 0)

    def test_symlink_is_exempt(self):
        os.symlink("README.md", self.dir / "link-to-readme")
        self.git("add", "-A")
        self.git("commit", "-qm", "symlink")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 0)

    def test_deletion_only_branch_passes(self):
        self.commit("ledger/decisions/DEC-20261206-dddddd.yaml", b"VLT1opaque", "add")
        (self.dir / "ledger/decisions/DEC-20261206-dddddd.yaml").unlink()
        self.git("add", "-A")
        self.git("commit", "-qm", "delete")
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 0)

    # -- reporting and failure modes ----------------------------------------

    def test_whole_tree_report_never_fails_the_build(self):
        """Without --base the gate reports the backlog; it does not gate on it."""
        self.commit("ledger/decisions/DEC-20261206-eeeeee.yaml", b"plaintext\n")
        self.assertEqual(self.run_gate(), 0)

    def test_missing_vaultctl_is_an_error_not_a_pass(self):
        (self.dir / "tools" / "vault" / "vaultctl.py").unlink()
        self.assertEqual(self.run_gate("--base", "HEAD~1"), 2)

    def test_unknown_ref_is_an_error_not_a_pass(self):
        self.assertEqual(
            gate.main(["--repo", str(self.dir), "--ref", "refs/heads/nope", "--base", "HEAD"]), 2
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
