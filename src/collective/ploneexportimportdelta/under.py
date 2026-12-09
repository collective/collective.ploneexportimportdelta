"""An export read as the content of one container of a site, not of the site.

`export_under` writes a copy of the export whose paths are inside the
container: an item's `@id` `/about` becomes `/<under>/about`, and the
export's site root becomes the container itself. The site root keeps its
fields and blocks but takes the container's id, UID and type, and every
reference to the export's site UID (a parent, a link, a metadata entry)
names the container instead. Its redirects move under the container too.

`outside` lists what a change-set would do outside the container, which
import_delta refuses.
"""

from __future__ import annotations

from .changeset import item_data_files
from .classify import SITE_ROOT
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from typing import NamedTuple

import json
import shutil


class Container(NamedTuple):
    rel: str  # its path relative to the site, e.g. "en"
    uid: str
    id: str
    portal_type: str


def _under(container: Container, path: str) -> str:
    """An export's site-relative path ('/about', or '/' for the root) inside
    the container."""
    return f"/{container.rel}" + ("" if path in ("", "/") else path)


def _top(path: str) -> str:
    """An export path's first segment ('/templates/footer' -> 'templates')."""
    return path.strip("/").split("/", 1)[0]


def _kept_at_root(content: Path, at_root: frozenset[str]) -> set[Path]:
    """The data.json files of the items that stay at the site root."""
    kept = set()
    for data_file in item_data_files(content):
        if _top(json.loads(data_file.read_text()).get("@id", "")) in at_root:
            kept.add(data_file)
    return kept


def _root_to_container(out: Path, container: Container, kept: set[Path]) -> None:
    """The export's site root becomes the container: its directory, its
    metadata entries and every reference to its UID, but in the items that
    stay at the site root, whose parent is still the site."""
    content = out / "content"
    root_dir = content / SITE_ROOT
    site_uid = json.loads((root_dir / "data.json").read_text())["UID"]
    for json_file in out.rglob("*.json"):
        if json_file in kept:
            continue
        text = json_file.read_text()
        if site_uid in text:
            json_file.write_text(text.replace(site_uid, container.uid))
    root_dir.rename(content / container.uid)
    metadata_file = content / "__metadata__.json"
    metadata = json.loads(metadata_file.read_text())
    for key in ("_data_files_", "_blob_files_"):
        metadata[key] = [
            f"{container.uid}/{name[len(SITE_ROOT) + 1 :]}"
            if name.startswith(f"{SITE_ROOT}/")
            else name
            for name in metadata.get(key, [])
        ]
    metadata_file.write_text(json.dumps(metadata))
    root_file = content / container.uid / "data.json"
    root = json.loads(root_file.read_text())
    root.update({
        "@id": f"/{container.rel}",
        "@type": container.portal_type,
        "id": container.id,
    })
    root_file.write_text(json.dumps(root))


def _items_under(
    content: Path, container: Container, skip: str | None, kept: set[Path]
) -> None:
    """Every item's path (and its parent's) inside the container, but those
    that stay at the site root."""
    for data_file in item_data_files(content):
        if data_file.parent.name == skip or data_file in kept:
            continue
        data = json.loads(data_file.read_text())
        data["@id"] = _under(container, data["@id"])
        if isinstance(data.get("parent"), dict) and "@id" in data["parent"]:
            data["parent"]["@id"] = _under(container, data["parent"]["@id"])
        data_file.write_text(json.dumps(data))


def _redirects_under(
    redirects_file: Path,
    container: Container,
    site_path: str,
    at_root: frozenset[str],
) -> None:
    def inside(path: str) -> str:
        if path.startswith(site_path + "/") and _top(path[len(site_path) :]) in at_root:
            return path
        if path == site_path:
            return f"{site_path}/{container.rel}"
        if path.startswith(site_path + "/"):
            return f"{site_path}/{container.rel}{path[len(site_path) :]}"
        raise ValueError(f"redirect outside the site {site_path}: {path}")

    redirects = json.loads(redirects_file.read_text())
    redirects_file.write_text(
        json.dumps({inside(old): inside(new) for old, new in redirects.items()})
    )


def export_under(
    export: Path,
    out: Path,
    container: Container,
    site_path: str,
    at_root: Iterable[str] = (),
) -> Path:
    """Copy `export` to `out`, rewritten to apply inside `container`; returns
    `out`. The export itself is left as it is.

    at_root: top-level paths of the export (e.g. "templates") whose items stay
    at the site root, as they are: what the site keeps there for every
    container (a multilingual site's shared folders)."""
    at_root = frozenset(path.strip("/") for path in at_root)
    shutil.copytree(export, out)
    kept = _kept_at_root(out / "content", at_root)
    has_root = (out / "content" / SITE_ROOT).exists()
    if has_root:
        _root_to_container(out, container, kept)
    # The site root, already the container, keeps its path.
    _items_under(out / "content", container, container.uid if has_root else None, kept)
    if (out / "redirects.json").exists():
        _redirects_under(out / "redirects.json", container, site_path, at_root)
    return out


def outside(changeset: dict[str, Any], under: str) -> list[str]:
    """What `changeset` deletes or moves from outside the container `under`,
    as `delete <path>` and `move <src> -> <dst>`."""

    def inside(rel: str) -> bool:
        return rel == under or rel.startswith(under + "/")

    found = [f"delete {rel}" for rel in changeset["deletes"] if not inside(rel)]
    found += [
        f"move {m['src']} -> {m['dst']}"
        for m in changeset["moves"]
        if not inside(m["src"])
    ]
    return found
