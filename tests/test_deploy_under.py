"""deploy, applied inside one container of the site (`under`).

A site can hold its export's content in a container rather than at its root
(a multilingual site keeps each language in its own folder). Under it, the
deploy's paths are the site's, and nothing outside the container is looked
at: not by the plan, not by a reset (which deletes only what the container
holds that neither export has), and not by its check for editors' changes.

`keep` names paths a reset leaves alone: a folder in the container that is
not the export's (shared assets, say) is neither deleted nor taken back.
"""

from __future__ import annotations

from collective.ploneexportimportdelta.delta import import_delta
from collective.ploneexportimportdelta.deploy import deploy
from collective.ploneexportimportdelta.deploy import DeployRefused
from collective.ploneexportimportdelta.deployed import deployed
from collective.ploneexportimportdelta.deployed import record
from plone import api
from test_deploy import ADDED
from test_deploy import CHANGED
from test_deploy import KEPT
from test_deploy import REMOVED
from test_deploy import second
from test_deploy import page
from test_deploy import write_export
from plone.uuid.interfaces import IMutableUUID
from test_import_under import write_site_root

import json
import pytest
import transaction


@pytest.fixture
def site(functional, tmp_path):
    """A site whose export lives in `en`, with a sibling `fr` the export is
    not, imported from the first export, which it records."""
    portal = functional["portal"]
    first = write_export(tmp_path / "first", [KEPT, CHANGED, REMOVED])
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal, "Document", id="en", title="English")
        fr = api.content.create(portal, "Document", id="fr", title="French")
        api.content.create(fr, "Document", id="page", title="Une page")
    transaction.commit()
    with api.env.adopt_roles(["Manager"]):
        import_delta(portal, first, deletes=[], counter=None, under="en")
        record(portal, "first")
    transaction.commit()
    return portal, first


def run(portal, previous, new, *, previous_id="first", new_id="second", **kw):
    with api.env.adopt_roles(["Manager"]):
        return deploy(
            portal, previous, new, previous_id=previous_id, new_id=new_id, **kw
        )


def test_it_applies_inside_the_container(site, tmp_path):
    portal, first = site
    report = run(portal, first, second(tmp_path), commit=True, under="en")
    assert report["apply"]["committed"] is True, report
    assert report["plan"]["creates"] == ["en/added"]
    assert report["plan"]["updates"] == ["en/changed"]
    assert report["plan"]["deletes"] == ["en/removed"]
    transaction.begin()
    en = portal["en"]
    assert en["changed"].title == "After"
    assert "added" in en and "removed" not in en
    assert "added" not in portal
    assert portal["fr"]["page"].title == "Une page"
    assert deployed(portal)["export"] == "second"


def test_a_reset_looks_only_inside_the_container(site, tmp_path):
    """What the container holds that neither export has is deleted; what is
    outside it, and was changed after the deploy, is not touched."""
    portal, first = site
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal["en"], "Document", id="made", title="Made")
        portal["fr"]["page"].title = "Changed in French"
        portal["fr"]["page"].reindexObject()
    transaction.commit()
    report = run(portal, first, second(tmp_path), commit=True, reset=True, under="en")
    assert report["apply"]["committed"] is True, report
    assert report["reset"]["site_only"] == ["en/made"]
    transaction.begin()
    assert "made" not in portal["en"]
    assert "fr" in portal
    assert portal["fr"]["page"].title == "Changed in French"


def test_a_reset_takes_back_a_change_in_the_container(site, tmp_path):
    portal, first = site
    with api.env.adopt_roles(["Manager"]):
        portal["en"]["kept"].title = "A tester's change"
        portal["en"]["kept"].reindexObject()
    transaction.commit()
    report = run(portal, first, second(tmp_path), commit=True, reset=True, under="en")
    assert report["reset"]["changed_on_site"] == ["en/kept"]
    transaction.begin()
    assert portal["en"]["kept"].title == KEPT["title"]


def test_a_reset_leaves_what_it_is_told_to_keep(site, tmp_path):
    portal, first = site
    with api.env.adopt_roles(["Manager"]):
        assets = api.content.create(portal["en"], "Document", id="assets")
        api.content.create(assets, "Document", id="logo", title="Logo")
    transaction.commit()
    report = run(
        portal,
        first,
        second(tmp_path),
        commit=True,
        reset=True,
        under="en",
        keep=["en/assets"],
    )
    assert report["apply"]["committed"] is True, report
    assert report["reset"]["site_only"] == []
    transaction.begin()
    assert portal["en"]["assets"]["logo"].title == "Logo"


def test_a_container_the_site_lacks_is_refused(site, tmp_path):
    portal, first = site
    with pytest.raises(DeployRefused, match="'de'"):
        run(portal, first, second(tmp_path), commit=True, under="de")


def test_without_under_nothing_changes(site, tmp_path):
    """The same exports applied at the root are a different site: ADDED lands
    there, not in the container."""
    portal, first = site
    report = run(portal, first, second(tmp_path), commit=False)
    assert ADDED["id"] in report["plan"]["creates"]


def test_an_export_s_site_root_is_the_container(functional, tmp_path):
    """An export taken from a whole site has a root: under a container, the
    root is the container, so a reset neither deletes it nor makes it again,
    and a change to the root's fields reaches the container."""
    portal = functional["portal"]
    root = {
        "@id": "/plone",
        "@type": "Plone Site",
        "UID": "1" * 32,
        "id": "plone",
        "title": "Home",
    }
    first = write_export(tmp_path / "first", [KEPT])
    write_site_root(first, root)
    new = write_export(tmp_path / "new", [KEPT, ADDED])
    write_site_root(new, {**root, "title": "New home"})
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal, "Document", id="en", title="English")
    transaction.commit()
    with api.env.adopt_roles(["Manager"]):
        import_delta(portal, first, deletes=[], counter=None, under="en")
        record(portal, "first")
    transaction.commit()
    report = run(portal, first, new, commit=True, reset=True, under="en")
    assert report["apply"]["committed"] is True, report
    assert report["reset"]["site_only"] == []
    assert report["reset"]["missing"] == []
    transaction.begin()
    assert portal["en"].title == "New home"
    assert "added" in portal["en"]


def test_an_unchanged_site_root_is_not_missing_from_the_container(functional, tmp_path):
    """The container is the export's root, so a reset never finds it missing,
    whether or not the root changed: one the exports agree on is left as it
    is, not made again."""
    portal = functional["portal"]
    root = {
        "@id": "/plone",
        "@type": "Plone Site",
        "UID": "1" * 32,
        "id": "plone",
        "title": "Home",
    }
    first = write_export(tmp_path / "first", [KEPT])
    write_site_root(first, root)
    new = write_export(tmp_path / "new", [KEPT, ADDED])
    write_site_root(new, root)
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal, "Document", id="en", title="English")
    transaction.commit()
    with api.env.adopt_roles(["Manager"]):
        import_delta(portal, first, deletes=[], counter=None, under="en")
        record(portal, "first")
    transaction.commit()
    report = run(portal, first, new, commit=False, reset=True, under="en")
    assert report["reset"]["missing"] == []
    assert report["plan"]["creates"] == ["en/added"]
    assert "en" not in report["plan"]["updates"]


# What stays at the site root while the rest goes under the container: a
# multilingual site keeps its shared, language-neutral folders (templates,
# say) there. `at_root` names them by their top-level path.

TEMPLATES = page("templates", "Templates", "7" * 32)
FOOTER = {
    **page("templates/site-footer", "Footer", "8" * 32),
    "id": "site-footer",
}


@pytest.fixture
def site_with_shared(functional, tmp_path):
    """The site of `site`, with the export's templates already at its root,
    shared by the languages."""
    portal = functional["portal"]
    first = write_export(tmp_path / "first", [KEPT, CHANGED, TEMPLATES, FOOTER])
    with api.env.adopt_roles(["Manager"]):
        api.content.create(portal, "Document", id="en", title="English")
        templates = api.content.create(
            portal, "Document", id="templates", title="Templates"
        )
        IMutableUUID(templates).set(TEMPLATES["UID"])
        footer = api.content.create(
            templates, "Document", id="site-footer", title="Footer"
        )
        IMutableUUID(footer).set(FOOTER["UID"])
        templates.reindexObject()
        footer.reindexObject()
    transaction.commit()
    with api.env.adopt_roles(["Manager"]):
        import_delta(
            portal,
            write_export(tmp_path / "pages", [KEPT, CHANGED]),
            deletes=[],
            counter=None,
            under="en",
        )
        record(portal, "first")
    transaction.commit()
    return portal, first


def test_what_stays_at_the_root_is_applied_there(site_with_shared, tmp_path):
    portal, first = site_with_shared
    new = write_export(
        tmp_path / "new",
        [
            KEPT,
            {**CHANGED, "title": "After"},
            TEMPLATES,
            {**FOOTER, "title": "New footer"},
        ],
    )
    report = run(
        portal, first, new, commit=True, reset=True, under="en", at_root=["templates"]
    )
    assert report["apply"]["committed"] is True, report
    assert report["reset"]["missing"] == []
    assert sorted(report["plan"]["updates"]) == ["en/changed", "templates/site-footer"]
    transaction.begin()
    assert portal["templates"]["site-footer"].title == "New footer"
    assert portal["en"]["changed"].title == "After"
    assert "templates" not in portal["en"]


def test_an_item_whose_uid_the_site_holds_elsewhere_is_refused(
    site_with_shared, tmp_path
):
    """Without `at_root`, the templates would be made again inside the
    container under UIDs the site already holds: refused, nothing written."""
    portal, first = site_with_shared
    with pytest.raises(DeployRefused, match="templates"):
        run(portal, first, first, commit=True, reset=True, under="en")
    transaction.begin()
    assert "templates" not in portal["en"]


def test_a_setting_the_site_keeps_is_left_alone_under_the_container(site, tmp_path):
    """A multilingual site's languages are its own setup's, whatever the
    export applied inside one language's folder says."""
    portal, first = site
    languages = "plone.available_languages"
    with api.env.adopt_roles(["Manager"]):
        api.portal.set_registry_record(languages, ["en", "fr"])
    transaction.commit()
    new = second(tmp_path)
    (new / "site-settings.json").write_text(
        '{"plone.available_languages": ["en", "de"]}'
    )
    report = run(portal, first, new, commit=True, under="en", keep_settings=[languages])
    assert report["apply"]["committed"] is True, report
    assert report["apply"]["site_settings"] == "unchanged"
    transaction.begin()
    assert api.portal.get_registry_record(languages) == ["en", "fr"]


# A folder at the root that both the export and the site put items in (a
# language's folder: the export's pages a person translated, and the site's
# own translations of the rest). `shared` names it: a reset applies, makes
# again and takes back the export's items there, and leaves the site's.

HAND = {**page("fr/hand", "À la main", "9" * 32), "id": "hand"}


def test_a_reset_leaves_the_site_s_own_items_in_a_shared_folder(site, tmp_path):
    portal, first = site
    new = write_export(tmp_path / "new", [KEPT, CHANGED, HAND])
    report = run(
        portal,
        first,
        new,
        commit=True,
        reset=True,
        under="en",
        at_root=["fr"],
        shared=["fr"],
    )
    assert report["apply"]["committed"] is True, report
    assert report["plan"]["creates"] == ["fr/hand"]
    assert report["reset"]["site_only"] == []
    transaction.begin()
    assert portal["fr"]["hand"].title == "À la main"
    assert portal["fr"]["page"].title == "Une page"
    assert portal["fr"].title == "French"


def test_a_reset_takes_back_a_change_to_the_export_s_item_in_a_shared_folder(
    site, tmp_path
):
    portal, first = site
    new = write_export(tmp_path / "new", [KEPT, CHANGED, HAND])
    options = {"reset": True, "under": "en", "at_root": ["fr"], "shared": ["fr"]}
    run(portal, first, new, commit=True, **options)
    transaction.begin()
    with api.env.adopt_roles(["Manager"]):
        portal["fr"]["hand"].title = "Changed on the site"
        portal["fr"]["hand"].reindexObject()
        api.content.create(portal["fr"], "Document", id="mine", title="Mine")
    transaction.commit()
    report = run(
        portal, new, new, previous_id="second", new_id="third", commit=True, **options
    )
    assert report["apply"]["committed"] is True, report
    assert report["reset"]["changed_on_site"] == ["fr/hand"]
    assert report["reset"]["site_only"] == []
    transaction.begin()
    assert portal["fr"]["hand"].title == "À la main"
    assert portal["fr"]["mine"].title == "Mine"


def write_path_export(where, items: list[dict]):
    """An export whose items' folders are named by their paths, one inside
    another (`section/` and `section/child/`), as a layout may name them."""
    content = where / "content"
    for data in items:
        folder = content / data["@id"].strip("/")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "data.json").write_text(json.dumps(data))
    (content / "__metadata__.json").write_text(
        json.dumps(
            {"_data_files_": [f"{d['@id'].strip('/')}/data.json" for d in items]}
        )
    )
    return where


def test_a_nested_item_of_a_path_named_export_goes_inside_the_container(
    site, tmp_path
):
    portal, first = site
    section = {**page("section", "Section", "e" * 32), "@type": "Folder"}
    child = {**page("child", "Child", "f" * 32), "@id": "/section/child"}
    new = write_path_export(
        tmp_path / "nested", [KEPT, CHANGED, REMOVED, section, child]
    )
    report = run(portal, first, new, commit=True, under="en")
    assert report["apply"]["committed"] is True, report
    transaction.begin()
    assert portal["en"]["section"]["child"].title == "Child"
    assert "section" not in portal
