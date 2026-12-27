"""Offline safety regressions for the scenario entry point."""

import io
import runpy
import sys
import unittest
from contextlib import redirect_stderr
from subprocess import CompletedProcess
from unittest.mock import patch

import detonate


class ScenarioSafetyTests(unittest.TestCase):
    def test_unsupported_namespace_fails_before_cluster_access(self):
        with (
            patch.object(sys, "argv", ["detonate.py", "--namespace", "another-team"]),
            patch("subprocess.run", side_effect=AssertionError("unexpected process")),
            self.assertRaisesRegex(RuntimeError, "playground"),
        ):
            detonate.main()

    def test_interrupted_cli_reports_residual_access(self):
        stderr = io.StringIO()
        with (
            patch.object(detonate.Runner, "from_args", side_effect=KeyboardInterrupt),
            patch("subprocess.run", side_effect=AssertionError("unexpected process")),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as exit_status,
        ):
            runpy.run_path(detonate.__file__, run_name="__main__")
        self.assertEqual(exit_status.exception.code, 130)
        self.assertIn("permissions and host changes may remain", stderr.getvalue())

    def test_concurrent_operator_keeps_their_debugger(self):
        runner = detonate.Runner(silent=True)
        theirs = "pod/node-debugger-another-operator"
        ours = "pod/node-debugger-this-run"
        for visible in [{theirs}, {theirs, ours}]:
            with self.subTest(visible=visible):
                present = set()

                def fake_client(argv, **kwargs):
                    payload = ""
                    if "debug" in argv:
                        present.update(visible)
                        payload = f"Creating debugging pod {ours.split('/')[1]} on node fixture-node."
                    elif "get" in argv and "pods" in argv:
                        payload = "\n".join(sorted(present))
                    else:
                        self.fail(f"Unexpected client operation after ambiguous lookup: {argv}")
                    return CompletedProcess(argv, 0, stdout=payload, stderr="")

                with (
                    patch.object(runner, "run", side_effect=fake_client),
                    patch("subprocess.run", side_effect=AssertionError("unexpected process")),
                    self.assertRaisesRegex(RuntimeError, "ownership"),
                ):
                    detonate.run_on_node(runner, "fixture-node", "true", timeout=1)
                self.assertIn(theirs, present)


if __name__ == "__main__":
    unittest.main()
