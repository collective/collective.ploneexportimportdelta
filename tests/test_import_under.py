"""import_delta(under=...): an export applied below one container of the
site, as if that container were the export's site.

The export's paths are read as paths inside the container: `/about` is
`<under>/about`, and the export's site root is the container itself (its
fields and blocks, keeping the container's own id, UID and type). Nothing
outside the container is touched: a delete, or a UID the site holds
elsewhere, refuses the whole delta.
"""

from __future__ import annotations

from collective.ploneexportimportdelta.delta import import_delta
from pathlib import Path
from plone import api
from plone.app.redirector.interfaces import IRedirectionStorage
from plone.uuid.interfaces import IMutableUUID
from test_deploy import ADDED
from test_deploy import CHANGED
from test_deploy import page
from test_deploy import write_export
from zope.component import getUtility

import json
import pytest
import transaction


@pytest.fixture
def portal(functional):
    """A site whose content lives in the container `tree`, with one item
    outside it."""
    portal = functional["portal"]
    with api.env.adopt_roles(["Manager"]):
        tree = api.content.create(portal, "Document", id="tree", title="Tree")
        for parent, id_, title, uid in (
            (tree, "changed", "Before", CHANGED["UID"]),
            (portal, "outside", "Outside", "e" * 32),
        ):
            obj = api.content.create(parent, "Document", id=id_, title=title)
            IMutableUUID(obj).set(uid)
            obj.reindexObject()
    transaction.commit()
    return portal


def deploy(portal, delta, **kw):
    with api.env.adopt_roles(["Manager"]):
        return import_delta(
            portal, delta, deletes=kw.pop("deletes", []), counter=None, **kw
        )


def write_site_root(export: Path, data: dict) -> None:
    root = export / "content" / "plone_site_root"
    root.mkdir()
    (root / "data.json").write_text(json.dumps(data))
    metadata_file = export / "content" / "__metadata__.json"
    metadata = json.loads(metadata_file.read_text())
    metadata["_data_files_"].insert(0, "plone_site_root/data.json")
    metadata_file.write_text(json.dumps(metadata))


def test_items_land_under_the_container(portal, tmp_path):
    delta = write_export(tmp_path / "delta", [ADDED])
    report = deploy(portal, delta, under="tree")
    assert report["committed"] is True, report
    assert report["plan"]["creates"] == ["tree/added"]
    transaction.begin()
    assert portal["tree"]["added"].title == "Added"
    assert "added" not in portal


def test_an_item_already_under_the_container_is_updated(portal, tmp_path):
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}])
    report = deploy(portal, delta, under="tree")
    assert report["plan"]["updates"] == ["tree/changed"]
    assert report["plan"]["creates"] == []
    transaction.begin()
    assert portal["tree"]["changed"].title == "After"


def test_a_nested_item_lands_under_its_parent_in_the_container(portal, tmp_path):
    child = page("changed/child", "Child", "f" * 32)
    child["id"] = "child"
    delta = write_export(tmp_path / "delta", [child])
    deploy(portal, delta, under="tree")
    transaction.begin()
    assert portal["tree"]["changed"]["child"].title == "Child"


def test_the_site_root_applies_to_the_container(portal, tmp_path):
    site_uid = "1" * 32
    delta = write_export(
        tmp_path / "delta",
        [
            page(
                "added",
                "Added",
                ADDED["UID"],
                parent={"@id": "/plone", "UID": site_uid},
            )
        ],
    )
    write_site_root(
        delta,
        {
            "@id": "/plone",
            "@type": "Plone Site",
            "UID": site_uid,
            "id": "plone",
            "title": "Home",
            "description": "The home page",
        },
    )
    tree = portal["tree"]
    uid, portal_title = tree.UID(), portal.title
    report = deploy(portal, delta, under="tree")
    assert report["committed"] is True, report
    assert report["plan"]["updates"] == ["tree"]
    transaction.begin()
    tree = portal["tree"]
    assert (tree.title, tree.description) == ("Home", "The home page")
    assert (tree.getId(), tree.UID(), tree.portal_type) == ("tree", uid, "Document")
    assert portal.title == portal_title
    assert portal["tree"]["added"].title == "Added"


def test_a_delete_outside_the_container_refuses_it(portal, tmp_path):
    delta = write_export(tmp_path / "delta", [ADDED])
    with pytest.raises(LookupError, match="outside"):
        deploy(portal, delta, under="tree", deletes=["e" * 32])
    transaction.begin()
    assert "outside" in portal and "added" not in portal["tree"]


def test_a_uid_the_site_holds_outside_the_container_refuses_it(portal, tmp_path):
    # Not moved in: what is outside the container is not the export's.
    delta = write_export(tmp_path / "delta", [page("outside", "Taken", "e" * 32)])
    with pytest.raises(LookupError, match="outside"):
        deploy(portal, delta, under="tree")
    transaction.begin()
    assert portal["outside"].title == "Outside"


def test_a_container_the_site_lacks_fails(portal, tmp_path):
    delta = write_export(tmp_path / "delta", [ADDED])
    with pytest.raises(LookupError, match="no-such"):
        deploy(portal, delta, under="no-such")


def test_redirects_are_stored_as_the_export_gives_them(portal, tmp_path):
    """Under a container, as without one: the export's redirects name the
    paths its maker meant (a conversion that knows its pages go into a
    language folder writes them there), and the delta does not move them."""
    delta = write_export(tmp_path / "delta", [])
    site_path = "/".join(portal.getPhysicalPath())
    (delta / "redirects.json").write_text(
        json.dumps({f"{site_path}/tree/old-name": f"{site_path}/tree/changed"})
    )
    deploy(portal, delta, under="tree")
    transaction.begin()
    storage = getUtility(IRedirectionStorage)
    assert storage.get(f"{site_path}/tree/old-name") == f"{site_path}/tree/changed"
    assert storage.get(f"{site_path}/tree/tree/old-name") is None


def test_the_export_on_disk_is_left_as_it_was(portal, tmp_path):
    delta = write_export(tmp_path / "delta", [ADDED])
    before = (delta / "content" / ADDED["UID"] / "data.json").read_text()
    deploy(portal, delta, under="tree")
    assert (delta / "content" / ADDED["UID"] / "data.json").read_text() == before
