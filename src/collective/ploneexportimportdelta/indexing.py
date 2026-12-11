"""Index each imported item once, not after everything the importer sets.

Plone queues indexing and merges what's queued for the same item, but every
catalog search processes the queue first, so that it finds what was just
changed. The importer searches between its steps (its lookups by UID, and
reindexObjectSecurity), so little is ever merged: each item goes through the
queue several times, and is indexed in full twice, a PDF's text included. Each
processing also joins a new hook to the transaction, and they all run at its
end, while the database is locked.

So a search doesn't process the queue while the importer runs, and each item's
UID, which is what the importer's searches look for, is indexed as soon as it's
made. The rest is indexed from the queue, merged, in the same transaction as
the content.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from plone import api
from plone.app.uuid.utils import uuidToPhysicalPath
from plone.exportimport.importers.content import ContentImporter
from Products.CMFCore.indexing import getQueue


@contextmanager
def deferred_indexing() -> Iterator[None]:
    """Searches in this thread leave the indexing queue as it is, so they don't
    find what's queued. processQueue() skips a queue whose length is 0, and the
    queue is a threading.local: `length` set on it is this thread's alone, so
    other requests of a running site still process theirs."""
    queue = getQueue()
    queue.length = lambda: 0
    try:
        yield
    finally:
        del queue.length


class DeferredContentImporter(ContentImporter):
    """plone.exportimport's content importer, its indexing deferred."""

    def construct(self, item: dict):
        obj = super().construct(item)
        if obj is not None:
            _index_uid(obj)
        return obj

    def _savepoint(self) -> None:
        # The queue holds every item in it: processed every `savepoint_after`
        # items, a large import's memory stays bounded.
        getQueue().process()
        super()._savepoint()

    def do_import(self) -> str:
        with deferred_indexing():
            return super().do_import()


def _index_uid(obj) -> None:
    """The item can be found by its UID, before the rest of it is indexed."""
    path = "/".join(obj.getPhysicalPath())
    if uuidToPhysicalPath(api.content.get_uuid(obj)) != path:
        api.portal.get_tool("portal_catalog").catalog_object(
            obj, path, idxs=["UID"], update_metadata=0
        )
