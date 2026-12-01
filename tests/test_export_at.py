"""The export a site was deployed from, as it was at a commit.

The site records the id of the export it holds (a git commit); the next deploy
plans from that export. A repository that commits its export gives it with
`git archive`. One that builds its export (from Markdown, say) builds it again
with that commit's own code: today's tool would judge the old content by
today's rules, and a rule tightened since would refuse what the site was given.
"""

from __future__ import annotations

from collective.ploneexportimportdelta.export_at import CommandFailed
from collective.ploneexportimportdelta.export_at import export_at
from collective.ploneexportimportdelta.export_at import main
from pathlib import Path

import pytest
import subprocess
import sys


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 -- the test's own git
        ["git", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def init(repo: Path) -> Path:
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "ci@example.com")
    git(repo, "config", "user.name", "CI")
    return repo


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def test_a_committed_export_is_taken_as_it_was(tmp_path):
    repo = init(tmp_path / "site")
    deployed = commit(repo, {"export/content/a/data.json": '{"title": "Then"}'}, "one")
    commit(repo, {"export/content/a/data.json": '{"title": "Now"}'}, "two")
    out = export_at(repo, deployed, tmp_path / "previous", path="export")
    assert (out / "content" / "a" / "data.json").read_text() == '{"title": "Then"}'


# A built export: the repository pins a sub-repository (its frontend, as a
# gitlink) whose own code builds the export, and which pins a library of its
# own. The commit's pins are checked out, each with the code it had then.


def builder(tmp_path: Path, version: str, library: str) -> Path:
    """A site repo pinning `frontend`, whose build writes its version and its
    library's into the export."""
    frontend = tmp_path / "site" / "frontend"
    lib = frontend / "lib"
    if not frontend.exists():
        init(tmp_path / "site")
        init(frontend)
        init(lib)
    commit(lib, {"version.txt": library}, f"library {library}")
    build = (
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "(out / 'content').mkdir(parents=True)\n"
        f"(out / 'content' / 'built.txt').write_text('{version} with ' + "
        "pathlib.Path('lib/version.txt').read_text())\n"
    )
    commit(frontend, {"build.py": build}, f"frontend {version}, pinning lib")
    site = tmp_path / "site"
    git(site, "add", "frontend")
    git(site, "commit", "-qm", f"pin frontend {version}")
    return site


def test_a_built_export_is_built_by_that_commit_s_own_code(tmp_path):
    site = builder(tmp_path, "v1", "lib1")
    deployed = git(site, "rev-parse", "HEAD")
    builder(tmp_path, "v2", "lib2")
    command = [sys.executable, "build.py"]
    out = export_at(
        site, deployed, tmp_path / "previous", checkout="frontend", command=command
    )
    assert (out / "content" / "built.txt").read_text() == "v1 with lib1"


def test_the_checkouts_are_removed_afterwards(tmp_path):
    site = builder(tmp_path, "v1", "lib1")
    deployed = git(site, "rev-parse", "HEAD")
    builder(tmp_path, "v2", "lib2")
    export_at(
        site,
        deployed,
        tmp_path / "previous",
        checkout="frontend",
        command=[sys.executable, "build.py"],
    )
    assert len(git(site / "frontend", "worktree", "list").splitlines()) == 1
    assert len(git(site / "frontend" / "lib", "worktree", "list").splitlines()) == 1


def test_a_failed_build_says_why(tmp_path):
    site = builder(tmp_path, "v1", "lib1")
    deployed = git(site, "rev-parse", "HEAD")
    fails = [sys.executable, "-c", "import sys; sys.exit('the build refused it')"]
    with pytest.raises(CommandFailed, match="the build refused it"):
        export_at(
            site, deployed, tmp_path / "previous", checkout="frontend", command=fails
        )
    assert len(git(site / "frontend", "worktree", "list").splitlines()) == 1


def test_it_needs_a_path_or_a_command(tmp_path):
    repo = init(tmp_path / "site")
    deployed = commit(repo, {"x": "y"}, "one")
    with pytest.raises(ValueError, match="path"):
        export_at(repo, deployed, tmp_path / "previous")


# The command line, as its usage says: options after the positionals, and the
# build command after `--`.


def test_the_command_line_takes_a_path_after_its_arguments(tmp_path, capsys):
    repo = init(tmp_path / "site")
    deployed = commit(repo, {"export/content/a/data.json": '{"title": "Then"}'}, "one")
    out = tmp_path / "previous"
    main([str(repo), deployed, str(out), "--path", "export"])
    printed = Path(capsys.readouterr().out.strip())
    assert (printed / "content" / "a" / "data.json").read_text() == '{"title": "Then"}'


def test_the_command_line_takes_a_checkout_and_a_command(tmp_path, capsys):
    site = builder(tmp_path, "v1", "lib1")
    deployed = git(site, "rev-parse", "HEAD")
    out = tmp_path / "previous"
    main([
        str(site),
        deployed,
        str(out),
        "--checkout",
        "frontend",
        "--",
        sys.executable,
        "build.py",
    ])
    assert (out / "content" / "built.txt").read_text() == "v1 with lib1"
