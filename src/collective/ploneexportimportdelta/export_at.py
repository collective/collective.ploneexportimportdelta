"""The export a site was deployed from, as it was at a commit.

A site records the id of the export it holds (`deployed`, GET `@import-delta`);
when that id is a git commit, the next deploy plans from the export as it was
there. Two kinds of repository:

- one that commits its export: `git archive` of its path at the commit;
- one that builds its export (from Markdown, say): built again with that
  commit's own code. The sub-repository that builds it (a gitlink in the
  commit) is checked out at the commit it pins, each of its own submodules at
  the commit it pins, as linked worktrees of the repositories already checked
  out (removed afterwards), and the command run there. Today's tool would judge
  the old content by today's rules, and a rule tightened since would refuse
  what the site was given.

Needs only git: it runs where the export is planned, without Plone.

    plone-delta-export-at REPO COMMIT OUT --path PATH
    plone-delta-export-at REPO COMMIT OUT --checkout SUBDIR -- CMD [ARG...]

CMD runs in the checkout, with OUT appended as its last argument.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Sequence
from pathlib import Path

import argparse
import contextlib
import io
import shutil
import subprocess
import sys
import tarfile


class CommandFailed(RuntimeError):
    """A command failed; the message carries what it printed."""


def run(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess:
    """`args`, its program found on PATH. A failure says what it printed."""
    executable = shutil.which(args[0])
    if executable is None:
        raise FileNotFoundError(f"{args[0]} is not on PATH")
    try:
        return subprocess.run(  # noqa: S603 -- arguments built here or by the caller
            [executable, *args[1:]], cwd=cwd, check=True, capture_output=True
        )
    except subprocess.CalledProcessError as failed:
        printed = "\n".join(
            out.decode(errors="replace")
            for out in (failed.stdout, failed.stderr)
            if out
        )
        raise CommandFailed(
            f"{' '.join(args)} exited {failed.returncode}:\n{printed}"
        ) from failed


def git(repo: Path, *args: str) -> str:
    return run(["git", *args], repo).stdout.decode().strip()


def has_commit(repo: Path, sha: str) -> bool:
    try:
        git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    except CommandFailed:
        return False
    return True


def submodules(repo: Path, sha: str, into: Path) -> list[tuple[Path, Path, str]]:
    """Each submodule `sha` pins that `repo` has checked out: its repository
    here, where it goes in `into`, and its commit."""
    found = []
    for line in git(repo, "ls-tree", "-r", sha).splitlines():
        _mode, kind, commit, path = line.split(maxsplit=3)
        if kind == "commit" and (repo / path / ".git").exists():
            found.append((repo / path, into / path, commit))
    return found


@contextlib.contextmanager
def worktrees_at(repo: Path, sha: str, into: Path) -> Iterator[Path]:
    """`repo` at `sha` in `into`, with each submodule at the commit `sha` pins
    (recursively), as linked worktrees of the repositories checked out here;
    removed afterwards. A commit not fetched yet is fetched from origin."""
    added: list[tuple[Path, Path]] = []
    pending = [(repo, into, sha)]
    try:
        while pending:
            source, path, commit = pending.pop(0)
            if not has_commit(source, commit):
                git(source, "fetch", "--quiet", "origin", commit)
            if path.is_dir():
                path.rmdir()  # the empty directory a gitlink checks out as
            git(source, "worktree", "add", "--quiet", "--detach", str(path), commit)
            added.append((source, path))
            pending.extend(submodules(source, commit, path))
        yield into
    finally:
        for source, path in reversed(added):
            git(source, "worktree", "remove", "--force", str(path))


def export_at(
    repo: Path,
    commit: str,
    into: Path,
    *,
    path: str | None = None,
    checkout: str | None = None,
    command: Sequence[str] | None = None,
) -> Path:
    """The export as it was at `commit` of `repo`, in `into` (returned).

    path: the export committed at this path: `git archive` of it.
    checkout, command: the export built by the sub-repository at `checkout`
    (as `commit` pins it, with its own submodules), running `command` there
    with `into` as its last argument.
    """
    if path is not None:
        archive = run(["git", "archive", commit, path], repo).stdout
        into.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(into, filter="data")
        return into / path
    if checkout is None or command is None:
        raise ValueError(
            "export_at needs the path the export is committed at, or the "
            "checkout that builds it and the command"
        )
    repo = repo.resolve()
    into = into.resolve()
    pin = git(repo, "rev-parse", f"{commit}:{checkout}")
    work = into.parent / f".{into.name}-checkout"
    with worktrees_at(repo / checkout, pin, work) as built_by:
        run([*command, str(into)], built_by)
    return into


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="plone-delta-export-at",
        description="The export a site was deployed from, as it was at a commit",
    )
    parser.add_argument("repo", help="The repository")
    parser.add_argument("commit", help="The commit the site holds")
    parser.add_argument("out", help="Where to write the export")
    parser.add_argument("--path", help="The export, committed at this path")
    parser.add_argument(
        "--checkout", help="The sub-repository (a gitlink) that builds the export"
    )
    argv = sys.argv[1:] if argv is None else argv
    # The build command goes after `--`, split off here: a trailing positional
    # (nargs=REMAINDER) took the options after the positionals for the command.
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    command = argv[split + 1 :]
    out = export_at(
        Path(args.repo),
        args.commit,
        Path(args.out),
        path=args.path,
        checkout=args.checkout,
        command=command or None,
    )
    print(out)
