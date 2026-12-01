"""Import a partial export into a site, with deletes, in one transaction.

The caller sends the items that changed (a plone.exportimport export holding
only those), the UIDs to delete, and the catalog counter it last saw. The
counter is Plone's `portal_catalog.getCounter()`, the number plone.app.caching
puts in its ETags: every catalog write adds one, so any content change moves
it, and an image scale or a login does not. If the site's counter is not the
caller's, something changed since the caller's export: nothing is written, and
the caller exports, merges and tries again.

What happens to each item is read from the site, by UID: a UID the site does
not have is created, one at the same path is updated, one at another path is
moved there and updated. Only deletes cannot be read from a partial export (an
item it leaves out is one that did not change), so the caller names them.
"""

from __future__ import annotations

from .apply import apply_changeset
from .classify import layout_redirects
from .classify import load_exportimport_tree
from .classify import SITE_ROOT
from .deployed import record
from .under import Container
from .under import export_under
from .under import outside
from collections.abc import Iterable
from pathlib import Path
from plone import api
from typing import Any

import json
import shutil
import tempfile


class StaleCounter(Exception):
    """The site changed since the counter the caller sent."""

    def __init__(self, sent: int, current: int):
        super().__init__(
            f"the site changed since counter {sent} (it is now {current}): "
            "export it, merge, and deploy again"
        )
        self.sent = sent
        self.current = current


def site_counter(site) -> int:
    """The catalog counter, after any queued indexing."""
    return api.portal.get_tool("portal_catalog").getCounter()


def _rel_for_uid(site, uid: str) -> str | None:
    """Where the site holds `uid`, relative to the site; None if it does not."""
    brains = api.portal.get_tool("portal_catalog").unrestrictedSearchResults(UID=uid)
    if not brains:
        return None
    portal_path = "/".join(site.getPhysicalPath())
    return brains[0].getPath()[len(portal_path) :].lstrip("/")


def plan(
    site, tree: dict[str, dict], deletes: Iterable[str], states: Iterable[str] = ()
) -> dict[str, Any]:
    """The change-set for a partial export, read from the site by UID. An item
    whose UID is in `states` is transitioned, not imported."""
    creates: list[str] = []
    updates: list[str] = []
    state_only: list[str] = []
    moves: list[dict[str, str]] = []
    state_uids = set(states)
    for rel, data in tree.items():
        if rel == SITE_ROOT:
            updates.append(rel)
            continue
        uid = data["UID"]
        on_site = _rel_for_uid(site, uid)
        if uid in state_uids:
            if on_site != rel:
                raise LookupError(
                    f"state change for {uid}: the site has it at {on_site}, not {rel}"
                )
            state_only.append(rel)
            continue
        if on_site is None:
            creates.append(rel)
            continue
        if on_site != rel:
            moves.append({"src": on_site, "dst": rel, "uid": uid})
        updates.append(rel)
    deleted: list[str] = []
    for uid in deletes:
        on_site = _rel_for_uid(site, uid)
        if on_site is None:
            raise LookupError(f"delete {uid}: the site has no such item")
        deleted.append(on_site)
    missing = state_uids - {tree[rel]["UID"] for rel in state_only}
    if missing:
        raise LookupError(f"state change for {sorted(missing)}: not in the export")
    return {
        "creates": sorted(creates),
        "updates": sorted(updates),
        "states": sorted(state_only),
        "deletes": sorted(deleted),
        "moves": moves,
    }


def import_delta(
    site,
    export: Path,
    *,
    deletes: Iterable[str],
    counter: int | None,
    states: Iterable[str] = (),
    dry_run: bool = False,
    export_id: str | None = None,
    under: str | None = None,
) -> dict[str, Any]:
    """Apply a partial export and `deletes` (UIDs) in one transaction; abort
    it instead when `dry_run`. The items whose UIDs are in `states` are only
    transitioned to the review_state their data.json declares.

    counter: the catalog counter the caller's export was taken at; raises
    StaleCounter, writing nothing, if the site's is another. None applies
    regardless, for a site that is only a copy of its export.

    The report's "counter" is the one to send with the next deploy: the
    site's after this one commits (the one it checked, on a dry run).

    export_id: the id of the export being deployed (a git commit, a bucket
    object's name), recorded as the one the site holds in the same
    transaction, after the content, with the counter the deploy leaves: what
    `deployed(site)` and GET `@import-delta` answer next. Nothing is recorded
    on a dry run.

    under: a container's path in the site (e.g. "en"); the export is applied
    inside it as if the container were the export's site (see `under.py`).
    The plan's paths are the site's. A delete, or a UID the site holds,
    outside the container raises LookupError, writing nothing.
    """
    current = site_counter(site)
    if counter is not None and counter != current:
        raise StaleCounter(counter, current)
    if under is None:
        return _import_delta(
            site,
            Path(export),
            deletes=deletes,
            current=current,
            states=states,
            dry_run=dry_run,
            export_id=export_id,
            under=None,
        )
    under = under.strip("/")
    obj = site.unrestrictedTraverse(under, None)
    if obj is None or not getattr(obj.aq_base, "isPrincipiaFolderish", False):
        raise LookupError(f"under {under!r}: the site has no such container")
    work = Path(tempfile.mkdtemp(prefix="import-delta-under-"))
    try:
        rewritten = export_under(
            Path(export),
            work / "export",
            Container(under, api.content.get_uuid(obj), obj.getId(), obj.portal_type),
            "/".join(site.getPhysicalPath()),
        )
        return _import_delta(
            site,
            rewritten,
            deletes=deletes,
            current=current,
            states=states,
            dry_run=dry_run,
            export_id=export_id,
            under=under,
        )
    finally:
        shutil.rmtree(work)


def _import_delta(
    site,
    export: Path,
    *,
    deletes: Iterable[str],
    current: int,
    states: Iterable[str],
    dry_run: bool,
    export_id: str | None,
    under: str | None,
) -> dict[str, Any]:
    tree, dirs = load_exportimport_tree(Path(export) / "content")
    changeset = plan(site, tree, deletes, states)
    if under is not None:
        found = outside(changeset, under)
        if found:
            raise LookupError(
                f"outside {under!r}, which this export is applied under: "
                + ", ".join(found)
            )
    # Redirects the export names (its redirects.json, as plone.exportimport
    # writes them, under the site's physical path): added, keeping any the
    # site already has.
    redirects_file = Path(export) / "redirects.json"
    if redirects_file.exists():
        changeset["redirects"] = layout_redirects(
            json.loads(redirects_file.read_text()),
            {},
            "/".join(site.getPhysicalPath()),
        )
    # The engine's own check that nothing changed while it was planned: here
    # planning and applying are one transaction.
    changeset["base_tid"] = site._p_jar.db().storage.lastTransaction().hex()
    report: dict[str, Any] = {"plan": changeset, "counter": current}

    def after_writes() -> None:
        report["counter"] = site_counter(site)
        if export_id is not None:
            record(site, export_id, report["counter"])

    report["apply"] = apply_changeset(
        site,
        changeset,
        Path(export) / "content",
        dry_run=dry_run,
        dir_for=dirs.__getitem__,
        before_commit=after_writes,
    )
    report["committed"] = report["apply"]["committed"]
    return report
