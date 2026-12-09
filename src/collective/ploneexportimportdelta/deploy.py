"""Deploy a new export to a site that was deployed from a previous one.

The caller passes both exports. The site records which export it was last
deployed from, and the previous export must be that one. classify works out
what the new export changed; conflicts, from the catalog, which of those items
an editor changed since; and only the changes are applied, in one transaction
that also records the new export. Nothing on the site is serialized.
"""

from __future__ import annotations

from .apply import apply_changeset
from .classify import classify
from .classify import CompareRules
from .classify import conflicts
from .classify import layout_redirects
from .classify import load_exportimport_tree
from .classify import SITE_ROOT
from .deployed import all_rels
from .deployed import changed_since
from .deployed import deployed
from .deployed import on_site
from .deployed import record
from .under import Container
from .under import export_under
from collections.abc import Callable
from collections.abc import Iterable
from DateTime import DateTime
from pathlib import Path
from plone import api
from typing import Any

import json
import logging
import shutil
import tempfile


logger = logging.getLogger(__name__)


class DeployRefused(Exception):
    """The deploy will not run, for a reason the caller must act on."""


def _topmost(rels: set[str]) -> list[str]:
    """`rels` without any inside another of them: deleting a folder takes what
    it holds."""
    return sorted(
        rel for rel in rels if not any(rel.startswith(other + "/") for other in rels)
    )


def _redirects(export: Path) -> dict:
    path = export / "redirects.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _held_elsewhere(site, creates: dict[str, dict]) -> list[tuple[str, str]]:
    """Each item to be made whose UID the site already holds at another path:
    (where it would be made, where the site holds it), sorted."""
    by_uid = {data["UID"]: rel for rel, data in creates.items() if data.get("UID")}
    if not by_uid:
        return []
    prefix = "/".join(site.getPhysicalPath())
    held = []
    for brain in site.portal_catalog.unrestrictedSearchResults(UID=list(by_uid)):
        path = brain.getPath()[len(prefix) :].strip("/")
        if path != by_uid[brain.UID]:
            held.append((by_uid[brain.UID], path))
    return sorted(held)


def deploy(
    site,
    previous: Path,
    new: Path,
    *,
    previous_id: str,
    new_id: str,
    commit: bool,
    overwrite: Iterable[str] = (),
    reset: bool = False,
    review_changeset: Callable[[dict[str, Any]], Any] | None = None,
    ignored_fields: frozenset[str] = frozenset(),
    with_relations: bool = True,
    whole_metadata: bool = False,
    date_writes: bool = False,
    under: str | None = None,
    keep: Iterable[str] = (),
    at_root: Iterable[str] = (),
    shared: Iterable[str] = (),
    keep_settings: Iterable[str] = (),
) -> dict[str, Any]:
    """Apply what `new` changed against `previous`; a dry run (everything runs,
    then is aborted) unless `commit`. `report["apply"]["committed"]` says
    whether anything landed.

    previous_id: the id of `previous`; it must be the export the site records.
    new_id: recorded with the content when it commits.

    overwrite: site paths to take from `new` even over an editor's change.
    Each is imported again whether or not the export changed it.

    reset: `new` wins everywhere, for a site that is only a copy of its export.
    What the site holds that neither export has is deleted, what both have that
    the site lost is made again, and what was changed on the site since the
    last deploy is taken back.

    review_changeset: the caller's look at the change-set before anything is
    applied; its return value goes in report["review"]. It refuses by raising.

    under: a container's path in the site (e.g. "en"): both exports are
    applied inside it as if it were their site (see `under.py`). The plan's
    paths are the site's, and nothing outside the container is looked at, by
    the reset or by the check for changes made on the site.

    keep: site paths a reset leaves alone, and all they hold: not deleted,
    not made again, not taken back (a folder that is not the export's).

    at_root: with `under`, the export's top-level paths whose items stay at
    the site root (a multilingual site's shared templates): applied, reset
    and checked there, the rest under the container.

    shared: site paths that hold both the export's items and the site's own
    (a language's folder: the pages people translated, in the export, and
    the site's machine translations of the rest). A reset deletes nothing
    there that neither export has; the export's items there are applied,
    made again and taken back as anywhere else.

    keep_settings: registry records in the export's site-settings.json that
    the site keeps as it has them (a multilingual site's languages).

    date_writes: each item the deploy writes is dated when it was written,
    not with the export's date (the source site's): for a site that keeps
    work made from its pages (their translations) up to date by modified
    dates. Before the deploy records its time, so the next deploy takes none
    of them for an editor's change.

    An item to be made whose UID the site already holds, elsewhere, refuses
    the deploy: made again it would be a second object with that UID.
    """
    options = {
        "previous_id": previous_id,
        "new_id": new_id,
        "commit": commit,
        "overwrite": overwrite,
        "reset": reset,
        "review_changeset": review_changeset,
        "ignored_fields": ignored_fields,
        "with_relations": with_relations,
        "whole_metadata": whole_metadata,
        "date_writes": date_writes,
        "keep": [path.strip("/") for path in keep],
        "at_root": [path.strip("/") for path in at_root],
        "shared": [path.strip("/") for path in shared],
        "keep_settings": list(keep_settings),
    }
    if under is None:
        if options["at_root"]:
            raise DeployRefused("at_root needs under: it names what stays outside it")
        return _deploy(site, Path(previous), Path(new), under=None, **options)
    under = under.strip("/")
    obj = site.unrestrictedTraverse(under, None)
    if obj is None or not getattr(obj.aq_base, "isPrincipiaFolderish", False):
        raise DeployRefused(f"under {under!r}: the site has no such container")
    container = Container(
        under, api.content.get_uuid(obj), obj.getId(), obj.portal_type
    )
    site_path = "/".join(site.getPhysicalPath())
    work = Path(tempfile.mkdtemp(prefix="deploy-under-"))
    try:
        return _deploy(
            site,
            export_under(
                Path(previous), work / "previous", container, site_path, at_root
            ),
            export_under(Path(new), work / "new", container, site_path, at_root),
            under=under,
            **options,
        )
    finally:
        shutil.rmtree(work)


def _deploy(  # noqa: C901
    site,
    previous: Path,
    new: Path,
    *,
    previous_id: str,
    new_id: str,
    commit: bool,
    overwrite: Iterable[str],
    reset: bool,
    review_changeset: Callable[[dict[str, Any]], Any] | None,
    ignored_fields: frozenset[str],
    with_relations: bool,
    whole_metadata: bool,
    date_writes: bool,
    under: str | None,
    keep: list[str],
    at_root: list[str],
    shared: list[str],
    keep_settings: list[str],
) -> dict[str, Any]:
    def looked_at(rel: str) -> bool:
        """Inside the container (the whole site without one) or in what stays
        at its root, and not kept."""
        inside = (
            under is None
            or rel == under
            or rel.startswith(under + "/")
            or rel.split("/", 1)[0] in at_root
        )
        kept = any(rel == path or rel.startswith(path + "/") for path in keep)
        return inside and not kept

    def the_site_s(rel: str) -> bool:
        """In a shared folder: what the site holds there is its own."""
        return any(rel == path or rel.startswith(path + "/") for path in shared)

    record_now = deployed(site)
    if record_now is None:
        raise DeployRefused(
            "no export recorded on the site: import one in full, then "
            "record(site, its_id) in the same transaction"
        )
    if record_now["export"] != previous_id:
        raise DeployRefused(
            f"the site was last deployed from {record_now['export']!r}, not "
            f"{previous_id!r}: pass that export as the previous one"
        )
    since = DateTime(record_now["at"])
    previous_tree, _ = load_exportimport_tree(Path(previous) / "content")
    new_tree, new_dirs = load_exportimport_tree(Path(new) / "content")
    plan = classify(
        previous_tree, new_tree, CompareRules(ignored_fields=ignored_fields)
    )

    overwrite_rels = [path.strip("/") for path in overwrite]
    for rel in overwrite_rels:
        if rel not in new_tree:
            raise DeployRefused(f"overwrite {rel!r}: the new export has no such item")
    report: dict[str, Any] = {}
    taken_back: list[str] = []
    if reset:
        # The container holds the export: never the site's own, whether or not
        # the export has a root that becomes it.
        site_rels = {rel for rel in all_rels(site) if looked_at(rel) and rel != under}
        site_only = _topmost({
            rel
            for rel in site_rels - set(new_tree) - set(previous_tree)
            if not the_site_s(rel)
        })
        plan.deletes += [rel for rel in site_only if rel not in plan.deletes]
        arriving = {*plan.creates, *plan.updates, *(m.dst for m in plan.moves)}
        # The container is the export's root, left out of site_rels above:
        # it is there (deploy checked), so it is never missing.
        missing = sorted(
            rel
            for rel in set(new_tree) & set(previous_tree)
            if rel not in site_rels
            and rel not in (SITE_ROOT, under)
            and rel not in arriving
        )
        for rel in missing:
            for bucket in (plan.noops, plan.states):
                if rel in bucket:
                    bucket.remove(rel)
            plan.creates.append(rel)
        taken_back = sorted(
            rel for rel in changed_since(site, since) & set(new_tree) if looked_at(rel)
        )
        report["reset"] = {
            "since": record_now["at"],
            "site_only": site_only,
            "missing": missing,
            "changed_on_site": taken_back,
        }
    for rel in [*overwrite_rels, *taken_back]:
        for bucket in (plan.noops, plan.states):
            if rel in bucket:
                bucket.remove(rel)
        if rel not in plan.updates and rel not in plan.creates:
            plan.updates.append(rel)

    found = conflicts(
        plan, previous_tree, new_tree, on_site(site, plan.written()), since
    )
    allowed = set(overwrite_rels) | set(taken_back)
    if reset:
        allowed |= set(found)
    report["conflicts"] = {rel: why for rel, why in found.items() if rel not in allowed}
    plan.warnings = sorted(report["conflicts"])

    plan.redirects += layout_redirects(
        _redirects(Path(new)),
        _redirects(Path(previous)),
        "/".join(site.getPhysicalPath()),
    )
    held = _held_elsewhere(site, {rel: new_tree[rel] for rel in plan.creates})
    if held:
        raise DeployRefused(
            "would make again what the site holds elsewhere, under the same UID: "
            + ", ".join(f"{rel} (held at {path})" for rel, path in held)
        )
    plan.base_tid = site._p_jar.db().storage.lastTransaction().hex()
    changeset = plan.to_changeset()
    if reset:
        changeset["site_only"] = report["reset"]["site_only"]
    report["plan"] = {k: v for k, v in changeset.items() if k != "warnings"}
    logger.info(
        "deploy %s -> %s: creates=%d updates=%d states=%d deletes=%d moves=%d "
        "conflicts=%d",
        previous_id,
        new_id,
        len(plan.creates),
        len(plan.updates),
        len(plan.states),
        len(plan.deletes),
        len(plan.moves),
        len(plan.warnings),
    )
    if review_changeset is not None:
        report["review"] = review_changeset(changeset)
    report["apply"] = apply_changeset(
        site,
        changeset,
        Path(new) / "content",
        dry_run=not commit,
        dir_for=new_dirs.__getitem__,
        with_relations=with_relations,
        whole_metadata=whole_metadata,
        date_writes=date_writes,
        before_commit=lambda: record(site, new_id),
        keep_settings=keep_settings,
    )
    return report
