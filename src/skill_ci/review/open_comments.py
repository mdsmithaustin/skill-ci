"""Read local discussion counts without loading a viewer or fetching its sources."""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

from skill_ci import config, files
from .session import read_discussions
from .settings import resolve
from .sources import Source, git


def event_base(root: Path) -> str:
    payload = os.environ.get("GITHUB_EVENT_PATH")
    if not payload:
        return "HEAD"
    try:
        event = json.loads(files.read_regular_text(Path(payload)))
        pr = event.get("pull_request")
        sha = pr["base"]["sha"] if pr else event.get("before")
        if isinstance(sha, str) and re.fullmatch("[0-9a-fA-F]{40}", sha):
            if pr:
                return git(root, "merge-base", sha, "HEAD", local_check=True).decode().strip()
            return git(root, "rev-parse", "--verify", sha + "^{commit}", local_check=True).decode().strip()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return "HEAD"


def changed_files(root: Path, target: Source, fast: bool):
    roots = target.roots()
    diff = ("diff", "--no-renames", "--relative", "--name-only", "-z")
    if fast:
        names = git(root, *diff, "--cached", "--", *roots, local_check=True)
    else:
        try:
            names = git(root, *diff, event_base(root), "--", *roots, local_check=True)
        except ValueError:
            names = git(root, *diff, "--cached", "--", *roots, local_check=True)
        names += git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *roots, local_check=True)
    for name in sorted(set(os.fsdecode(names).split("\0"))):
        if not name.endswith(".md"):
            continue
        path = PurePosixPath(name)
        for folder, prefix in roots.items():
            if path.is_relative_to(folder):
                yield name, prefix + str(path.relative_to(folder))
                break


def warn(loaded: config.Config | None, skills_dir: Path | None, fast: bool) -> None:
    try:
        settings = resolve(loaded, skills_dir)
        target = next(s for s in settings.profiles[settings.initial] if s.target)
        if target.repo != settings.root.as_uri():
            return
        counts = Counter(row["path"] for row in read_discussions(settings.comments)
                         if row.get("status", "open") == "open" and row["body"].strip())
        if not counts:
            return
        for path, key in changed_files(settings.root, target, fast):
            if n := counts[key]:
                shown = path if path.isprintable() else repr(path)
                print(f"skill-ci: warning: {shown}: {n} open review comment{'s' if n != 1 else ''}", file=sys.stderr)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
        return
