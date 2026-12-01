"""`plone-importer-delta`: deploy an export to a site from the command line.

In the style of plone.exportimport's `plone-importer`: a zope.conf and the
site, then one of:

  --show         print the export the site was last deployed from, the
                 catalog counter that deploy left and the site's counter now,
                 as JSON (what GET @import-delta answers)
  --plan         what a deploy would change, as JSON; nothing is saved
  --commit       deploy it, in one transaction
  --record ID    after a full import, record ID as the export the site holds
                 (and the counter the import left)
  --record-counter
                 record the counter now as the one the last deploy left: the
                 last step of a release that writes more after its delta
  --import-delta DIR
                 apply a delta plone-delta-plan wrote, in one transaction:
                 POST @import-delta's twin, for a deploy on the site's own
                 machine. Takes --counter (or --force), --export-id to record,
                 and --dry-run

--plan and --commit take both exports: --previous (the one --show names) with
--previous-id, and --new with --new-id. The exit status is 1 when the deploy
is refused or did not commit, with the reason on stderr or in the report.
"""

from __future__ import annotations

from .delta import import_delta
from .delta import site_counter
from .delta import StaleCounter
from .deploy import deploy
from .deploy import DeployRefused
from .deployed import deployed
from .deployed import record
from .deployed import record_counter
from pathlib import Path
from plone import api
from plone.exportimport.utils import cli as cli_helpers
from zope.component import hooks

import argparse
import json
import sys
import transaction


def parse_args(args: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="plone-importer-delta",
        description="Deploy a plone.exportimport export to a Plone site: only "
        "what changed since the export it was last deployed from",
    )
    parser.add_argument("zopeconf", help="Path to zope.conf")
    parser.add_argument("site", help="Plone site ID or path to the site")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--show",
        action="store_true",
        help="Print the export the site was last deployed from",
    )
    mode.add_argument(
        "--plan", action="store_true", help="Print what would change; save nothing"
    )
    mode.add_argument("--commit", action="store_true", help="Deploy it")
    mode.add_argument(
        "--record",
        metavar="ID",
        help="After a full import, record ID as the export the site holds",
    )
    mode.add_argument(
        "--record-counter",
        action="store_true",
        help="Record the catalog counter now as the one the last deploy left, "
        "for a release that writes more after its delta",
    )
    mode.add_argument(
        "--import-delta",
        metavar="DIR",
        help="Apply a delta plone-delta-plan wrote, in one transaction",
    )
    parser.add_argument(
        "--counter",
        type=int,
        help="The catalog counter the delta was planned for (--import-delta)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Apply whatever the site changed since, instead of --counter",
    )
    parser.add_argument(
        "--export-id",
        help="The id of the export being deployed, recorded as the one the "
        "site holds (--import-delta)",
    )
    parser.add_argument(
        "--under",
        metavar="PATH",
        help="Apply --import-delta inside this container, as if it were the "
        "export's site",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run --import-delta and write nothing",
    )
    parser.add_argument("--previous", help="The export the site was last deployed from")
    parser.add_argument("--previous-id", help="Its id, as --show prints it")
    parser.add_argument("--new", help="The export to deploy")
    parser.add_argument("--new-id", help="Its id, recorded when it commits")
    parser.add_argument(
        "--overwrite",
        action="append",
        default=[],
        metavar="PATH",
        help="A page to take from the new export even over an editor's change "
        "(repeatable)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="The new export wins everywhere: for a site that is only a copy of it",
    )
    parser.add_argument(
        "--ignore-field",
        action="append",
        default=[],
        metavar="FIELD",
        help="A field left out of the compare (repeatable)",
    )
    namespace = parser.parse_args(args)
    if namespace.import_delta and (namespace.counter is None) == (not namespace.force):
        parser.error(
            "--import-delta needs either --counter, the catalog counter the delta "
            "was planned for, or --force"
        )
    if namespace.plan or namespace.commit:
        missing = [
            option
            for option, value in (
                ("--previous", namespace.previous),
                ("--previous-id", namespace.previous_id),
                ("--new", namespace.new),
                ("--new-id", namespace.new_id),
            )
            if not value
        ]
        if missing:
            parser.error(f"a deploy needs {', '.join(missing)}")
    return namespace


def run(site, args: argparse.Namespace) -> int:
    """The script once Zope is up. Returns the exit status."""
    with hooks.site(site), api.env.adopt_roles(["Manager"]):
        if args.show:
            held = deployed(site) or {}
            print(
                json.dumps({
                    "export": held.get("export"),
                    "at": held.get("at"),
                    "counter": site_counter(site),
                    "deployed_counter": held.get("counter"),
                })
            )
            return 0
        if args.import_delta:
            return _import_delta(site, args)
        if args.record_counter:
            record_counter(site, site_counter(site))
            transaction.commit()
            print(json.dumps(deployed(site)))
            return 0
        if args.record:
            record(site, args.record, site_counter(site))
            transaction.commit()
            print(json.dumps(deployed(site)))
            return 0
        try:
            report = deploy(
                site,
                Path(args.previous),
                Path(args.new),
                previous_id=args.previous_id,
                new_id=args.new_id,
                commit=args.commit,
                overwrite=args.overwrite,
                reset=args.reset,
                ignored_fields=frozenset(args.ignore_field),
            )
        except DeployRefused as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 1
    print(json.dumps(report, indent=2, default=str))
    if args.commit and not report["apply"]["committed"]:
        return 1
    return 0


def _import_delta(site, args: argparse.Namespace) -> int:
    delta = Path(args.import_delta)
    try:
        report = import_delta(
            site,
            delta,
            deletes=json.loads((delta / "deletes.json").read_text()),
            states=json.loads((delta / "states.json").read_text()),
            counter=None if args.force else args.counter,
            dry_run=args.dry_run,
            export_id=args.export_id,
            under=args.under,
        )
    except StaleCounter as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, default=str))
    if not args.dry_run and not report["committed"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    for export in (args.previous, args.new, args.import_delta):
        if export is not None and not Path(export).is_dir():
            sys.exit(f"{export} is not a folder")
    logger = cli_helpers.get_logger("plone-importer-delta")
    app = cli_helpers.get_app(args.zopeconf)
    site = cli_helpers.get_site(app, args.site, logger)
    sys.exit(run(site, args))
