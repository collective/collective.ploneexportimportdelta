# collective.ploneexportimportdelta

Deploy a [plone.exportimport](https://github.com/plone/plone.exportimport) export to a running Plone site incrementally. Only what the export changed is applied, in one transaction, and an editor's change on the site is never overwritten without being asked.

A site whose content ships with its code is often deployed by deleting the site and importing the export again. While that import runs there is no site: every page is a 404 to visitors, on every machine that shares the database. This package applies only the difference, so visitors see the old content until the new content is complete.

It needs Plone 6.2 (plone.exportimport 2.0.1 or later). A deploy script calls it inside the Plone process, or over REST with `@import-delta`, which its ZCML registers beside plone.exportimport's `@import`. It has no profile: there is nothing to install.

## What a deploy does

- **Creates and updates** go through plone.exportimport's own importer, for just the changed items. Each is indexed once, with everything that was set on it, in the same transaction.
- **A change of review state alone** is a workflow transition. The item is not imported again, so its text, a PDF's included, is not indexed again.
- **Moves** keep the item's UID, history and place in its folder, and leave a redirect from the old path.
- **Deletes** remove the item, and its address answers 404. To send a deleted page's visitors somewhere else, add the redirect to `redirects.json`.
- **Ordering, default pages, relations, workflow states and redirects** from the export are applied too.

## Two exports and a record

A deploy compares two exports: the one the site was last deployed from, and the new one. The caller passes both. The site keeps only a record of which export it was last deployed from (an id the caller chooses: a git commit, a bucket object's name) and when, written in the same transaction as the content. So the record is always the export the site holds: a dry run, a failure or a refused deploy leaves both as they were.

Nothing on the site is serialized or compared with the export. What changed comes from the two exports; whether an editor changed something comes from the catalog.

## What changed, and what an editor changed

| The new export, against the previous one | Result |
|---|---|
| unchanged | nothing |
| changed | updated |
| only its review state changed | transitioned, not imported again |
| new | created |
| gone | deleted |
| same UID at a new path | moved, with a redirect from the old path |

Each item at a new path is moved, those under a moved folder too: an item whose id changes there is found by its UID. Items may swap paths; a move onto an item that stays is refused.

Fields that are not content (modification dates, versions, workflow history, what the importer itself stamps) are left out of the compare. So are values that only spell "unset" differently: `null`, `""`, `[]`.

Of the items a deploy writes, it refuses (lists under `conflicts`, writes nothing) any that an editor changed on the site since the last deploy:

- modified after the recorded time: the catalog's own modification date;
- in a review state neither export gave it (publishing or retracting does not move the modification date);
- gone from the site, when the deploy would update or move it;
- already on the site, when the deploy would create it.

An edit to an item the new export does not change is kept, and is no conflict. Changes that move neither date nor state, such as sharing, are not seen.

Before it commits, a deploy also checks the site's transaction log, and refuses if an editor saved anything after the plan was made.

## Over REST: `@import-delta`

For a site that rarely changes but for its deploys. It takes a partial export, the items that changed, and imports it with deletes and moves, in one transaction. A change since the caller's export refuses the whole deploy; the caller exports, merges in git, and tries again. The site keeps nothing of its own for it.

The check is Plone's catalog counter (`portal_catalog.getCounter()`, the number plone.app.caching puts in its ETags). Every catalog write adds one, so an edit, a new or deleted page, a move or a transition moves it; an image scale or a login does not.

```sh
# Which export does the site hold, and its counter? Read the counter before
# exporting: an edit during the export moves it.
curl -u admin -H 'Accept: application/json' https://site/@import-delta
# {"counter": 4120, "export": "a1b2c3", "at": "2026-12-01T07:09:43.120934+00:00",
#  "deployed_counter": 4120}

# Deploy what changed since that export, and record the new one.
curl -u admin -H 'Accept: application/json' https://site/@import-delta \
    -F file=@delta.zip -F counter=4120 -F 'deletes=["8c1f…"]' -F export=d4e5f6
```

- `file`: a zip of a plone.exportimport export holding only the items to create, update or move, as `@import` takes.
- `deletes`: a JSON list of the UIDs to delete. A partial export cannot say what is gone, so the caller lists it. A UID the site lacks fails the deploy.
- A `redirects.json` in the export, as plone.exportimport writes it (keys and values under the site's physical path), is added; a redirect the site already has is kept.
- `states`: a JSON list of the UIDs whose review state alone changed. Each is in the export, at the path the site has it, and is transitioned to its `data.json`'s `review_state` without being imported: an import reindexes the item's whole text, a file's included. A UID the site or the export lacks fails the deploy.
- `counter`: the counter read before the export. If the site's is another, the answer is `409` with the site's `counter`, and nothing is written.
- `force=true` instead of `counter`: apply whatever the site changed since, for a site that is only a copy of its export. One of `counter` and `force` is required.
- `export`: the id of the export being deployed (a git commit, a bucket object's name). The site records it as the export it holds, in the same transaction as the content, and GET answers it with when (`at`). So the caller asks the site which export to plan from (`export` is null until a deploy names one), and two deploys queued one behind the other cannot plan from a stale record of their own.
- `under`: a container's path in the site (e.g. `en`, a language folder) to apply the export inside, as if the container were the export's site. The export's `/about` is the container's `about`, its site root is the container itself (its fields and blocks; the container keeps its own id, UID and type). Its redirects are stored as they are: an export applied inside a container names its redirects where they belong. A delete, or a UID the site holds, outside the container fails the deploy, so nothing outside it is touched. The plan's paths are the site's (`en/about`).
- `dry_run=true`: run it all, answer the report, and write nothing.

`plone-delta-plan` writes the delta from two exports, the one the site was last deployed from and the new one. It needs no site:

```sh
plone-delta-plan export-a1b2c3/ export-d4e5f6/ delta/
cd delta && zip -r ../delta.zip content *.json -x deletes.json states.json
curl … -F file=@../delta.zip -F "deletes=$(cat deletes.json)" \
    -F "states=$(cat states.json)" -F counter=4120
```

Any difference in an item's `data.json` or its files sends the item, whole; `--ignore-field FIELD` leaves a field out of the compare. A moved item is sent at its new path, `deletes.json` lists the UIDs the new export no longer has, `states.json` the UIDs of the items whose review state is all that changed, and `redirects.json` the redirects the new export adds or points elsewhere.

Each item's action comes from the site, by UID: one it lacks is created, one at the same path is updated, one at another path is moved there (with a redirect from the old path) and updated. The answer is the report, with the `counter` to send next time. The site records that counter with the export (GET answers it as `deployed_counter`), so a caller can send it with the next deploy and be refused by any change made on the site since the last one, not only since it planned.

Intermediate commits are off, so a deploy is one transaction: what the dry run showed is what commits, or nothing does. It needs the permission `plone.exportimport.import`, as `@import` does.

## The export the site holds, from git

When the id a site records is a git commit, `plone-delta-export-at` gives the export as it was there, to plan the next deploy from. It needs only git, like `plone-delta-plan`.

```sh
# An export committed in the repository: git archive of its path.
plone-delta-export-at . a1b2c3 previous/ --path content
# An export the repository builds (from Markdown, say): built again by the
# sub-repository that builds it, as that commit pins it, with its own
# submodules, the command run there with the output folder appended.
plone-delta-export-at . a1b2c3 previous/ --checkout frontend -- pnpm export-content
```

A built export is built with that commit's own code, not today's: a rule the tool tightened since would otherwise refuse content the site was given. The checkouts are linked worktrees of the repositories already checked out, removed afterwards; a commit not fetched yet is fetched from `origin`. A failed command says what it printed.

## From the command line

In the style of plone.exportimport's `plone-importer`: a `zope.conf` and the site.

```sh
# Which export is the site on?
plone-importer-delta instance/etc/zope.conf Plone --show
# What would deploying the new one change?
plone-importer-delta instance/etc/zope.conf Plone --plan \
    --previous export-a1b2c3/ --previous-id a1b2c3 \
    --new export-d4e5f6/ --new-id d4e5f6
# Deploy it.
plone-importer-delta instance/etc/zope.conf Plone --commit \
    --previous export-a1b2c3/ --previous-id a1b2c3 \
    --new export-d4e5f6/ --new-id d4e5f6
```

- `--show` prints the export the site was last deployed from, when, the catalog counter that deploy left (`deployed_counter`) and the counter now, as JSON (what `GET @import-delta` answers). Fetch that export as `--previous`.
- `--plan` prints what a deploy would change, as JSON, and saves nothing.
- `--commit` deploys it, in one transaction, and records `--new-id`.
- `--record ID` records `ID` as the export the site holds, after a full import with `plone-importer`, with the counter the import left.
- `--record-counter` records the counter now as the one the last deploy left, keeping its export: the last step of a release that writes more (upgrade steps, reindexes) after its delta.
- `--import-delta DIR` applies a delta `plone-delta-plan` wrote, in one transaction: `POST @import-delta`'s twin, for a deploy that runs on the site's own machine (a release step) and so needs no credentials. It takes `--counter N` (the counter `--show` printed when the delta was planned) or `--force`, `--export-id ID` (recorded as the export the site holds, in the same transaction), `--under PATH` (as `under` above) and `--dry-run`. A counter the site has moved past is refused, exit status 1, and nothing is written.
- `--overwrite PATH` takes a page from the new export even over an editor's change. It can be given more than once.
- `--reset`: the new export wins everywhere (see below).
- `--ignore-field FIELD` leaves a field out of the compare. It can be given more than once.

The report is printed as JSON. The exit status is 1 when the deploy is refused or did not commit.

It runs wherever Zope can start with the site's `zope.conf`: over ssh, with `docker exec`, or in a one-off container. A site whose database only the running Zope can open (a FileStorage `Data.fs`) is deployed over REST instead.

## From Python

```python
from collective.ploneexportimportdelta.deploy import deploy
from collective.ploneexportimportdelta.deployed import deployed
from collective.ploneexportimportdelta.deployed import record

# First deploy: import the export in full, as you do now, then
record(site, "a1b2c3")
transaction.commit()

# Every deploy after: fetch the export deployed(site)["export"] names.
report = deploy(
    site, previous, new, previous_id="a1b2c3", new_id="d4e5f6", commit=True
)
```

An export is the folder that holds `content/`, and `redirects.json`, `relations.json`, `principals.json` or `site-settings.json` if it has them. `report["apply"]["committed"]` says whether anything landed. A deploy whose previous export is not the one the site records is refused.

A site that is only a copy of its export (one being tried out before it goes live, say) can have the export win everywhere: `deploy(..., reset=True)`. Pages made on the site are deleted, pages deleted on the site are made again, and every page changed on the site since the last deploy is taken back from the export. The report lists what a reset undid under `reset`, and a caller's `review_changeset` sees the deletions as `site_only`.

A site can hold its export inside one container rather than at its root, such as a multilingual site's language folder: `deploy(..., under="en")` applies both exports inside it, as `import_delta`'s `under` does. Nothing outside the container is looked at, not even by a reset. `keep=["en/assets"]` names paths a reset leaves alone, with everything they hold. `at_root=["templates"]` names the export's top-level paths that stay at the site root, applied, reset and checked there, such as a multilingual site's shared templates. `shared=["vi"]` names a path that holds both the export's items and the site's own, such as a language's folder holding the pages people translated (the export's) and the site's machine translations: a reset deletes nothing there that neither export has, and applies, makes again and takes back the export's items as anywhere else.

A deploy that would make an item whose UID the site already holds at another path is refused, with nothing written: made again, it would be a second object with that UID.

## Upstream

Most of this belongs in plone.exportimport: importing only some paths, deleting and moving items, and a plan of what an import would change. The intent is to offer those there in small pieces, and for this package to shrink to what is left.

## Development

```sh
uv venv
uv pip install -c https://dist.plone.org/release/6.2.3/constraints.txt -e '.[test]'
.venv/bin/pytest
```

Moved from [Inka](https://github.com/Inkaengine/inka) (`inkaengine.inka.content_deploy`), with its history.
