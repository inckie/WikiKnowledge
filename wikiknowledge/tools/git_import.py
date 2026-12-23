"""Git History Import

:wk-id: git-history-import
:wk-tags: python, git, sqlite, import, tools
:wk-categories: system-architecture

Packs the committed git history of a knowledge base into a [[src:wikiknowledge/sqlite-revision-store|SQLite revision store]], then checks the result against git:

```
python -m wikiknowledge.tools.git_import <kb repository> <new database file>
```

The repository is only read. Uncommitted changes are not imported, and neither are file modes.

## Mapping

- Each commit on the first-parent line of the branch becomes one changeset, with the commit hash as its external id. A merge becomes a single changeset, so versions that exist only inside the merged branch are left out and counted in the report
- A rename that git detects keeps the GUID. So does a markdown file that moves between `articles/` and `categories/` in one commit, even when its text changed too much for git to pair the two
- A file added at the path of a deleted one continues that node as a `restore`

## Verification

For every imported commit, the file list and every file are rebuilt from the database and compared with the git tree by git's own blob hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from wikiknowledge.storage.revision_store import RevisionStore

_LOG_FORMAT = "%H%x00%an%x00%cI%x00%B"


class GitRepo:
    """Read-only access to a git repository."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}

    def run(self, *args: str, stdin: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", self.path, *args],
            input=stdin, stdout=subprocess.PIPE, check=True, env=self._env,
        ).stdout

    def commits(self, ref: str) -> list[str]:
        return self.run("rev-list", "--first-parent", "--reverse", ref).decode().split()

    def commit_info(self, commit: str) -> tuple[str, str, str]:
        """Return author, committer date and message."""
        out = self.run("log", "-1", f"--format={_LOG_FORMAT}", commit).decode("utf-8", "replace")
        _, author, created, message = out.split("\0", 3)
        return author, created, message.strip()

    def tree(self, commit: str) -> dict[str, str]:
        """Map path to blob hash."""
        result = {}
        for entry in self.run("ls-tree", "-r", "-z", commit).split(b"\0"):
            if entry:
                info, path = entry.split(b"\t", 1)
                _, kind, sha = info.decode().split()
                if kind == "blob":
                    result[path.decode("utf-8")] = sha
        return result

    def renames(self, old: str, new: str) -> dict[str, str]:
        """Map new path to old path for the renames git detects."""
        fields = self.run(
            "diff-tree", "-r", "-z", "-M", "--diff-filter=R", "--name-status", old, new
        ).decode("utf-8").split("\0")
        return {fields[i + 2]: fields[i + 1] for i in range(0, len(fields) - 2, 3)}

    def blobs(self, shas: list[str]) -> dict[str, bytes]:
        if not shas:
            return {}
        out = self.run("cat-file", "--batch", stdin="\n".join(shas).encode() + b"\n")
        result, position = {}, 0
        for sha in shas:
            end = out.index(b"\n", position)
            size = int(out[position:end].split()[2])
            result[sha] = out[end + 1:end + 1 + size]
            position = end + 1 + size + 1
        return result


def _find_moves(old: dict[str, str], new: dict[str, str], renames: dict[str, str]) -> dict[str, str]:
    """Add moves between articles/ and categories/ to the renames git found."""
    moves = dict(renames)
    taken = set(moves.values())
    for path in new.keys() - old.keys() - moves.keys():
        folder, _, name = path.partition("/")
        other = {"articles": "categories", "categories": "articles"}.get(folder)
        source = f"{other}/{name}"
        if other and source in old and source not in new and source not in taken:
            moves[path] = source
    return moves


def import_history(repo: GitRepo, store: RevisionStore, ref: str = "HEAD") -> int:
    """Pack the first-parent history of ref. Returns the number of changesets."""
    previous: dict[str, str] = {}
    previous_commit = None
    guids: dict[str, str] = {}
    commits = repo.commits(ref)
    for commit in commits:
        tree = repo.tree(commit)
        renames = repo.renames(previous_commit, commit) if previous_commit else {}
        moves = _find_moves(previous, tree, renames)
        changed = [path for path, sha in tree.items() if previous.get(path) != sha]
        data = repo.blobs(sorted({tree[path] for path in changed}))

        author, created, message = repo.commit_info(commit)
        with store.changeset(author, message, created, commit) as cs:
            # Deletes come first because they free paths.
            for path in previous.keys() - tree.keys() - set(moves.values()):
                cs.delete(guids.pop(path))
            for path in sorted(changed, key=lambda p: (p not in moves, p)):
                content = data[tree[path]]
                if path in moves:
                    guids[path] = guids.pop(moves[path])
                    cs.write(guids[path], content, path=path)
                elif path in guids:
                    cs.write(guids[path], content)
                elif deleted := store.find_deleted(path):
                    guids[path] = deleted[0].guid
                    cs.restore(guids[path])
                    cs.write(guids[path], content)
                else:
                    guids[path] = cs.create(path, content)
        previous, previous_commit = tree, commit
    return len(commits)


def verify(repo: GitRepo, store: RevisionStore) -> tuple[int, int]:
    """Compare every changeset with git. Returns (files compared, differences)."""
    git_hashes: dict[tuple[str, int], str] = {}
    compared = differences = 0
    for changeset_id, commit in store.db.execute(
        "SELECT id, external_id FROM changeset ORDER BY id"
    ).fetchall():
        rebuilt = {}
        for path, key in store.tree(changeset_id).items():
            if key not in git_hashes:
                data = store.read(*key)
                git_hashes[key] = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            rebuilt[path] = git_hashes[key]
        expected = repo.tree(commit)
        compared += len(expected)
        differences += len(set(expected.items()) ^ set(rebuilt.items()))
    return compared, differences


def report(repo: GitRepo, store: RevisionStore, ref: str = "HEAD") -> dict:
    """Collect sizes and counts for comparing the database with git."""
    def one(sql: str):
        return store.db.execute(sql).fetchone()[0] or 0

    sizes = {}
    objects = repo.run("rev-list", "--objects", ref)
    shas = b"\n".join(line.split()[0] for line in objects.splitlines())
    for line in repo.run("cat-file", "--batch-check", stdin=shas + b"\n").decode().splitlines():
        sha, kind, size = line.split()
        if kind == "blob":
            sizes[sha] = int(size)
    imported = set()
    for commit in repo.commits(ref):
        imported.update(repo.tree(commit).values())

    return {
        "changesets": one("SELECT COUNT(*) FROM changeset"),
        "commits_in_git": int(repo.run("rev-list", "--count", ref)),
        "files_live": one("SELECT COUNT(*) FROM node WHERE deleted = 0"),
        "files_deleted": one("SELECT COUNT(*) FROM node WHERE deleted = 1"),
        "revisions": one("SELECT COUNT(*) FROM revision"),
        "operations": dict(store.db.execute("SELECT op, COUNT(*) FROM revision GROUP BY op")),
        "encodings": {
            encoding: {"count": count, "bytes": size or 0}
            for encoding, count, size in store.db.execute(
                "SELECT encoding, COUNT(*), SUM(LENGTH(data)) FROM revision GROUP BY encoding"
            )
        },
        "longest_history": one("SELECT MAX(head_rev) FROM node"),
        "versions_only_in_merged_branches": len(sizes.keys() - imported),
        "bytes_latest_text": one(
            "SELECT SUM(LENGTH(CAST(text AS BLOB))) FROM node WHERE deleted = 0"
        ),
        "bytes_all_versions_plain": sum(size for sha, size in sizes.items() if sha in imported),
        "bytes_database": one("PRAGMA page_count") * one("PRAGMA page_size"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack a git repository into a SQLite revision store")
    parser.add_argument("repository", type=Path)
    parser.add_argument("database", type=Path, help="file to create, must not exist")
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args(argv)
    if args.database.exists():
        parser.error(f"{args.database} already exists")

    repo = GitRepo(args.repository)
    store = RevisionStore(args.database)
    try:
        started = time.perf_counter()
        import_history(repo, store, args.ref)
        imported = time.perf_counter()
        compared, differences = verify(repo, store)
        verified = time.perf_counter()
        store.db.execute("VACUUM")
        result = report(repo, store, args.ref)
        result.update(
            import_seconds=round(imported - started, 2),
            verify_seconds=round(verified - imported, 2),
            files_compared=compared,
            differences=differences,
        )
    finally:
        store.close()
    print(json.dumps(result, indent=2))
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
