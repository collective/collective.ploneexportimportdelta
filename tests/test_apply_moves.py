"""A renamed item keeps its place in its folder.

A delta renamed a file from `….pdf` to the same id without `.pdf`. Its folder
lists items in folder order, 25 to a page: the renamed item went from 21st to
last, and dropped off page 1.

`plone.api.content.move` renames in place only when `source.aq_parent is
target`, an identity test on acquisition wrappers. `apply_moves` traverses to
the target itself, so the wrapper is never the same one, and every rename was a
cut and paste to the end of the folder.
"""

from collective.ploneexportimportdelta.apply import apply_moves
from collective.ploneexportimportdelta.changeset import ChangeSet
from plone import api

import pytest


def test_a_rename_in_place_keeps_the_item_s_position(integration):
    portal = integration["portal"]
    with api.env.adopt_roles(["Manager"]):
        folder = api.content.create(
            container=portal, type="Document", id="files", title="Files"
        )
        for name in ("first", "renamed.pdf", "last"):
            api.content.create(container=folder, type="Document", id=name, title=name)
        report = {}
        apply_moves(
            portal,
            ChangeSet(
                moves=[{"src": "files/renamed.pdf", "dst": "files/renamed", "uid": ""}]
            ),
            report,
        )
    assert report["move"] == ["files/renamed.pdf -> files/renamed"]
    assert list(folder.objectIds()) == ["first", "renamed", "last"]


# A change-set lists a move for each item whose path changes, the items under
# a moved folder among them, by the paths the site had before any move.


def _folder_with(portal, folder_id: str, ids: tuple[str, ...]):
    folder = api.content.create(
        container=portal, type="Document", id=folder_id, title=folder_id
    )
    return folder, {
        name: api.content.create(
            container=folder, type="Document", id=name, title=name
        ).UID()
        for name in ids
    }


def test_an_item_under_a_moved_folder_takes_its_own_new_id(integration):
    """Moving the folder takes the item with it, so it is no longer at the
    path its own move names: it is found by its UID."""
    portal = integration["portal"]
    with api.env.adopt_roles(["Manager"]):
        folder, uids = _folder_with(portal, "old", ("page",))
        report = {}
        apply_moves(
            portal,
            ChangeSet(
                moves=[
                    {"src": "old", "dst": "new", "uid": folder.UID()},
                    {"src": "old/page", "dst": "new/renamed", "uid": uids["page"]},
                ]
            ),
            report,
        )
    assert list(portal["new"].objectIds()) == ["renamed"]
    assert portal["new"]["renamed"].UID() == uids["page"]
    assert report["move"] == ["old -> new", "old/page -> new/renamed"]


def test_two_items_swap_ids(integration):
    portal = integration["portal"]
    with api.env.adopt_roles(["Manager"]):
        folder, uids = _folder_with(portal, "folder", ("one", "two"))
        apply_moves(
            portal,
            ChangeSet(
                moves=[
                    {"src": "folder/one", "dst": "folder/two", "uid": uids["one"]},
                    {"src": "folder/two", "dst": "folder/one", "uid": uids["two"]},
                ]
            ),
            {},
        )
    assert folder["two"].UID() == uids["one"]
    assert folder["one"].UID() == uids["two"]
    assert sorted(folder.objectIds()) == ["one", "two"]


def test_a_move_onto_an_item_that_stays_is_refused(integration):
    portal = integration["portal"]
    with api.env.adopt_roles(["Manager"]):
        _, uids = _folder_with(portal, "folder", ("one", "two"))
        with pytest.raises(LookupError, match="folder/two"):
            apply_moves(
                portal,
                ChangeSet(
                    moves=[
                        {"src": "folder/one", "dst": "folder/two", "uid": uids["one"]}
                    ]
                ),
                {},
            )
