"""Unit tests for Stage 8 advanced evaluation modules."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import EvidenceStore
from evaluation.adversarial_tests import run_adversarial_suite
from evaluation.data_quality import run_data_quality_audit
from evaluation.regression import compare_outputs
from evaluation.report_generator import generate_comprehensive_report
from evaluation.statistical_validation import run_statistical_validation


class AdvancedEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")

    def test_data_quality_audit_and_adversarial_suite(self) -> None:
        dq = run_data_quality_audit(self.store)
        self.assertTrue(dq["passed"])
        self.assertEqual(dq["requests_checked"], 500)

        adv = run_adversarial_suite(self.store)
        self.assertEqual(adv["passed"], adv["total"])
        self.assertEqual(adv["failed"], 0)

    def test_statistical_validation_monte_carlo(self) -> None:
        stat = run_statistical_validation(seed=42)
        self.assertTrue(stat["passed"])
        self.assertTrue(stat["bayesian_shrinkage_verified"])

    def test_regression_and_report_generator(self) -> None:
        reg = compare_outputs(ROOT / "output.csv", ROOT / "output.csv")
        self.assertEqual(reg["exact_allocation_matches"], 500)

        with tempfile.TemporaryDirectory() as tmpdir:
            report_path = Path(tmpdir) / "report.md"
            summary = generate_comprehensive_report(ROOT, output_md=report_path)
            self.assertTrue(report_path.is_file())
            self.assertEqual(summary["adversarial"]["failed"], 0)
            self.assertEqual(summary["optimization"]["constraint_violations"], 0)


if __name__ == "__main__":
    unittest.main()
