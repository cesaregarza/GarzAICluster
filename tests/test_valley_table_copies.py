"""The plain definition that every situation of two copies of Valley Table is compared with, and where that runs."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_prometheus_config as validator  # noqa: E402
from verify_valley_table_copies import COPIES, NEW, OLD, Copy, Page, behind, stretch, unread  # noqa: E402

GOOD, LATE = Page(NEW, NEW, "still"), Page(NEW, OLD, "still")
FINE = Copy(True, True, GOOD)


class PlainDefinitionTests(unittest.TestCase):
    def test_it_says_what_is_known_of_two_copies(self) -> None:
        for what, second, counted, unread_copies, copies_behind in (
            ("both are fine", FINE, 2, 0, 0),
            ("a release has just begun, and the deployment is late", FINE, 1, 0, 0),
            ("the second page fails", Copy(True, False), 2, 1, None),
            ("the second page fails, and its numbers linger", Copy(True, False, GOOD), 2, 1, None),
            ("the second page isn't found, and the deployment counts only one", Copy(True, None), 1, 1, None),
            ("the deployment counts two, but only one is ready by name", Copy(False, True, GOOD), 2, 1, None),
            ("the second page lacks the newest edition", Copy(True, True, Page(None, NEW, "still")), 2, 1, None),
            ("the second page lacks the count of missing numbers", Copy(True, True, Page(NEW, NEW, None)), 2, 1, None),
            ("the second page has just lacked some numbers", Copy(True, True, Page(NEW, NEW, "rising")), 2, 1, None),
            ("the second copy serves the old edition", Copy(True, True, LATE), 2, 0, 1),
            ("the new edition never reached the second copy", Copy(True, True, Page(OLD, OLD, "still")), 2, 0, 1),
            ("the second copy is late but not ready", Copy(False, True, LATE), 1, 0, 0),
            ("the second copy is late, and nobody calls it ready or not ready", Copy(None, True, LATE), 2, None, None),
            ("the cluster has no numbers on any deployment", FINE, None, None, None),
        ):
            with self.subTest(what):
                self.assertEqual((unread((FINE, second), counted), behind((FINE, second), counted)), (unread_copies, copies_behind))

    def test_a_known_fault_counts_although_something_else_is_unknown(self) -> None:
        for unknown in (Copy(True, False), Copy(None, True, GOOD), Copy(None, None)):
            self.assertEqual(behind((Copy(True, True, LATE), unknown), 2), 1)

    def test_without_a_ready_copy_nothing_is_unread_and_nobody_knows_what_visitors_get(self) -> None:
        gone = Copy(False, False)
        for counted in (0, "gone"):
            self.assertEqual((unread((gone, gone), counted), behind((gone, gone), counted)), (0, None))

    def test_every_combination_of_what_can_be_known_is_there(self) -> None:
        self.assertEqual(len(set(COPIES)), 3 * (3 * 3 * 3 + 2 * 3))

    def test_a_stretch_has_a_number_for_each_minute_or_none(self) -> None:
        self.assertEqual([stretch(value) for value in (1, "still", "rising", None)], ["1x7", "5x7", "0+1x7", "_x8"])


class HostedRunTests(unittest.TestCase):
    """The validator starts the check. The chart job runs the validator for each environment, and only one has these values."""

    def validate(self, values: str, outcome: BaseException | None = None) -> list:
        """What the validator starts for these values, when everything before it passes."""
        steps = ("render_template", "extract_prometheus_config", "extract_rule_files", "load_rule_test_files",
                 "run_promtool_config", "run_promtool_rules", "run_promtool_rule_tests")
        for step in steps:
            self.enterContext(patch.object(validator, step))
        self.enterContext(patch.object(sys, "argv", ["validate_prometheus_config.py", "--values", values]))
        self.enterContext(patch("builtins.print"))
        with patch.object(validator.subprocess, "run", side_effect=outcome) as run:
            validator.main()
        return run.call_args_list

    def test_the_chart_job_validates_the_production_values_once(self) -> None:
        job = YAML(typ="safe").load(ROOT / ".github/workflows/ci.yaml")["jobs"]["prometheus-rules"]
        self.assertEqual([env["values"] for env in job["strategy"]["matrix"]["env"]].count(validator.DEFAULT_VALUES_FILE), 1)
        self.assertEqual(sum("validate_prometheus_config.py" in step.get("run", "") for step in job["steps"]), 1)

    def test_it_runs_once_for_the_production_values_with_a_limit_of_its_own(self) -> None:
        [(command, limits)] = self.validate(validator.DEFAULT_VALUES_FILE)
        self.assertEqual(command, ([sys.executable, str(ROOT / "scripts/verify_valley_table_copies.py")],))
        self.assertEqual(limits, {"check": True, "timeout": 300})

    def test_it_does_not_run_for_other_values(self) -> None:
        other = str(Path(validator.DEFAULT_CHART_DIR) / "values.yaml")
        self.assertTrue((ROOT / other).exists())
        self.enterContext(patch.object(Path, "exists", return_value=True))
        self.assertEqual(self.validate(other), [])

    def test_a_difference_and_a_check_that_takes_too_long_both_fail(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError):
            self.validate(validator.DEFAULT_VALUES_FILE, subprocess.CalledProcessError(1, "the check"))
        with self.assertRaisesRegex(SystemExit, "verify_valley_table_copies.py was stopped after 300 seconds"):
            self.validate(validator.DEFAULT_VALUES_FILE, subprocess.TimeoutExpired("the check", 300))


if __name__ == "__main__":
    unittest.main()
