"""An item whose type changed in the export is converted in place.

The importer updates the item at a path, whatever its type: a Folder the new
export has as a Document stayed a Folder, and nothing removes and re-adds it
(that would delete everything in it). The apply converts it first, before the
update: its portal_type and its class (its FTI's), keeping its UID, its
contents, its history and its path, then reindexes it. Converting a container
to an item would orphan its contents, so it's refused, as is an item at the
path that isn't the export's (another UID). A dry run reports each conversion
and writes nothing.
"""

from __future__ import annotations

from Acquisition import aq_base
from collective.ploneexportimportdelta.apply import RetypeRefused
from collective.ploneexportimportdelta.deploy import deploy
from collective.ploneexportimportdelta.deployed import record
from pathlib import Path
from plone import api
from plone.dexterity.utils import resolveDottedName
from plone.exportimport.importers import get_importer

import json
import pytest
import transaction


def item(path: str, type_: str, uid: str) -> dict:
    return {
        "@id": f"/{path}",
        "@type": type_,
        "UID": uid,
        "id": path.rsplit("/", 1)[-1],
        "title": path,
    }


BOX = item("box", "Folder", "a" * 32)
PAGE_IN_BOX = item("box/page", "Document", "b" * 32)
BOX_AS_PAGE = item("box", "Document", "a" * 32)


def write_export(where: Path, items: list[dict]) -> Path:
    content = where / "content"
    content.mkdir(parents=True)
    for data in items:
        (content / data["UID"]).mkdir()
        (content / data["UID"] / "data.json").write_text(json.dumps(data))
    (content / "__metadata__.json").write_text(
        json.dumps({"_data_files_": [f"{d['UID']}/data.json" for d in items]})
    )
    return where


@pytest.fixture
def site(functional, tmp_path):
    """A site holding the folder /box, with a page in it."""
    portal = functional["portal"]
    first = write_export(tmp_path / "first", [BOX, PAGE_IN_BOX])
    with api.env.adopt_roles(["Manager"]):
        get_importer(portal).import_site(first)
        record(portal, "first")
    transaction.commit()
    return portal, first


def run(portal, previous, new, **kw):
    with api.env.adopt_roles(["Manager"]):
        return deploy(portal, previous, new, previous_id="first", new_id="second", **kw)


def type_class(portal, portal_type: str) -> type:
    return resolveDottedName(portal.portal_types[portal_type].klass)


def test_a_folder_the_export_has_as_a_page_becomes_one(site, tmp_path):
    portal, first = site
    new = write_export(tmp_path / "second", [BOX_AS_PAGE, PAGE_IN_BOX])

    report = run(portal, first, new, commit=True)

    transaction.begin()
    box = portal["box"]
    assert box.portal_type == "Document"
    assert type(aq_base(box)) is type_class(portal, "Document")
    assert box.UID() == "a" * 32
    assert box["page"].UID() == "b" * 32
    assert report["apply"]["retype"] == [
        {"path": "box", "from": "Folder", "to": "Document"}
    ]


def test_a_retyped_item_is_catalogued_as_its_new_type(site, tmp_path):
    portal, first = site
    new = write_export(tmp_path / "second", [BOX_AS_PAGE, PAGE_IN_BOX])

    run(portal, first, new, commit=True)

    transaction.begin()
    brain = api.content.find(UID="a" * 32)[0]
    assert brain.portal_type == "Document"


def test_a_retyped_item_keeps_the_export_s_date(site, tmp_path):
    """Converting it reindexes it, which doesn't date it: its dates are the
    export's, as the update writes them, on the item and in the catalog."""
    portal, first = site
    dated = {
        **BOX_AS_PAGE,
        "created": "2020-01-01T00:00:00+00:00",
        "modified": "2021-01-01T00:00:00+00:00",
    }
    new = write_export(tmp_path / "second", [dated, PAGE_IN_BOX])

    run(portal, first, new, commit=True)

    transaction.begin()
    assert portal["box"].modified().ISO8601() == "2021-01-01T00:00:00+00:00"
    [brain] = portal.portal_catalog.unrestrictedSearchResults(UID="a" * 32)
    assert brain.modified.ISO8601() == "2021-01-01T00:00:00+00:00"


def test_a_dry_run_reports_the_retype_and_writes_nothing(site, tmp_path):
    portal, first = site
    new = write_export(tmp_path / "second", [BOX_AS_PAGE, PAGE_IN_BOX])

    report = run(portal, first, new, commit=False)

    assert report["apply"]["retype"] == [
        {"path": "box", "from": "Folder", "to": "Document"}
    ]
    transaction.begin()
    assert portal["box"].portal_type == "Folder"


def test_a_container_isn_t_made_an_item(site, tmp_path):
    portal, first = site
    box_as_link = {**item("box", "Link", "a" * 32), "remoteUrl": "https://x.test"}
    new = write_export(tmp_path / "second", [box_as_link, PAGE_IN_BOX])

    with pytest.raises(RetypeRefused, match="box: a Folder holds content"):
        run(portal, first, new, commit=True)

    transaction.begin()
    assert portal["box"].portal_type == "Folder"
    assert "page" in portal["box"]


def test_an_item_at_the_path_with_another_uid_isn_t_retyped(site, tmp_path):
    portal, first = site
    other_box = item("box", "Document", "d" * 32)
    new = write_export(tmp_path / "second", [other_box, PAGE_IN_BOX])

    with pytest.raises(RetypeRefused, match="box: the site's Folder is"):
        run(portal, first, new, commit=True)

    transaction.begin()
    assert portal["box"].portal_type == "Folder"
