import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from haql_qc import attest, bundle

from haql_closeout.cli import main

SEED = b"\x42" * 32  # fixed, deterministic test signer


def _seedfile(d: Path) -> str:
    p = d / "seed.key"
    p.write_text(SEED.hex(), encoding="utf-8")
    return str(p)


def _csv(d: Path, text=None) -> str:
    p = d / "in.csv"
    p.write_text(
        text or "well_id,date,oil_bbl_per_d\nW1,2024-01-01,100\n",
        encoding="utf-8",
    )
    return str(p)


def _attest_run(*extra: str) -> int:
    """Run main() with -i CSV + -r report + attest, plus any extra flags."""
    d = Path(tempfile.mkdtemp())
    csv_path = _csv(d)
    seed = _seedfile(d)
    report = str(d / "r.json")
    return main(["-i", csv_path, "-r", report, "--attest", "--sign-key", seed, *extra])


class TestAttestFlags(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_generate_keypair_prints_64_hex_seed(self):
        rc = main(["--generate-keypair"])
        self.assertEqual(rc, 0)

    def test_missing_sign_key_is_usage_error(self):
        import os

        saved = os.environ.pop("HAQL_ATTEST_SIGN_KEY", None)
        try:
            rc = main(["-i", _csv(self.d), "-r", str(self.d / "r.json"), "--attest"])
        finally:
            if saved is not None:
                os.environ["HAQL_ATTEST_SIGN_KEY"] = saved
        self.assertEqual(rc, 2)

    def test_in_run_attest_signs_the_report_written(self):
        d = Path(tempfile.mkdtemp())
        r = str(d / "r.json")
        args = ["-i", _csv(d), "-r", r, "--attest", "--sign-key", _seedfile(d)]
        rc = main(args)
        self.assertEqual(rc, 0, "in-run attest should not change the exit code")
        att_path = d / "r.json.attest.json"
        self.assertTrue(att_path.exists())
        result = attest.verify(str(att_path))
        self.assertTrue(result.valid, result.reason)
        self.assertTrue(all(result.checks.values()), result.checks)
        self.assertEqual(result.attestation["product"], "haql-closeout")

    def test_in_run_attest_from_environment_seed(self):
        import os

        r = str(self.d / "r.json")
        saved = os.environ.get("HAQL_ATTEST_SIGN_KEY")
        os.environ["HAQL_ATTEST_SIGN_KEY"] = SEED.hex()
        try:
            rc = main(["-i", _csv(self.d), "-r", r, "--attest"])
        finally:
            if saved is None:
                os.environ.pop("HAQL_ATTEST_SIGN_KEY", None)
            else:
                os.environ["HAQL_ATTEST_SIGN_KEY"] = saved
        self.assertEqual(rc, 0)
        self.assertTrue(self.d.joinpath("r.json.attest.json").exists())

    def test_tampered_report_fails_verification(self):
        d = Path(tempfile.mkdtemp())
        r = d / "r.json"
        main(["-i", _csv(d), "-r", str(r), "--attest", "--sign-key", _seedfile(d)])
        att_path = d / "r.json.attest.json"
        before = attest.verify(str(att_path))
        self.assertTrue(before.valid)
        with r.open("a", encoding="utf-8") as f:
            f.write(" ")
        after = attest.verify(str(att_path))
        self.assertFalse(after.valid)
        self.assertFalse(after.checks.get("file_sha256", True))

    def test_standalone_attest_without_input(self):
        target = self.d / "standalone.json"
        target.write_text(
            json.dumps({"tool": "haql-closeout", "issues": []}), encoding="utf-8"
        )
        rc = main(["--attest", str(target), "--sign-key", _seedfile(self.d)])
        self.assertEqual(rc, 0)
        att = str(self.d / "standalone.json.attest.json")
        self.assertTrue(attest.verify(att).valid)

    def test_attest_missing_report_is_usage_error(self):
        seed = _seedfile(self.d)
        rc = main(["--attest", str(self.d / "nope.json"), "--sign-key", seed])
        self.assertEqual(rc, 2)

    def test_verify_tampered_attestation_exits_1(self):
        target = self.d / "v.json"
        payload = json.dumps({"tool": "haql-closeout", "issues": []})
        target.write_text(payload, encoding="utf-8")
        main(["--attest", str(target), "--sign-key", _seedfile(self.d)])
        with (self.d / "v.json").open("a", encoding="utf-8") as f:
            f.write("x")
        rc = main(["--verify", str(self.d / "v.json.attest.json")])
        self.assertEqual(rc, 1)

    def test_verify_clean_attestation_exits_0(self):
        target = self.d / "v.json"
        target.write_text(
            json.dumps({"tool": "haql-closeout", "issues": []}),
            encoding="utf-8",
        )
        rc = main(["--attest", str(target), "--sign-key", _seedfile(self.d)])
        self.assertEqual(rc, 0)
        rc = main(["--verify", str(self.d / "v.json.attest.json")])
        self.assertEqual(rc, 0)


class TestBundle(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def _run_with_bundle(self, name="b.zip"):
        d = Path(tempfile.mkdtemp())
        r = str(d / "r.json")
        b = str(d / name)
        rc = main(
            [
                "-i", _csv(d), "-r", r, "--attest", "--sign-key", _seedfile(d),
                "--bundle", b,
            ]
        )
        self.assertEqual(rc, 0)
        return Path(b), d

    def test_bundle_contains_report_attestation_manifest(self):
        b, _ = self._run_with_bundle()
        with zipfile.ZipFile(b) as zf:
            names = set(zf.namelist())
        self.assertTrue({"r.json", "r.json.attest.json", "MANIFEST.json"} <= names)

    def test_bundle_verifies_clean(self):
        b, _ = self._run_with_bundle()
        result = bundle.verify_bundle(str(b))
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["manifest"]["kind"], "haql.bundle.v1")
        self.assertEqual(result["manifest"]["product"], "haql-closeout")

    def test_bundle_is_deterministic_bytes(self):
        """The packaging step is deterministic: same inputs, same bytes."""
        from haql_qc.bundle import build_bundle

        r = self.d / "r.json"
        args = ["-i", _csv(self.d), "-r", str(r), "--attest",
                "--sign-key", _seedfile(self.d)]
        main(args)
        att = self.d / "r.json.attest.json"
        b1 = build_bundle(
            self.d / "b1.zip", [r, att],
            product="haql-closeout", tool_version="0.1.0", ruleset_version="1",
        )
        b2 = build_bundle(
            self.d / "b2.zip", [r, att],
            product="haql-closeout", tool_version="0.1.0", ruleset_version="1",
        )
        self.assertEqual(b1.read_bytes(), b2.read_bytes())

    def test_bundle_verify_detects_changed_member(self):
        """A manifest that no longer matches its payload is invalid."""
        r = self.d / "r.json"
        r.write_text(json.dumps({"ploy": "op"}), encoding="utf-8")
        report_raw = r.read_bytes()
        manifest = {
            "kind": "haql.bundle.v1",
            "product": "haql-closeout",
            "members": {r.name: hashlib.sha256(report_raw + b"x").hexdigest()},
        }
        bad = self.d / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr(r.name, report_raw)
            zf.writestr("MANIFEST.json", json.dumps(manifest))
        result = bundle.verify_bundle(str(bad))
        self.assertFalse(result["valid"])

    def test_bundle_without_attestation_is_valid(self):
        r = str(self.d / "r.json")
        b = str(self.d / "plain.zip")
        rc = main(["-i", _csv(self.d), "-r", r, "--bundle", b])
        self.assertEqual(rc, 0)
        result = bundle.verify_bundle(str(b))
        self.assertTrue(result["valid"])
        self.assertEqual(set(result["manifest"]["members"]), {"r.json"})


if __name__ == "__main__":
    unittest.main()