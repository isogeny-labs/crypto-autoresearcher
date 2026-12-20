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
HOSTED_ONLY = ("${{ github.event_name == 'push' && "
               "contains(vars.CRYPTO_EKS_WORKFLOWS, '|a.yml|') "
               "&& 'crypto-eks-linux' || 'ubuntu-latest' }}")
GUARD = ("(github.event_name == 'push' || ((github.event_name == 'pull_request' "
         "|| github.event_name == 'pull_request_target') "
         "&& github.event.pull_request.head.repo.full_name == github.repository))")
GUARDED = "${{ %s && (vars.RUNS_ON || 'wrx90') || 'ubuntu-latest' }}" % GUARD


class Classify(unittest.TestCase):
    def test_bare_hosted_labels_are_rejected(self):
        for label in ("ubuntu-latest", "ubuntu-24.04", "ubuntu-24.04-arm",
                      "ubuntu-22.04", "macos-14", "macos-latest",
                      "macos-15-intel", "windows-latest", "windows-2022"):
            self.assertEqual(mod.classify(label), "bare", label)

    def test_quoted_bare_hosted_labels_are_rejected(self):
        self.assertEqual(mod.classify("'ubuntu-latest'"), "bare")
        self.assertEqual(mod.classify('"macos-14"'), "bare")

    def test_inline_comment_does_not_hide_a_bare_label(self):
        self.assertEqual(mod.classify("ubuntu-latest # temporary"), "bare")
        self.assertEqual(mod.classify("'ubuntu-latest'  # why"), "bare")

    def test_flow_sequence_does_not_hide_a_bare_label(self):
        self.assertEqual(mod.classify("[ubuntu-latest]"), "bare")
        self.assertEqual(mod.classify("[self-hosted, ubuntu-latest]"), "bare")

    def test_self_hosted_flow_sequence_passes(self):
        self.assertEqual(mod.classify("[self-hosted, Linux, X64, kata-kvm]"), "ok")

    def test_expression_with_no_condition_is_a_bare_label(self):
        self.assertEqual(mod.classify("${{ 'ubuntu-latest' }}"), "bare")

    def test_expression_whose_only_route_is_hosted(self):
        self.assertEqual(mod.classify(HOSTED_ONLY), "hosted-only")

    def test_self_hosted_labels_pass(self):
        for label in (SELF_HOSTED, MAC, "wrx90", "crypto-eks-linux",
                      "crypto-gke-linux", "self-hosted", "isogeny-mac"):
            self.assertEqual(mod.classify(label), "ok", label)

    def test_hosted_fallback_is_reported_not_bare(self):
        self.assertEqual(mod.classify(FALLBACK), "fallback")

    def test_label_that_merely_contains_a_version_passes(self):
        self.assertEqual(mod.classify("ubuntu-pool"), "ok")
        self.assertEqual(mod.classify("wrx90-8"), "ok")

    def test_hash_inside_an_expression_is_not_a_comment(self):
        self.assertEqual(
            mod.classify("${{ vars.RUNS_ON || 'wrx90' }} # pinned"), "ok")


class ForkGuard(unittest.TestCase):
    """A pull_request_target event is not caught by an != 'pull_request' test."""

    OLD = ("${{ (github.event_name != 'pull_request' "
           "|| github.event.pull_request.head.repo.full_name == github.repository) "
           "&& (vars.RUNS_ON || 'wrx90') || 'ubuntu-latest' }}")

    def test_old_guard_is_rejected_for_a_public_repository(self):
        self.assertEqual(mod.classify(self.OLD, public=True), "unguarded")

    def test_allowlist_guard_is_accepted(self):
        self.assertEqual(mod.classify(GUARDED, public=True), "fallback")

    def test_unguarded_self_hosted_is_rejected_for_a_public_repository(self):
        self.assertEqual(mod.classify(SELF_HOSTED, public=True), "unguarded")
        self.assertEqual(mod.classify("wrx90", public=True), "unguarded")

    def test_guard_is_not_required_for_a_private_repository(self):
        self.assertEqual(mod.classify(SELF_HOSTED, public=False), "ok")


class Scan(unittest.TestCase):
    def _repo(self, body, exemptions=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        os.makedirs(os.path.join(root, ".github", "workflows"))
        with open(os.path.join(root, ".github", "workflows", "w.yml"), "w") as fh:
            fh.write(body)
        if exemptions is not None:
            with open(os.path.join(root, mod.EXEMPTIONS), "w") as fh:
                fh.write(exemptions)
        return root

    def test_main_fails_on_a_bare_hosted_label(self):
        root = self._repo("jobs:\n  a:\n    runs-on: ubuntu-latest\n")
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_main_fails_on_a_hosted_only_expression(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % HOSTED_ONLY)
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_main_passes_on_self_hosted(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_block_sequence_hosted_label_is_caught(self):
        root = self._repo("jobs:\n  a:\n    runs-on:\n      - ubuntu-latest\n")
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_block_sequence_self_hosted_passes(self):
        root = self._repo(
            "jobs:\n  a:\n    runs-on:\n      - self-hosted\n      - Linux\n")
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_fallback_passes_by_default_and_fails_under_strict(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % FALLBACK)
        self.assertEqual(mod.main(["--root", root]), 0)
        self.assertEqual(mod.main(["--root", root, "--strict"]), 1)

    def test_fork_guard_is_only_required_when_asked(self):
        root = self._repo("on:\n  pull_request:\njobs:\n  a:\n    runs-on: %s\n"
                          % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root]), 0)
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 1)

    def test_no_guard_needed_when_nothing_untrusted_can_trigger(self):
        root = self._repo("on:\n  push:\n    branches: [main]\njobs:\n"
                          "  a:\n    runs-on: %s\n" % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 0)

    def test_guard_in_the_job_if_satisfies_the_check(self):
        root = self._repo(
            "on:\n  pull_request:\njobs:\n  a:\n"
            "    if: ${{ %s }}\n    runs-on: %s\n" % (mod.FORK_GUARD, SELF_HOSTED))
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 0)

    def test_association_guard_in_the_job_if_satisfies_the_check(self):
        root = self._repo(
            "on:\n  issue_comment:\njobs:\n  a:\n"
            "    if: ${{ contains(fromJSON('[\"OWNER\"]'), "
            "github.event.comment.author_association) }}\n"
            "    runs-on: %s\n" % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 0)

    def test_comment_triggered_job_without_a_guard_is_rejected(self):
        root = self._repo("on:\n  issue_comment:\njobs:\n  a:\n"
                          "    runs-on: %s\n" % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 1)

    def test_multiline_expression_is_folded_before_classifying(self):
        root = self._repo(
            "on:\n  push:\njobs:\n  a:\n    runs-on: ${{ inputs.runner_label\n"
            "      || 'ubuntu-22.04' }}\n")
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_guarded_route_passes_fork_guard_check(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n" % GUARDED)
        self.assertEqual(mod.main(["--root", root, "--require-fork-guard"]), 0)

    def test_commented_out_runs_on_is_ignored(self):
        root = self._repo("jobs:\n  a:\n    runs-on: %s\n# runs-on: ubuntu-latest\n"
                          % SELF_HOSTED)
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_an_exempt_path_is_reported_but_does_not_fail(self):
        root = self._repo("jobs:\n  a:\n    runs-on: ubuntu-latest\n",
                          exemptions="# known gap\n.github/workflows/w.yml\n")
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_empty_checkout_fails_closed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assertEqual(mod.main(["--root", tmp.name]), 1)
        self.assertEqual(mod.main(["--root", tmp.name, "--allow-empty"]), 0)


if __name__ == "__main__":
    unittest.main()


class SequenceGuard(unittest.TestCase):
    def test_self_hosted_sequence_is_unguarded_in_a_public_repository(self):
        self.assertEqual(
            mod.classify("[self-hosted, Linux, X64, kata-kvm]", public=True),
            "unguarded")

    def test_self_hosted_sequence_is_fine_in_a_private_repository(self):
        self.assertEqual(
            mod.classify("[self-hosted, Linux, X64, kata-kvm]"), "ok")


class Triggers(unittest.TestCase):
    def test_permissions_issues_write_is_not_an_issues_trigger(self):
        text = ("on:\n  schedule:\n    - cron: \"0 6 * * *\"\n"
                "  workflow_dispatch:\n\npermissions:\n  contents: write\n"
                "  issues: write\n")
        self.assertEqual(mod.workflow_triggers(text),
                         {"schedule", "workflow_dispatch"})

    def test_inline_on_list_is_read(self):
        self.assertEqual(mod.workflow_triggers("on: [push, pull_request]\n"),
                         {"push", "pull_request"})


class PolicyWorkflowInvocation(unittest.TestCase):
    """The gate is only worth having if CI can actually run it.

    A `run:` written as a plain scalar with a `\\` line continuation folds to
    one line with the backslash intact, so the gate was handed `\\` as an
    argument and argparse exited 2 -- a red check that never scanned anything.
    """

    def _policy_files(self):
        root = os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
        found = []
        for name in ("runner-policy.yml", "workflow-lint.yml"):
            path = os.path.join(root, ".github", "workflows", name)
            if os.path.exists(path):
                found.append(path)
        return found

    def test_gate_command_parses_to_a_valid_argv(self):
        import shlex
        try:
            import yaml
        except ImportError:
            self.skipTest("pyyaml not installed")
        checked = 0
        for path in self._policy_files():
            doc = yaml.safe_load(open(path, encoding="utf-8"))
            for job in (doc.get("jobs") or {}).values():
                for step in job.get("steps") or []:
                    run = step.get("run") or ""
                    if "check_runner_labels.py" not in run:
                        continue
                    for line in run.replace("\\\n", " ").splitlines():
                        if "check_runner_labels.py" not in line:
                            continue
                        args = shlex.split(line)
                        if len(args) < 2 or not args[1].endswith(
                                "check_runner_labels.py"):
                            continue  # e.g. `python3 -m unittest ... -p '...'`
                        self.assertNotIn("\\", args, "%s: stray continuation" % path)
                        self.assertEqual(args[0], "python3", args)
                        known = {"--root", ".", "--strict", "--allow-empty",
                                 "--require-fork-guard"}
                        for arg in args[2:]:
                            self.assertIn(arg, known,
                                          "%s: unexpected argument %r" % (path, arg))
                        checked += 1
        if not checked:
            self.skipTest("no policy workflow invokes the gate")


class MatrixIndirection(unittest.TestCase):
    def _repo(self, body):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, ".github", "workflows"))
        with open(os.path.join(tmp.name, ".github", "workflows", "w.yml"), "w") as fh:
            fh.write(body)
        return tmp.name

    def test_hosted_label_hidden_in_a_matrix_is_caught(self):
        root = self._repo(
            "on:\n  push:\njobs:\n  a:\n    strategy:\n      matrix:\n"
            "        os: [ubuntu-latest, macos-15]\n"
            "    runs-on: ${{ matrix.os }}\n")
        self.assertEqual(mod.main(["--root", root]), 1)

    def test_self_hosted_matrix_passes(self):
        root = self._repo(
            "on:\n  push:\njobs:\n  a:\n    strategy:\n      matrix:\n"
            "        os: [wrx90, crypto-gke-linux]\n"
            "    runs-on: ${{ matrix.os }}\n")
        self.assertEqual(mod.main(["--root", root]), 0)

    def test_matrix_include_form_is_read(self):
        root = self._repo(
            "on:\n  push:\njobs:\n  a:\n    strategy:\n      matrix:\n"
            "        include:\n          - { os: ubuntu-latest, cc: gcc }\n"
            "    runs-on: ${{ matrix.os }}\n")
        self.assertEqual(mod.main(["--root", root]), 1)
