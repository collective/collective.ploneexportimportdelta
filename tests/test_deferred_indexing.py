"""An apply indexes each item once, in its own transaction.

The importer reindexes an item after each thing it sets (its UID, state,
dates), and searches the catalog between them. Each search processes the
indexing queue first, so little in it was ever merged: an item was indexed in
full twice, and every processing joined a hook of its own to the transaction,
all run while the database is locked.
"""

from __future__ import annotations

from AccessControl import getSecurityManager
from collections import Counter
from collective.ploneexportimportdelta.deploy import deploy
from collective.ploneexportimportdelta.deployed import record
from collective.ploneexportimportdelta.indexing import deferred_indexing
from collective.ploneexportimportdelta.indexing import DeferredContentImporter
from pathlib import Path
from plone import api
from plone.app.linkintegrity.utils import getIncomingLinks
from Products.CMFCore import indexing as cmf_indexing
from Products.CMFPlone.CatalogTool import CatalogTool

import json
import pytest
import threading
import transaction


ITEMS = 12
MODIFIED = "2021-01-01T00:00:00+00:00"


def uid(number: int) -> str:
    return f"{number + 1:032x}"


def page(number: int) -> dict:
    """A published, dated page that links to the one before it by its UID."""
    return {
        "@id": f"/p{number}",
        "@type": "Document",
        "UID": uid(number),
        "id": f"p{number}",
        "title": f"Page {number}",
        "review_state": "published",
        "created": "2020-01-01T00:00:00+00:00",
        "modified": MODIFIED,
        "blocks": {
            "text": {
                "@type": "slate",
                "value": [
                    {
                        "type": "p",
                        "children": [
                            {
                                "type": "link",
                                "data": {
                                    "url": f"resolveuid/{uid(max(number - 1, 0))}"
                                },
                                "children": [{"text": f"word{number}"}],
                            }
                        ],
                    }
                ],
            }
        },
        "blocks_layout": {"items": ["text"]},
    }


def write_export(
    where: Path, items: list[dict], relations: list[dict] | None = None
) -> Path:
    content = where / "content"
    content.mkdir(parents=True)
    for data in items:
        (content / data["UID"]).mkdir()
        (content / data["UID"] / "data.json").write_text(json.dumps(data))
    metadata = {
        "_data_files_": [f"{d['UID']}/data.json" for d in items],
        "ordering": {d["UID"]: position for position, d in enumerate(items)},
        "local_roles": {
            d["UID"]: {"local_roles": {"someone": ["Editor"]}} for d in items
        },
    }
    (content / "__metadata__.json").write_text(json.dumps(metadata))
    if relations:
        (where / "relations.json").write_text(json.dumps(relations))
    return where


@pytest.fixture
def site(functional):
    portal = functional["portal"]
    portal.portal_workflow.setDefaultChain("simple_publication_workflow")
    record(portal, "first")
    transaction.commit()
    return portal


def run(
    portal, tmp_path: Path, items: list[dict], relations: list[dict] | None = None
) -> dict:
    with api.env.adopt_roles(["Manager"]):
        report = deploy(
            portal,
            write_export(tmp_path / "first", []),
            write_export(tmp_path / "second", items, relations),
            previous_id="first",
            new_id="second",
            commit=True,
        )
    assert report["apply"]["committed"] is True, report
    transaction.begin()
    return report


def entry(portal, path: str) -> tuple[dict, dict]:
    """What the catalog holds for an item, its lists in one order."""
    catalog = portal.portal_catalog
    rid = catalog.getrid(path)
    indexed = {
        name: sorted(map(str, value)) if isinstance(value, (list, tuple)) else value
        for name, value in catalog.getIndexDataForRID(rid).items()
    }
    return indexed, catalog.getMetadataForRID(rid)


@pytest.fixture
def full(monkeypatch) -> Counter[str]:
    """How many times each path is indexed in full."""
    full: Counter[str] = Counter()
    catalog_object = CatalogTool.catalog_object

    def counted(self, obj, uid=None, idxs=None, *args, **kwargs):
        if not idxs:
            full["/".join(obj.getPhysicalPath())] += 1
        return catalog_object(self, obj, uid, idxs, *args, **kwargs)

    monkeypatch.setattr(CatalogTool, "catalog_object", counted)
    return full


def test_each_item_is_indexed_in_full_once(site, tmp_path, full):
    run(site, tmp_path, [page(number) for number in range(ITEMS)])
    assert {path: n for path, n in full.items() if path != "/plone"} == {
        f"/plone/p{number}": 1 for number in range(ITEMS)
    }


def test_an_item_several_relate_to_is_reindexed_for_them_once(site, tmp_path, full):
    """Once when it's made, and once when its relations are."""
    related = [
        {"from_uuid": uid(n), "to_uuid": uid(0), "from_attribute": "relatedItems"}
        for n in range(1, ITEMS)
    ]
    report = run(site, tmp_path, [page(number) for number in range(ITEMS)], related)
    assert report["apply"]["relations"]["restored"] == ITEMS - 1
    assert full["/plone/p0"] == 2


def test_an_item_a_restored_relation_points_to_keeps_its_date(site, tmp_path):
    """The relation's target is reindexed, not written: an apply that changes
    only the page a relation is from leaves the date of the one it points to
    alone, as it does every other item it didn't write."""
    with api.env.adopt_roles(["Manager"]):
        deploy(
            site,
            write_export(tmp_path / "first", []),
            write_export(tmp_path / "second", [page(0), page(1)]),
            previous_id="first",
            new_id="second",
            commit=True,
        )
        transaction.begin()
        changed = {**page(1), "title": "Page 1, changed"}
        report = deploy(
            site,
            tmp_path / "second",
            write_export(
                tmp_path / "third",
                [page(0), changed],
                [
                    {
                        "from_uuid": uid(1),
                        "to_uuid": uid(0),
                        "from_attribute": "relatedItems",
                    }
                ],
            ),
            previous_id="second",
            new_id="third",
            commit=True,
        )
    transaction.begin()
    assert report["apply"]["relations"]["restored"] == 1
    assert site["p1"].title == "Page 1, changed"
    assert site["p0"].modified().ISO8601() == "2021-01-01T00:00:00+00:00"
    [brain] = site.portal_catalog.unrestrictedSearchResults(UID=uid(0))
    assert brain.modified.ISO8601() == "2021-01-01T00:00:00+00:00"


def test_a_relation_the_site_has_is_not_restored_again(site, tmp_path):
    """relations.json comes whole with every delta: one the site already has
    is left as it is, whoever the apply runs as. plone.api's relation lookup
    leaves out a relation whose ends the current user may not View, and the
    apply's user (here too) may not: every relation read as missing, was
    restored again, and its target reindexed, every apply."""
    related = {
        "from_uuid": uid(1),
        "to_uuid": uid(0),
        "from_attribute": "relatedItems",
    }
    with api.env.adopt_roles(["Manager"]):
        deploy(
            site,
            write_export(tmp_path / "first", []),
            write_export(tmp_path / "second", [page(0), page(1)], [related]),
            previous_id="first",
            new_id="second",
            commit=True,
        )
    transaction.begin()
    with api.env.adopt_roles(["Manager"]):
        [relation] = api.relation.get(
            source=site["p1"], relationship="relatedItems", unrestricted=True
        )
        assert not getSecurityManager().checkPermission("View", relation.from_object)
        changed = {**page(1), "title": "Page 1, changed"}
        report = deploy(
            site,
            tmp_path / "second",
            write_export(tmp_path / "third", [page(0), changed], [related]),
            previous_id="second",
            new_id="third",
            commit=True,
        )
    transaction.begin()
    assert report["apply"]["relations"]["restored"] == 0
    assert report["apply"]["relations"]["already_there"] == 1
    assert [rel.to_object for rel in site["p1"].relatedItems] == [site["p0"]]


def test_the_transaction_s_hooks_don_t_grow_with_the_items(site, tmp_path, monkeypatch):
    hooks = []
    joined = cmf_indexing.QueueTM.register

    def register(self):
        if not self.registered:
            hooks.append(self)
        joined(self)

    monkeypatch.setattr(cmf_indexing.QueueTM, "register", register)
    run(site, tmp_path, [page(number) for number in range(ITEMS)])
    assert len(hooks) < ITEMS


def test_the_catalog_is_what_reindexing_each_item_gives(site, tmp_path):
    run(site, tmp_path, [page(number) for number in range(ITEMS)])
    paths = [f"/plone/p{number}" for number in range(ITEMS)]
    after_the_deploy = {path: entry(site, path) for path in paths}
    for path in paths:
        obj = site.unrestrictedTraverse(path)
        site.portal_catalog.catalog_object(obj, path)
    assert after_the_deploy == {path: entry(site, path) for path in paths}


def test_an_item_links_to_one_the_same_deploy_made(site, tmp_path):
    run(site, tmp_path, [page(number) for number in range(ITEMS)])
    with api.env.adopt_roles(["Manager"]):
        incoming = [link.from_object.getId() for link in getIncomingLinks(site["p3"])]
    assert incoming == ["p4"]


def test_more_items_than_the_importer_takes_between_savepoints(
    site, tmp_path, monkeypatch
):
    monkeypatch.setattr(DeferredContentImporter, "savepoint_after", 5)
    run(site, tmp_path, [page(number) for number in range(ITEMS)])
    found = site.portal_catalog.unrestrictedSearchResults(portal_type="Document")
    assert len(found) == ITEMS
    assert {brain.modified.year() for brain in found} == {2021}


def test_only_this_thread_s_searches_leave_the_queue(integration):
    """A deploy to a running site: an editor's search in another thread still
    sees what that editor just saved."""
    queued = (cmf_indexing.INDEX, integration["portal"], None, None)
    queue = cmf_indexing.getQueue()
    queue.process()
    elsewhere = []

    def another_editor():
        queue.queue.append(queued)
        elsewhere.append(queue.length())

    with deferred_indexing():
        queue.queue.append(queued)
        assert cmf_indexing.processQueue() == 0
        thread = threading.Thread(target=another_editor)
        thread.start()
        thread.join()
        assert queue.queue == [queued]
    queue.clear()
    assert elsewhere == [1]


def test_searches_process_the_queue_again_after_an_import_that_failed(integration):
    queue = cmf_indexing.getQueue()
    with pytest.raises(LookupError), deferred_indexing():
        raise LookupError("the import failed")
    with api.env.adopt_roles(["Manager"]):
        made = api.content.create(
            container=integration["portal"], type="Document", id="later", title="Later"
        )
    assert api.content.find(UID=made.UID())
    assert queue.length() == 0
