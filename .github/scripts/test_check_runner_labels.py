"""Tests for check_runner_labels."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_runner_labels as mod  # noqa: E402

SELF_HOSTED = "${{ vars.RUNS_ON || 'wrx90' }}"
MAC = ("${{ fromJSON(vars.MACOS_RUNS_ON || "
       "'[\"self-hosted\",\"macOS\",\"isogeny-mac\"]') }}")
FALLBACK = ("${{ github.event.repository.private && "
            "(vars.RUNS_ON || 'wrx90') || 'ubuntu-24.04' }}")


class Classify(unittest.TestCase):
    def test_bare_hosted_labels_are_rejected(self):
        for label in ("ubuntu-latest", "ubuntu-24.04", "ubuntu-24.04-arm",
                      "ubuntu-22.04", "macos-14", "macos-latest",
                      "windows-latest", "windows-2022"):
            self.assertEqual(mod.classify(label), "bare", label)

    def test_quoted_bare_hosted_labels_are_rejected(self):
        self.assertEqual(mod.classify("'ubuntu-latest'"), "bare")
        self.assertEqual(mod.classify('"macos-14"'), "bare")

    def test_self_hosted_labels_pass(self):
        for label in (SELF_HOSTED, MAC, "wrx90", "crypto-eks-linux",
                      "crypto-gke-linux", "self-hosted", "isogeny-mac"):
            self.assertEqual(mod.classify(label), "ok", label)

    def test_hosted_fallback_is_reported_not_bare(self):
        self.assertEqual(mod.classify(FALLBACK), "fallback")

    def test_expression_without_hosted_label_passes(self):
        self.assertEqual(
            mod.classify("${{ vars.RUNS_ON || 'crypto-gke-linux' }}"), "ok")

    def test_label_that_merely_contains_a_version_passes(self):
        self.assertEqual(mod.classify("ubuntu-pool"), "ok")
        self.assertEqual(mod.classify("wrx90-8"), "ok")


class Scan(unittest.TestCase):
    def _repo(self, body):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, ".github", "workflows"))
        with open(os.path.join(root, ".github", "workflows", "w.yml"), "w") as fh:
            fh.write(body)
        return root

    def test_main_fails_on_a_bare_hosted_label(self):
        root = self._repo("jobs:\n  a:\n    runs-on: ubuntu-latest\n")
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_main_passes_on_self_hosted(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_fallback_passes_by_default_and_fails_under_strict(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % FALLBACK)
        self.assertEqual(mod.main(["--root", root]), 0)
        self.assertEqual(mod.main(["--root", root, "--strict"]), 1)

    def test_commented_out_runs_on_is_ignored(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n# runs-on: ubuntu-latest\n"
                          % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_missing_workflow_directory_is_not_an_error(self):
        self.assertEqual(mod.main(["--root", tempfile.mkdtemp()]), 0)


if __name__ == "__main__":
    unittest.main()
