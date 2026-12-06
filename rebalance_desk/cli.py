"""Command line entry point: ``python -m rebalance_desk.cli run|archive``."""

from __future__ import annotations

import argparse
from pathlib import Path

from .scenarios import build_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rebalance_desk.cli",
        description="Run the fully local synthetic portfolio rebalancing desk.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="Run all teaching scenarios")
    run_parser.add_argument(
        "--out",
        default="reports",
        help="Output directory (default: reports)",
    )
    archive_parser = subparsers.add_parser(
        "archive",
        help="Build the public execution-cost archive governance lifecycle",
    )
    archive_parser.add_argument(
        "--out",
        default="reports/public_archive",
        help="Output directory (default: reports/public_archive)",
    )
    args = parser.parse_args(argv)
    if args.command == "run":
        report = build_report(Path(args.out))
        print(f"Wrote report to {Path(args.out) / 'REPORT.md'}")
        print(f"Alpha real fills: {len(report['alpha_main']['fills'])}")
        print(f"Boundary real fills: {len(report['boundary_jitter']['real_fills'])}")
        print(
            "Boundary deviation minutes: "
            f"{report['boundary_jitter']['breach_timeline']['market_deviation_duration_minutes']}"
        )
        print(
            "Boundary turnover used/cap: "
            f"{report['boundary_jitter']['session_turnover_used']}/"
            f"{report['boundary_jitter']['session_turnover_cap']}"
        )
        return 0
    if args.command == "archive":
        from .archive_demo import write_archive_artifacts

        result = write_archive_artifacts(Path(args.out))
        print(f"Wrote public cost archive to {Path(args.out) / 'PUBLIC_COST_ARCHIVE.md'}")
        print(f"Versions: {[v.version for v in result['archive'].versions]}")
        print(f"v1 included: {list(result['v1'].included_specimen_ids)}")
        print(f"v2 included: {list(result['v2'].included_specimen_ids)}")
        print(f"Audit chain intact: {result['archive'].verify_audit_chain()}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
