import tempfile
import unittest
from pathlib import Path

from haql_closeout import loader
from haql_closeout.rules import (
    RULES,
    _classify_volume_col,
    _is_cum_col,
    _is_rate_col,
    _is_uptime_col,
    run_all,
)


def run_rules(csv_text, rule_ids=None):
    """Load a CSV and run the requested rules, returning issues by rule id."""
    d = Path(tempfile.mkdtemp())
    p = d / "input.csv"
    p.write_text(csv_text)
    rows, cols, sha = loader.load_csv(p)
    out = {}
    for rid, fn in RULES.items():
        if rule_ids and rid not in rule_ids:
            continue
        out[rid] = fn(rows, cols)
    return rows, cols, sha, out


SAMPLE = """well_id,date,on_stream_hrs,oil_bbl_per_d,water_bbl_per_d,gas_mcf_per_d,oil_cum_bbl
W1,2024-01-01,24,100,10,50,1000
W1,2024-01-02,24,100,10,50,1100
W1,2024-01-03,24,90,10,45,1180
"""


class TestLoader(unittest.TestCase):
    def test_load(self):
        rows, cols, sha = run_rules(SAMPLE)[:3]
        self.assertEqual(len(rows), 3)
        self.assertTrue(sha)

    def test_line_numbers_are_1_indexed_data_rows(self):
        rows, _, _ = run_rules(SAMPLE)[:3]
        self.assertEqual([r.line for r in rows], [2, 3, 4])


class TestColumnClassification(unittest.TestCase):
    """Column detection must work on token boundaries, not raw substrings."""

    def test_wi_substring_does_not_make_a_rate(self):
        # regression: a bare 'wi' substring test matched inside these,
        # inventing rate columns and false findings in CC002/CC006.
        # NB a standalone 'wi' token is a legitimate water-injection column.
        for col in ("producing_wells", "willow_count", "new_wells_drilled"):
            self.assertFalse(_is_rate_col(col), col)

    def test_wi_token_still_counts_as_injection(self):
        self.assertTrue(_is_rate_col("wi_bbl_per_d"))

    def test_real_rate_columns_detected(self):
        for col in ("oil_bbl_per_d", "gas_mcf_per_d", "water_bbl_per_d"):
            self.assertTrue(_is_rate_col(col), col)

    def test_cumulative_not_a_rate(self):
        self.assertFalse(_is_rate_col("oil_cum_bbl"))
        self.assertTrue(_is_cum_col("oil_cum_bbl"))

    def test_uptime_detected(self):
        self.assertTrue(_is_uptime_col("on_stream_hrs"))
        self.assertTrue(_is_uptime_col("uptime_pct"))

    def test_sold_columns_are_exclusive(self):
        # regression: 'oil_sold' matched BOTH branches and was double counted
        self.assertEqual(_classify_volume_col("oil_sold_bbl_per_d"), "sold")
        self.assertEqual(_classify_volume_col("oil_prod_bbl_per_d"), "produced")
        self.assertEqual(_classify_volume_col("oil_bbl_per_d"), "produced")
        self.assertIsNone(_classify_volume_col("oil_cum_bbl"))
        self.assertIsNone(_classify_volume_col("on_stream_hrs"))

    def test_disposition_is_a_disposition_not_production(self):
        # 'disp' was missing from the sold vocabulary, so disposition volume
        # was summed into production and inflated the produced side
        for col in ("DISP_OIL_BBL_PER_D", "oil_disposition_bbl", "FIELD_OIL_SOLD"):
            self.assertEqual(_classify_volume_col(col), "sold", col)

    def test_real_volve_columns_detected(self):
        """Volve uses BORE_*_VOL, not the haql-style *_per_d names."""
        for col in ("BORE_OIL_VOL", "BORE_GAS_VOL", "BORE_WAT_VOL", "BORE_WI_VOL"):
            self.assertTrue(_is_rate_col(col), col)

    def test_counts_are_not_rates(self):
        # a well count is not a volumetric rate, even with a phase/inj token
        self.assertFalse(_is_rate_col("active_wi_count"))
        self.assertFalse(_is_rate_col("producing_wells"))


class TestCC004FieldBalance(unittest.TestCase):
    """Every emitted finding must carry a non-zero source_row."""

    CSV = """well_id,date,oil_bbl_per_d,oil_sold_bbl_per_d
W1,2024-01-01,100,400
W1,2024-01-02,100,10
"""

    def test_detects_real_imbalance(self):
        _, _, _, out = run_rules(self.CSV, {"CC004_FIELD_BALANCE"})
        self.assertEqual(len(out["CC004_FIELD_BALANCE"]), 1)
        self.assertEqual(out["CC004_FIELD_BALANCE"][0].date, "2024-01-01")

    def test_sold_column_not_double_counted(self):
        """The bug: oil_sold was added to prod AND sold, hiding the finding.

        With double counting, prod = 100 + 400 = 500 and sold = 400, which is
        under the 1.5x threshold, so no finding was emitted at all.
        """
        _, _, _, out = run_rules(self.CSV, {"CC004_FIELD_BALANCE"})
        iss = out["CC004_FIELD_BALANCE"][0]
        self.assertAlmostEqual(iss.observed["produced"], 100.0)
        self.assertAlmostEqual(iss.observed["sold"], 400.0)

    def test_has_source_row(self):
        _, _, _, out = run_rules(self.CSV, {"CC004_FIELD_BALANCE"})
        iss = out["CC004_FIELD_BALANCE"][0]
        self.assertGreater(iss.source_row, 0)
        self.assertEqual(iss.context["anchor"], "first contributing sold row for this date")
        self.assertIn("oil_bbl_per_d", iss.context["produced_columns"])
        self.assertIn("oil_sold_bbl_per_d", iss.context["sold_columns"])

    def test_no_finding_when_sold_within_tolerance(self):
        csv_text = "well_id,date,oil_bbl_per_d,oil_sold_bbl_per_d\nW1,2024-01-01,100,120\n"
        _, _, _, out = run_rules(csv_text, {"CC004_FIELD_BALANCE"})
        self.assertEqual(out["CC004_FIELD_BALANCE"], [])

    def test_no_finding_without_both_sides(self):
        """Never infer a balance from production alone."""
        csv_text = "well_id,date,oil_bbl_per_d\nW1,2024-01-01,100\n"
        _, _, _, out = run_rules(csv_text, {"CC004_FIELD_BALANCE"})
        self.assertEqual(out["CC004_FIELD_BALANCE"], [])


class TestCC003DateContinuity(unittest.TestCase):
    CSV = (
        "well_id,date,oil_bbl_per_d\n"
        "W1,2024-01-01,100\n"
        "W1,2024-01-02,100\n"
        "W1,2024-01-03,100\n"
        "W1,2024-01-04,100\n"
        "W1,2024-01-15,100\n"
        "W1,2024-01-16,100\n"
    )

    def test_detects_gap(self):
        _, _, _, out = run_rules(self.CSV, {"CC003_DATE_CONTINUITY"})
        self.assertEqual(len(out["CC003_DATE_CONTINUITY"]), 1)
        self.assertEqual(out["CC003_DATE_CONTINUITY"][0].date, "2024-01-15")

    def test_has_source_row_not_zero(self):
        """Regression: this rule used to emit source_row=0."""
        _, _, _, out = run_rules(self.CSV, {"CC003_DATE_CONTINUITY"})
        iss = out["CC003_DATE_CONTINUITY"][0]
        self.assertGreater(iss.source_row, 0)

    def test_anchor_points_at_row_after_gap(self):
        rows, _, _, out = run_rules(self.CSV, {"CC003_DATE_CONTINUITY"})
        iss = out["CC003_DATE_CONTINUITY"][0]
        line_to_row = {r.line: r for r in rows}
        self.assertEqual(line_to_row[iss.source_row].date, "2024-01-15")
        self.assertEqual(line_to_row[iss.context["row_before_gap"]].date, "2024-01-04")
        self.assertLess(iss.context["row_before_gap"], iss.source_row)

    def test_regular_series_is_clean(self):
        csv_text = "well_id,date,oil_bbl_per_d\n" + "".join(
            f"W1,2024-01-{d:02d},100\n" for d in range(1, 11)
        )
        _, _, _, out = run_rules(csv_text, {"CC003_DATE_CONTINUITY"})
        self.assertEqual(out["CC003_DATE_CONTINUITY"], [])


class TestCrossRuleInvariant(unittest.TestCase):
    """The site promises every finding carries a source row. Enforce it."""

    def test_all_findings_have_source_row(self):
        csv_text = (
            "well_id,date,on_stream_hrs,oil_bbl_per_d,oil_prod_bbl_per_d,"
            "oil_sold_bbl_per_d,oil_cum_bbl,oil_test_bbl_per_d\n"
            "W1,2024-01-01,0,100,100,400,1000,500\n"
            "W1,2024-01-02,0,-5,100,10,900,500\n"
            "W1,2024-01-03,24,100,100,10,1000,500\n"
            "W1,2024-01-03,24,100,100,10,1000,500\n"
            "W1,2024-01-20,24,100,100,10,1100,500\n"
        )
        rows, cols, sha = run_rules(csv_text)[:3]
        d = Path(tempfile.mkdtemp())
        p = d / "in.csv"
        p.write_text(csv_text)
        report = run_all(*loader.load_csv(p), str(p))
        self.assertTrue(report.issues, "expected some findings")
        rules_seen = set()
        for iss in report.issues:
            rules_seen.add(iss.rule_id)
            self.assertGreater(
                iss.source_row, 0,
                f"{iss.rule_id} emitted source_row=0, breaking traceability",
            )
        # make sure the invariant is not passing vacuously
        self.assertGreaterEqual(len(rules_seen), 4)

    def test_uptime_zero_with_production_is_high(self):
        csv_text = (
            "well_id,date,on_stream_hrs,oil_bbl_per_d\n"
            "W1,2024-01-01,0,100\n"
        )
        _, _, _, out = run_rules(csv_text, {"CC002_DOWNTIME_VS_PRODUCTION"})
        self.assertEqual(len(out["CC002_DOWNTIME_VS_PRODUCTION"]), 1)
        self.assertEqual(out["CC002_DOWNTIME_VS_PRODUCTION"][0].severity.value, "high")

    def test_crashing_rule_is_reported_not_swallowed(self):
        """A rule that raises must surface as an error, not a clean run."""
        from haql_closeout import rules as rules_mod
        original = rules_mod.RULES["CC004_FIELD_BALANCE"]

        def boom(rows, cols, **kw):
            raise RuntimeError("synthetic failure")

        csv_text = "well_id,date,oil_bbl_per_d\nW1,2024-01-01,100\n"
        d = Path(tempfile.mkdtemp())
        p = d / "in.csv"
        p.write_text(csv_text)
        loaded = loader.load_csv(p)

        rules_mod.RULES["CC004_FIELD_BALANCE"] = boom
        try:
            report = run_all(*loaded, str(p))
        finally:
            rules_mod.RULES["CC004_FIELD_BALANCE"] = original

        self.assertIn("CC004_FIELD_BALANCE", report.rule_errors)
        self.assertIn("synthetic failure", report.rule_errors["CC004_FIELD_BALANCE"])
        self.assertFalse(report.summary()["complete"])
        self.assertEqual(report.to_dict()["rule_errors"], report.rule_errors)

    def test_clean_run_is_marked_complete(self):
        csv_text = "well_id,date,oil_bbl_per_d\nW1,2024-01-01,100\nW1,2024-01-02,100\n"
        d = Path(tempfile.mkdtemp())
        p = d / "in.csv"
        p.write_text(csv_text)
        report = run_all(*loader.load_csv(p), str(p))
        self.assertEqual(report.rule_errors, {})
        self.assertTrue(report.summary()["complete"])
        self.assertEqual(report.summary()["rules_run"], 7)

    def test_duplicate_well_date(self):
        csv_text = "well_id,date,oil_bbl_per_d\nW1,2024-01-01,100\nW1,2024-01-01,100\n"
        _, _, _, out = run_rules(csv_text, {"CC007_DUPLICATE_WELL_DATE"})
        self.assertEqual(len(out["CC007_DUPLICATE_WELL_DATE"]), 1)

    def test_cumulative_decrease(self):
        csv_text = "well_id,date,oil_cum_bbl\nW1,2024-01-01,1000\nW1,2024-01-02,900\n"
        _, _, _, out = run_rules(csv_text, {"CC005_CUMULATIVE_DECREASING"})
        self.assertEqual(len(out["CC005_CUMULATIVE_DECREASING"]), 1)

    def test_negative_rate(self):
        csv_text = "well_id,date,oil_bbl_per_d\nW1,2024-01-01,-5\n"
        _, _, _, out = run_rules(csv_text, {"CC006_NEGATIVE_RATES"})
        self.assertEqual(len(out["CC006_NEGATIVE_RATES"]), 1)


if __name__ == "__main__":
    unittest.main()


class TestCLI(unittest.TestCase):
    """CLI contract: informational modes work without input, exits are stable."""

    CSV = (
        "well_id,date,on_stream_hrs,oil_bbl_per_d,oil_prod_bbl_per_d,"
        "oil_sold_bbl_per_d,oil_cum_bbl\n"
        "W1,2024-01-01,24,100,100,90,1000\n"
        "W1,2024-01-02,24,100,100,95,1100\n"
    )

    def setUp(self):
        from haql_closeout.cli import main
        self.main = main

    def test_list_rules_without_input(self):
        """Regression: --list-rules previously required -i and errored."""
        try:
            rc = self.main(["--list-rules"])
        except SystemExit as e:
            rc = e.code
        self.assertEqual(rc, 0)

    def test_missing_input_is_an_error(self):
        with self.assertRaises(SystemExit) as cm:
            self.main([])
        self.assertNotEqual(cm.exception.code, 0)

    def test_nonexistent_input_exits_2(self):
        self.assertEqual(self.main(["-i", "/no/such/file.csv"]), 2)

    def test_clean_run_exits_0(self):
        d = Path(tempfile.mkdtemp())
        p = d / "clean.csv"
        p.write_text(self.CSV)
        self.assertEqual(self.main(["-i", str(p), "-r", str(d / "r.json")]), 0)

    def test_fail_on_high_ignores_lower_findings(self):
        """A MEDIUM-only finding must not trip --fail-on critical."""
        d = Path(tempfile.mkdtemp())
        p = d / "med.csv"
        # well/date duplicates + a gap produce nothing HIGH by themselves;
        # craft a MEDIUM-only case via CC004 field balance (medium)
        p.write_text(
            "well_id,date,oil_bbl_per_d,oil_prod_bbl_per_d,oil_sold_bbl_per_d\n"
            "W1,2024-01-01,100,100,400\n"
            "W1,2024-01-02,100,100,95\n"
        )
        rc = self.main(["-i", str(p), "-r", str(d / "r.json"), "--fail-on", "critical"])
        self.assertEqual(rc, 0)

    def test_fail_on_critical_still_fails_on_high(self):
        """--fail-on critical ignores MEDIUM, but a HIGH finding trips high."""
        d = Path(tempfile.mkdtemp())
        p = d / "hi.csv"
        # negative rate -> CC006 HIGH
        p.write_text(
            "well_id,date,oil_bbl_per_d,oil_cum_bbl\n"
            "W1,2024-01-01,100,1000\n"
            "W1,2024-01-02,-5,900\n"
        )
        self.assertEqual(
            self.main(["-i", str(p), "-r", str(d / "r.json"), "--fail-on", "critical"]), 0)
        self.assertEqual(
            self.main(["-i", str(p), "-r", str(d / "r.json"), "--fail-on", "high"]), 1)
        self.assertEqual(
            self.main(["-i", str(p), "-r", str(d / "r.json"), "--fail-on", "never"]), 1)

    def test_fail_on_never_preserves_legacy_exit(self):
        d = Path(tempfile.mkdtemp())
        p = d / "neg.csv"
        p.write_text(
            "well_id,date,oil_bbl_per_d\n"
            "W1,2024-01-01,-1\n"
        )
        rc = self.main(["-i", str(p), "-r", str(d / "r.json"), "--fail-on", "never"])
        self.assertEqual(rc, 1)

    def test_columns_mode(self):
        d = Path(tempfile.mkdtemp())
        p = d / "x.csv"
        p.write_text(self.CSV)
        self.assertEqual(self.main(["-i", str(p), "--columns"]), 0)

    def test_crashing_rule_exits_2(self):
        from haql_closeout import rules as rules_mod
        original = rules_mod.RULES["CC004_FIELD_BALANCE"]

        def boom(rows, cols, **kw):
            raise RuntimeError("boom")

        d = Path(tempfile.mkdtemp())
        p = d / "x.csv"
        p.write_text(self.CSV)
        rules_mod.RULES["CC004_FIELD_BALANCE"] = boom
        try:
            rc = self.main(["-i", str(p), "-r", str(d / "r.json")])
        finally:
            rules_mod.RULES["CC004_FIELD_BALANCE"] = original
        self.assertEqual(rc, 2)

    def test_module_entry_point_exists(self):
        self.assertTrue(Path(__file__).resolve().parents[1].joinpath(
            "haql_closeout", "__main__.py").exists())


class TestInteractiveLicenseActivation(unittest.TestCase):
    """First-run activation: same flow as haql-qc and haql-rrc."""

    SEED = b"\x5a" * 32
    CSV = (
        "well_id,date,oil_bbl_per_d,oil_prod_bbl_per_d,oil_sold_bbl_per_d\n"
        "W1,2024-01-01,100,100,100\n"
    )

    def setUp(self):
        from haql_closeout.cli import main
        self.main = main

    def _run(self, *args):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = self.main(list(args))
        return rc, buf.getvalue()

    def _patched_license_env(self):
        import contextlib
        import os
        import unittest.mock as mock

        from haql_qc import licensing

        saved = {}
        for k in ("HAQL_LICENSE", "HAQL_LICENSE_FILE"):
            saved[k] = os.environ.get(k)
            os.environ.pop(k, None)

        @contextlib.contextmanager
        def _ctx():
            root = tempfile.TemporaryDirectory()
            patched = tuple(Path(root.name) / f"license_{i}.key" for i in range(2))
            try:
                with mock.patch.object(
                    licensing, "DEFAULT_LICENSE_PATHS", patched
                ), mock.patch.object(
                    licensing, "EMBEDDED_PUBLIC_KEY", _license_public_key(self.SEED)
                ):
                    yield patched
            finally:
                root.cleanup()
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

        return _ctx()

    def _fake_tty(self, text):
        import contextlib
        import unittest.mock as mock

        @contextlib.contextmanager
        def _ctx():
            stdin = mock.Mock()
            stdin.isatty.return_value = True
            with mock.patch("haql_closeout.cli.sys.stdin", stdin), mock.patch(
                "haql_closeout.cli.input", side_effect=[text]
            ):
                yield

        return _ctx()

    def _token(self, **over):
        import secrets

        from tests.test_licensing import good_payload, mint

        over.setdefault("prods", ["closeout"])
        over.setdefault("lic_id", secrets.token_hex(16))
        over.setdefault("nonce", secrets.token_hex(16))
        return mint(good_payload(**over), seed=self.SEED)

    def _csv(self):
        import os
        import shutil

        d = tempfile.mkdtemp()
        p = Path(d) / "c.csv"
        p.write_text(self.CSV, encoding="utf-8")
        self.addCleanup(
            lambda: shutil.rmtree(d, ignore_errors=True)
            if os.path.exists(d)
            else None
        )
        return str(p)

    def test_first_run_prompts_and_saves_pasted_key(self):
        with self._patched_license_env() as default_paths, self._fake_tty(
            self._token()
        ):
            rc, output = self._run("-i", self._csv())
            self.assertEqual(rc, 0, output)
            self.assertIn("License saved", output)
            self.assertTrue(default_paths[0].exists())
            self.assertTrue(
                default_paths[0].read_text(encoding="utf-8").startswith("HAQL2.")
            )

    def test_entering_an_invalid_key_is_rejected_and_still_runs(self):
        with self._patched_license_env() as default_paths, self._fake_tty(
            "HAQL1.junk.garbage"
        ):
            rc, output = self._run("-i", self._csv())
            self.assertEqual(rc, 0, output)
            self.assertIn("rejected", output)
            self.assertFalse(default_paths[0].exists())

    def test_pressing_enter_continues_in_evaluation_mode(self):
        with self._patched_license_env() as default_paths, self._fake_tty(""):
            rc, output = self._run("-i", self._csv())
            self.assertEqual(rc, 0, output)
            self.assertIn("evaluation mode", output)
            self.assertFalse(default_paths[0].exists())

    def test_non_tty_never_prompts(self):
        import unittest.mock as mock

        with self._patched_license_env() as default_paths, mock.patch(
            "haql_closeout.cli.sys.stdin", mock.Mock(isatty=lambda: False)
        ), mock.patch(
            "haql_closeout.cli.input",
            side_effect=AssertionError("must not prompt on a non-TTY"),
        ):
            rc, output = self._run("-i", self._csv())
            self.assertEqual(rc, 0, output)
            self.assertNotIn("Paste your license", output)
            self.assertFalse(default_paths[0].exists())

    def test_require_license_blocks_without_one(self):
        import unittest.mock as mock

        with self._patched_license_env(), mock.patch(
            "haql_closeout.cli.sys.stdin", mock.Mock(isatty=lambda: False)
        ):
            rc, output = self._run("-i", self._csv(), "--require-license")
            self.assertEqual(rc, 3, output)
            self.assertIn("license required", output)

    def test_require_license_allows_a_valid_one(self):
        with self._patched_license_env() as default_paths, self._fake_tty(
            self._token()
        ):
            rc, output = self._run("-i", self._csv(), "--require-license")
            self.assertEqual(rc, 0, output)
            self.assertTrue(default_paths[0].exists())


def _license_public_key(seed):
    from tests.test_licensing import public_key

    return public_key(seed)
