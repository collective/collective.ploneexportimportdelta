"""What a deploy writes follows the site's type rules, as an editor's adding
does: an item goes only in a container its type is allowed in, by the
container's type (its FTI's allowed types) and by its own constraints (the
editor's "Restrictions"). The importer creates items without that check, so
an export could put a folder where no editor could, and anything that later
copies the site's structure (machine translation) would fail on it. The apply
checks what it wrote before it commits; a dry run reports the same, and
nothing is written either way.
"""

from __future__ import annotations

from collective.ploneexportimportdelta.apply import TypeRulesBroken
from collective.ploneexportimportdelta.deploy import deploy
from collective.ploneexportimportdelta.deployed import record
from pathlib import Path
from plone import api
from plone.dexterity.utils import createContent
from plone.exportimport.importers import get_importer
from Products.CMFPlone.interfaces.constrains import ENABLED
from Products.CMFPlone.interfaces.constrains import ISelectableConstrainTypes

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
FOLDER_IN_BOX = item("box/inner", "Folder", "c" * 32)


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
    """A site holding /box, which allows only pages."""
    portal = functional["portal"]
    first = write_export(tmp_path / "first", [BOX])
    with api.env.adopt_roles(["Manager"]):
        get_importer(portal).import_site(first)
        record(portal, "first")
    constraints = ISelectableConstrainTypes(portal["box"])
    constraints.setConstrainTypesMode(ENABLED)
    constraints.setLocallyAllowedTypes(["Document"])
    constraints.setImmediatelyAddableTypes(["Document"])
    transaction.commit()
    return portal, first


def run_from(portal, previous, new, **kw):
    """A deploy from `previous`, recorded first as the site's export."""
    with api.env.adopt_roles(["Manager"]):
        record(portal, "previous")
    transaction.commit()
    with api.env.adopt_roles(["Manager"]):
        return deploy(
            portal, previous, new, previous_id="previous", new_id="second", **kw
        )


def run(portal, previous, new, **kw):
    with api.env.adopt_roles(["Manager"]):
        return deploy(portal, previous, new, previous_id="first", new_id="second", **kw)


@pytest.mark.parametrize("commit", [True, False], ids=["apply", "dry-run"])
def test_an_item_its_container_s_restrictions_don_t_allow_is_refused(
    site, tmp_path, commit
):
    portal, first = site
    new = write_export(tmp_path / "second", [BOX, PAGE_IN_BOX, FOLDER_IN_BOX])

    with pytest.raises(TypeRulesBroken, match="box/inner: Folder isn't allowed in"):
        run(portal, first, new, commit=commit)

    transaction.begin()
    assert "page" not in portal["box"] and "inner" not in portal["box"]


def test_an_item_its_container_s_type_doesn_t_allow_is_refused(site, tmp_path):
    portal, first = site
    fti = portal.portal_types["Folder"]
    fti.filter_content_types = True
    fti.allowed_content_types = ("Document",)
    ISelectableConstrainTypes(portal["box"]).setConstrainTypesMode(0)  # off
    transaction.commit()
    new = write_export(tmp_path / "second", [BOX, FOLDER_IN_BOX])

    with pytest.raises(TypeRulesBroken, match="box/inner: Folder isn't allowed in"):
        run(portal, first, new, commit=True)


def test_an_item_its_container_allows_is_written(site, tmp_path):
    portal, first = site
    new = write_export(tmp_path / "second", [BOX, PAGE_IN_BOX])

    report = run(portal, first, new, commit=True)

    assert report["apply"]["committed"] is True
    transaction.begin()
    assert "page" in portal["box"]


def test_an_update_to_an_item_already_where_the_rules_don_t_allow_goes_through(
    site, tmp_path
):
    """Only creating or moving an item places it: an update leaves it where it
    is. A site's own folders that no type rule allows (a multilingual site's
    language folders, which plone.app.multilingual makes) are updated by
    every deploy that changes them."""
    portal, _ = site
    # A folder already in /box, which doesn't allow folders: put there
    # without the check, as an import (or plone.app.multilingual) does.
    portal["box"]._setObject(
        "inner", createContent("Folder", id="inner", title="Inner")
    )
    transaction.commit()
    inner = {**FOLDER_IN_BOX, "UID": portal["box"]["inner"].UID()}
    record_export = write_export(tmp_path / "with-inner", [BOX, inner])
    changed = write_export(
        tmp_path / "second", [BOX, {**inner, "title": "Inner, changed"}]
    )

    report = run_from(portal, record_export, changed, commit=True)

    assert report["apply"]["committed"] is True
    transaction.begin()
    assert portal["box"]["inner"].title == "Inner, changed"
