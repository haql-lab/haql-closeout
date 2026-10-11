from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from ._version import RULESET_VERSION
from .loader import load_csv
from .rules import RULE_META, RULES, run_all

_SEV_ORDER = {"critical": 5, "high": 4, "medium": 3, "low": 2, "info": 1}

EXIT_NO_LICENSE = 3


def _fail(msg: str) -> int:
    print(f"haql-closeout: {msg}", file=sys.stderr)
    return 2


def _sign_and_write(report_path: Path, sign_key: str | None) -> int:
    """Sign an existing report and write <report>.attest.json next to it."""
    from haql_qc import attest

    try:
        seed = attest.resolve_sign_key(sign_key, "HAQL_ATTEST_SIGN_KEY")
        out = attest.attest_file(report_path, seed, product="haql-closeout")
    except (attest.AttestError, ValueError) as e:
        return _fail(str(e))
    att = json.loads(out.read_text(encoding="utf-8"))
    print(
        f"attestation -> {out} (signed by key "
        f"{att['public_key_sha256']})"
    )
    return 0


def _verify_attestation(path: str, trust_key: str | None) -> int:
    from haql_qc import attest

    try:
        result = attest.verify(path, trust_key_hash=trust_key)
    except (attest.AttestError, ValueError) as e:
        return _fail(str(e))
    print(json.dumps(result.summary(), indent=2, sort_keys=True))
    return 0 if result.valid else 1


def _write_bundle(
    bundle_path: str, report_path: Path, attestation_path: Path | None
) -> int:
    from haql_qc import bundle

    members = [report_path]
    if attestation_path is not None:
        members.append(attestation_path)
    try:
        out = bundle.build_bundle(
            bundle_path,
            members,
            product="haql-closeout",
            tool_version=__version__,
            ruleset_version=RULESET_VERSION,
        )
    except (OSError, ValueError) as e:
        return _fail(f"cannot build bundle: {e}")
    print(f"bundle -> {out}")
    return 0


def _license_fail(msg: str) -> int:
    print(f"haql-closeout: {msg}", file=sys.stderr)
    return EXIT_NO_LICENSE


def _check_license(
    explicit=None, *, device_id: str | None = None
) -> tuple[bool, str]:
    """Check the license, prompting for first-time activation on a terminal.

    Mirrors haql-qc's activation flow: a user who just installed the package
    and ran the tool for the first time on a real terminal gets a one-off
    "paste your license key" prompt. A valid pasted key is saved to
    ``~/.config/haql/license.key`` so the next run finds it silently. Pressing
    Enter continues in free evaluation mode -- nothing here blocks an
    unlicensed run unless ``--require-license`` turns the gate on.

    Never prompts when stdin is not a terminal (CI, cron, pipes).
    """
    from haql_qc import licensing

    result = licensing.check(
        explicit, product="closeout", device_id=device_id
    )
    if result.valid or not sys.stdin.isatty():
        return result.valid, result.reason or "no reason given"

    print(
        f"haql-closeout: no valid license found ({result.reason}).\n"
        "Paste your license key (HAQL2.<payload>.<signature>), or press "
        "Enter to continue in free evaluation mode: ",
        end="",
        flush=True,
    )
    try:
        pasted = input()
    except (EOFError, KeyboardInterrupt):
        pasted = ""
    token = (pasted or "").strip()
    if not token:
        print("(free evaluation mode)", flush=True)
        return False, "no license entered; continuing in evaluation mode"

    verified = licensing.verify_token(
        token, product="closeout", device_id=device_id
    )
    if not verified.valid:
        print(
            f"haql-closeout: entered license rejected: {verified.reason}",
            flush=True,
        )
        return False, f"entered license rejected: {verified.reason}"

    saved = licensing.save_license_token(token)
    if saved is not None:
        print(f"License saved to {saved}.", flush=True)
    return True, "license activated for this run"

def _exit_code(report, fail_on: str) -> int:
    """2 when a rule crashed, else 1 if a finding meets --fail-on, else 0.

    A crashed rule outranks a finding: a partial audit is not a pass.
    """
    if report.rule_errors:
        return 2
    if fail_on == "never":
        return 1 if report.summary()["issue_count"] > 0 else 0
    threshold = _SEV_ORDER[fail_on]
    worst = max((_SEV_ORDER[i.severity.value] for i in report.issues), default=0)
    return 1 if worst >= threshold else 0

def main(argv=None):
    p = argparse.ArgumentParser(
        prog="haql-closeout", description="Deterministic month-end closeout QC"
    )
    p.add_argument("-i", "--input", help="input production CSV")
    p.add_argument("-r", "--report", default="closeout.json")
    p.add_argument("--well-column", default="well_id")
    p.add_argument("--date-column", default="date")
    p.add_argument("--format", choices=["json", "jsonl"], default="json")
    p.add_argument("--list-rules", action="store_true", help="list rule ids and exit")
    p.add_argument(
        "--columns", action="store_true", help="print detected columns and exit"
    )
    p.add_argument(
        "--fail-on",
        choices=["critical", "high", "medium", "low", "info", "never"],
        default="never",
        help="exit non-zero when a finding at or above this severity exists",
    )
    p.add_argument(
        "--license-file",
        help="path to a signed HAQL2 license. Defaults to $HAQL_LICENSE_FILE, "
        "then $HAQL_LICENSE, then ~/.config/haql/license.key.",
    )
    p.add_argument(
        "--license-device-id",
        help=(
            "32-hex device id to present when this license is node-locked or "
            "seat-bound (defaults to the machine id)."
        ),
    )
    p.add_argument(
        "--require-license",
        action="store_true",
        help="refuse to run without a valid, unexpired, correctly signed license. "
        "Exit code 3. Off by default, so the free evaluation tier keeps "
        "working; distribution builds are expected to turn it on.",
    )
    p.add_argument(
        "--license-status",
        action="store_true",
        help="print license status as JSON and exit (exit code 3 if not valid)",
    )
    p.add_argument(
        "--generate-keypair",
        action="store_true",
        help="generate a fresh attestation signing keypair and exit. "
        "Writes the 64-hex seed to stdout and the public key to "
        "a .pub file next to it; the seed is yours to keep private.",
    )
    p.add_argument(
        "--attest",
        nargs="?",
        const="",
        metavar="REPORT",
        help="attest a report. With an input run, signs the report just "
        "written. Without -i/--input, signs the file given as the "
        "argument (default: --report). Requires --sign-key or "
        "$HAQL_ATTEST_SIGN_KEY.",
    )
    p.add_argument(
        "--sign-key", metavar="FILE",
        help="path to the 64-hex Ed25519 signing seed for --attest",
    )
    p.add_argument(
        "--verify", metavar="ATTESTATION",
        help="verify an attestation file and exit. Exit 0 when valid, "
        "1 when tampered or the trust key does not match.",
    )
    p.add_argument(
        "--trust-key-hash", metavar="SHA256",
        help="require the attestation to be signed by this public-key "
        "SHA-256 (optional; passed to --verify)",
    )
    p.add_argument(
        "--bundle", metavar="BUNDLE.zip",
        help="after the run, wrap report + attestation + manifest in a "
        "deterministic zip for forwarding; the recipient verifies it offline",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"haql-closeout {__version__} (ruleset {RULESET_VERSION})",
    )
    args = p.parse_args(argv)

    if args.license_status:
        import json as _json

        from haql_qc import licensing

        result = licensing.check(
            args.license_file, product="closeout", device_id=args.license_device_id
        )
        print(_json.dumps(result.summary(), indent=2, sort_keys=True))
        return 0 if result.valid else 3

    # informational subcommands must work without an input file
    if args.list_rules:
        for rid in sorted(RULES):
            meta = RULE_META[rid]
            print(f"{rid:32} {meta['default_severity']:8} {meta['description']}")
        return 0

    if args.generate_keypair:
        from haql_qc import attest

        kp = attest.generate_keypair()
        print(f"seed (64 hex, keep private): {kp['seed']}")
        print(f"public key: {kp['public_key']}")
        print(
            "public_key_sha256 (publish this to verifiers): "
            f"{kp['public_key_sha256']}"
        )
        return 0

    if args.verify:
        return _verify_attestation(args.verify, args.trust_key_hash)

    # standalone attest: --attest without an input run signs an existing report
    if args.attest is not None and not args.input:
        target = args.attest or args.report
        rc = _sign_and_write(Path(target), args.sign_key)
        if rc == 0 and args.bundle:
            rc = _write_bundle(args.bundle, Path(target).resolve(), None)
        return rc

    if not args.input:
        p.error("-i/--input is required (or use --list-rules / --columns)")

    # The gate runs before any input is read, so an unlicensed caller does no
    # work and cannot obtain findings from a build that requires payment.
    if args.require_license:
        from haql_qc import licensing

        valid, _reason = _check_license(
            args.license_file, device_id=args.license_device_id
        )
        if not valid:
            r = licensing.check(
                args.license_file,
                product="closeout",
                device_id=args.license_device_id,
            )
            return _license_fail(
                f"license required and not satisfied: {r.reason}. "
                f"Set $HAQL_LICENSE, or pass --license-file. "
                f"Searched: {[str(p) for p in licensing.DEFAULT_LICENSE_PATHS]}."
            )

    # First-run activation on the default (evaluation) path.
    _valid, _reason = _check_license(
        args.license_file, device_id=args.license_device_id
    )
    del _reason

    path = Path(args.input)
    if not path.exists():
        print(f"haql-closeout: {path} not found", file=sys.stderr)
        return 2

    rows, cols, sha = load_csv(
        path, well_col=args.well_column, date_col=args.date_column
    )

    if args.columns:
        print(f"rows={len(rows)} sha256={sha}")
        for c in cols:
            print(f"  {c}")
        return 0

    report = run_all(rows, cols, sha, str(path))
    out = Path(args.report)
    if args.format == "jsonl":
        with out.open("w", encoding="utf-8") as f:
            for iss in report.issues:
                f.write(json.dumps(iss.to_dict(), default=str) + "\n")
        print(f"wrote {out}")
        return _exit_code(report, args.fail_on)

    out.write_text(
        json.dumps(report.to_dict(), indent=2, default=str), encoding="utf-8"
    )
    s = report.summary()
    print(
        f"rows={s['rows_read']} wells={s['wells_seen']} "
        f"issues={s['issue_count']} high={s['by_severity'].get('high', 0)} "
        f"med={s['by_severity'].get('medium', 0)} "
        f"crit={s['by_severity'].get('critical', 0)}"
    )

    # a partial audit must not read as a clean one
    if report.rule_errors:
        print(
            f"WARNING: {len(report.rule_errors)} rule(s) failed and were "
            "skipped:",
            file=sys.stderr,
        )
        for rid, err in sorted(report.rule_errors.items()):
            print(f"  {rid}: {err}", file=sys.stderr)

    print(f"report -> {out}")

    # Signed outputs turn the closed month into something independently
    # verifiable: attestation binds the report to the operator's key, and the
    # bundle wraps report + attestation + manifest for the recipient.
    if args.attest is not None or args.bundle:
        rc = 0
        if args.attest is not None:
            rc = _sign_and_write(out, args.sign_key)
        if rc == 0 and args.bundle:
            from haql_qc import attest

            att_path = None
            if args.attest is not None:
                att_path = attest.default_attestation_path(out)
                if not att_path.exists():
                    rc = _fail("attestation missing; cannot build bundle")
            if rc == 0:
                rc = _write_bundle(args.bundle, out.resolve(), att_path)
        if rc:
            return rc

    # A crashed rule outranks any threshold: a partial audit is not a pass,
    # including under the default --fail-on never.
    if report.rule_errors:
        return 2

    if args.fail_on == "never":
        # historical behaviour: findings alone do not fail the run
        return 1 if s["issue_count"] > 0 else 0
    return _exit_code(report, args.fail_on)

if __name__ == "__main__":
    sys.exit(main())
