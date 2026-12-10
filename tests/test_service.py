"""`@import-delta`: import_delta over REST, beside plone.exportimport's
`@import`. A deploy (POST) needs its permission; the deploy record (GET) is
anyone's.

GET answers the catalog counter; read it before exporting, so that whatever
changes during the export moves it. POST takes the partial export as a zip
(`file`, as `@import` does), `deletes` and `states` (JSON lists of UIDs), and
either that `counter` or `force`.
"""

from __future__ import annotations

from collective.ploneexportimportdelta import service
from collective.ploneexportimportdelta.delta import site_counter
from collective.ploneexportimportdelta.deployed import deployed
from collective.ploneexportimportdelta.deployed import record
from persistent.mapping import PersistentMapping
from plone import api
from plone.app.testing import SITE_OWNER_NAME
from plone.app.testing import SITE_OWNER_PASSWORD
from plone.app.testing import TEST_USER_NAME
from plone.app.testing import TEST_USER_PASSWORD
from plone.exportimport.importers import get_importer
from plone.exportimport.utils.zip_utils import export_to_zip
from test_deploy import ADDED
from test_deploy import CHANGED
from test_deploy import KEPT
from test_deploy import REMOVED
from test_deploy import write_export

import json
import pytest
import requests
import transaction


@pytest.fixture
def site(server, tmp_path):
    """A site imported in full, served over HTTP, and its counter."""
    portal = server["portal"]
    full = write_export(tmp_path / "full", [KEPT, CHANGED, REMOVED])
    with api.env.adopt_roles(["Manager"]):
        get_importer(portal).import_site(full)
    transaction.commit()
    return portal, site_counter(portal)


def call(portal, method: str, data: dict | None = None, export=None, auth=None):
    response = requests.request(
        method,
        f"{portal.absolute_url()}/@import-delta",
        headers={"Accept": "application/json"},
        auth=auth or (SITE_OWNER_NAME, SITE_OWNER_PASSWORD),
        data=data,
        files=None if export is None else {"file": export_to_zip(export)},
        timeout=60,
    )
    transaction.begin()  # see what the server committed
    return response.json(), response.status_code


def test_get_answers_the_counter(site):
    portal, counter = site
    body, status = call(portal, "GET")
    assert status == 200
    assert body == {
        "counter": counter,
        "export": None,
        "at": None,
        "deployed_counter": None,
    }


# A deploy can name the export it deploys (a git commit, a bucket object): the
# site records it in the deploy's own transaction, and GET answers it. A caller
# then asks the site which export it holds, so two deploys queued one behind
# the other cannot plan from a stale record of their own.


def test_get_answers_the_export_the_site_holds(site):
    portal, _counter = site
    record(portal, "a1b2c3")
    transaction.commit()
    body, status = call(portal, "GET")
    assert status == 200
    assert body["export"] == "a1b2c3"
    assert body["at"] == deployed(portal)["at"]
    assert body["counter"] == site_counter(portal)


def test_a_deploy_records_the_export_it_names(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}])
    data = {"deletes": "[]", "counter": str(counter), "export": "d4e5f6"}
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert body["committed"] is True
    assert deployed(portal)["export"] == "d4e5f6"
    assert call(portal, "GET")[0]["export"] == "d4e5f6"


def test_get_answers_the_counter_the_last_deploy_left(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}])
    data = {"deletes": "[]", "counter": str(counter), "export": "d4e5f6"}
    posted, _ = call(portal, "POST", data, delta)
    body, _ = call(portal, "GET")
    assert body["deployed_counter"] == posted["counter"] == body["counter"]


def test_a_dry_run_records_nothing(site, tmp_path):
    portal, counter = site
    record(portal, "a1b2c3")
    transaction.commit()
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}])
    data = {
        "deletes": "[]",
        "counter": str(counter),
        "export": "d4e5f6",
        "dry_run": "true",
    }
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert deployed(portal)["export"] == "a1b2c3"


def test_a_refused_deploy_records_nothing(site, tmp_path):
    portal, counter = site
    record(portal, "a1b2c3")
    transaction.commit()
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}])
    data = {"deletes": "[]", "counter": str(counter - 1), "export": "d4e5f6"}
    body, status = call(portal, "POST", data, delta)
    assert status == 409, body
    assert deployed(portal)["export"] == "a1b2c3"


def test_post_deploys_and_answers_the_next_counter(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [{**CHANGED, "title": "After"}, ADDED])
    data = {"deletes": json.dumps([REMOVED["UID"]]), "counter": str(counter)}
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert body["committed"] is True
    assert portal["changed"].title == "After"
    assert "removed" not in portal
    assert body["counter"] == site_counter(portal)


def test_states_are_transitioned_and_not_imported(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [{**KEPT, "review_state": "published"}])
    data = {"states": json.dumps([KEPT["UID"]]), "counter": str(counter)}
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert body["plan"]["states"] == ["kept"]
    assert body["plan"]["updates"] == []
    transaction.begin()
    assert api.content.get_state(obj=portal["kept"]) == "published"


def test_a_dry_run_answers_the_plan(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [ADDED])
    data = {"counter": str(counter), "dry_run": "true"}
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert body["committed"] is False
    assert body["plan"]["creates"] == ["added"]
    assert "added" not in portal


def test_a_stale_counter_is_a_409_with_the_current_one(site, tmp_path):
    portal, counter = site
    with api.env.adopt_roles(["Manager"]):
        portal["kept"].reindexObject()
    transaction.commit()
    delta = write_export(tmp_path / "delta", [ADDED])
    body, status = call(portal, "POST", {"counter": str(counter)}, delta)
    assert status == 409
    assert body["counter"] == site_counter(portal) != counter
    assert "added" not in portal


def test_force_takes_the_place_of_a_counter(site, tmp_path):
    portal, _ = site
    with api.env.adopt_roles(["Manager"]):
        portal["kept"].reindexObject()
    transaction.commit()
    delta = write_export(tmp_path / "delta", [ADDED])
    body, status = call(portal, "POST", {"force": "true"}, delta)
    assert status == 200, body
    assert body["committed"] is True


@pytest.mark.parametrize(
    "check",
    [{}, {"counter": "1", "force": "true"}],
    ids=["neither", "both"],
)
def test_it_needs_a_counter_or_force(site, tmp_path, check):
    portal, _ = site
    delta = write_export(tmp_path / "delta", [ADDED])
    body, status = call(portal, "POST", check, delta)
    assert status == 400
    assert "counter" in body["error"]


def test_a_deploy_needs_the_import_permission(site, tmp_path):
    portal, counter = site
    delta = write_export(tmp_path / "delta", [ADDED])
    _, status = call(
        portal,
        "POST",
        {"counter": str(counter)},
        delta,
        auth=(TEST_USER_NAME, TEST_USER_PASSWORD),
    )
    assert status == 401
    assert "added" not in portal


def test_anyone_may_read_the_deploy_record(site):
    """What the site was last deployed from and its counters: a deploy plans
    from it with one request, no credentials. Nothing in it is private."""
    portal, counter = site
    with api.env.adopt_roles(["Manager"]):
        record(portal, "abc123", counter=counter)
    transaction.commit()

    response = requests.get(
        f"{portal.absolute_url()}/@import-delta",
        headers={"Accept": "application/json"},
        timeout=60,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["export"] == "abc123"
    assert body["deployed_counter"] == counter


def test_a_report_holding_zodb_types_is_answered(site, tmp_path, monkeypatch):
    """The report carries what the site hands back (catalog metadata is a
    PersistentMapping); the answer is JSON all the same."""
    portal, counter = site
    monkeypatch.setattr(
        service,
        "import_delta",
        lambda *a, **kw: {"committed": False, "scales": PersistentMapping({"a": 1})},
    )
    delta = write_export(tmp_path / "delta", [ADDED])
    body, status = call(
        portal, "POST", {"counter": str(counter), "dry_run": "true"}, delta
    )
    assert status == 200, body
    assert body["scales"] == {"a": 1}


def test_under_applies_it_inside_a_container(site, tmp_path):
    portal, _ = site
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal, "Document", id="tree", title="Tree")
    transaction.commit()
    delta = write_export(tmp_path / "delta", [ADDED])
    data = {"force": "true", "under": "tree"}
    body, status = call(portal, "POST", data, delta)
    assert status == 200, body
    assert body["plan"]["creates"] == ["tree/added"]
    assert "added" in portal["tree"] and "added" not in portal
