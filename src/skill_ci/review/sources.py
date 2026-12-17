"""Read immutable Git trees and local working files without switching branches."""
from __future__ import annotations

import io
import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from skill_ci import children, config, files

LIMIT = 2 * 1024 * 1024


@dataclass(frozen=True)
class Source:
    name: str
    repo: str
    ref: str
    path: str
    agents: str | None
    base: bool
    target: bool

    def local_repo(self) -> Path | None:
        if not self.repo.startswith("file:"):
            return None
        return Path(unquote(urlsplit(self.repo).path)).resolve()

    def roots(self) -> dict[str, str]:
        roots = {str(PurePosixPath(self.path)): ""}
        if self.agents:
            roots[str(PurePosixPath(self.agents))] = "agents/"
        return roots


def profiles(path: Path, overrides: list[str], skills_dir: str = "skills", *, required=False,
             root: Path | None = None, mirrors: dict[str, str] | None = None):
    root = root or path.parent
    if required or path.exists():
        data = tomllib.loads(files.read_regular_text(path))
        if set(data) != {"review"} or not isinstance(data["review"], dict):
            raise ValueError("expected a [review] table in the review config")
        table = data["review"]
    else:
        table = {"sources": {"local": {"path": skills_dir}}, "browse": {"sources": ["local"]}}
        if (root / ".git").exists():
            try:
                git(root, "rev-parse", "--verify", "HEAD^{commit}")
            except ValueError:
                pass  # A new repository has no commit to compare yet.
            else:
                table["sources"]["head"] = {"path": skills_dir, "ref": "HEAD"}
                table["changes"] = {"sources": ["head", "local"]}
                table["default"] = "changes"
    definitions = table.pop("sources", None)
    default = table.pop("default", next(iter(table), None))
    if not isinstance(definitions, dict) or not isinstance(default, str) or default not in table:
        raise ValueError("define review.sources and a valid default profile")
    local_repos = {}
    for arg in overrides:
        key, _, local = arg.partition("=")
        if key not in definitions or not local or key in local_repos:
            raise ValueError("expected --repo SOURCE=PATH for a configured source, once per source")
        local_repos[key] = str(Path(local).expanduser().resolve())
    local_repos = (mirrors or {}) | local_repos
    result = {}
    for name, profile in table.items():
        if not isinstance(profile, dict) or set(profile) != {"sources"}:
            raise ValueError(f"{name}: expected a sources list")
        keys = profile["sources"]
        if (not isinstance(keys, list) or not 1 <= len(keys) <= 3 or
                not all(isinstance(k, str) and k in definitions for k in keys) or len(set(keys)) != len(keys)):
            raise ValueError(f"{name}: choose one to three distinct configured sources")
        sources = []
        explicit = any(isinstance(definitions[k], dict) and definitions[k].get("target") for k in keys)
        for key in keys:
            definition = definitions[key]
            if not isinstance(definition, dict) or set(definition) - {"repo", "ref", "path", "agents", "base", "target"}:
                raise ValueError(f"{key}: invalid review source options")
            if any(type(definition.get(k, False)) is not bool for k in ("base", "target")):
                raise ValueError(f"{key}: base and target must be booleans")
            repo = config.parse_source(local_repos.get(key, definition.get("repo", ".")), root)
            ref = definition.get("ref", "WORKTREE")
            if not isinstance(ref, str) or not re.fullmatch(r"[\w][\w./+-]*", ref) or ".." in ref:
                raise ValueError(f"{key}: use WORKTREE, HEAD, a branch, a tag or a commit")
            if ref == "WORKTREE" and not repo.startswith("file:"):
                raise ValueError(f"{key}: remote repositories require a Git ref")
            folder_path, agents = definition.get("path", "skills"), definition.get("agents")
            for folder in [folder_path] if agents is None else [folder_path, agents]:
                if (not isinstance(folder, str) or not folder or folder.startswith(("/", "-"))
                        or "\\" in folder or any(p in ("..", ".git") for p in PurePosixPath(folder).parts)):
                    raise ValueError(f"{key}: use repository-relative paths")
            target = definition.get("target", False) if explicit else key == keys[-1]
            sources.append(Source(key, repo, ref, folder_path, agents, definition.get("base", False), target))
        if sum(s.base for s in sources) > 1 or sum(s.target for s in sources) != 1 or any(s.target and s.base for s in sources):
            raise ValueError(f"{name}: choose one target and at most one distinct base")
        if len(sources) == 3 and sources[1].target and not any(s.base for s in sources):
            raise ValueError(f"{name}: set base = true on another source when the middle column is the target")
        result[name] = sources
    return default, result


def git(directory: Path, *args: str, stdin=None, local_check=False) -> bytes:
    env = {k: v for k, v in os.environ.items()
           if k not in {"GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_PREFIX"}}
    if local_check:
        env["GIT_NO_LAZY_FETCH"] = "1"
        if "GIT_INDEX_FILE" in os.environ:
            env["GIT_INDEX_FILE"] = os.environ["GIT_INDEX_FILE"]
    try:
        proc = children.run(["git", "--no-optional-locks", "--literal-pathspecs", *args],
                            cwd=directory, stdin=stdin, capture=True, timeout=90,
                            env={**env, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:ssh:file"})
    except subprocess.TimeoutExpired:
        raise ValueError(f"Git {args[0]} timed out") from None
    if proc.returncode:
        # Remote diagnostics may expose credential-bearing URL rewrites.
        raise ValueError(f"Git {args[0]} failed. Check the repository, revision and access.")
    return proc.stdout


def read_tree(repo: Path, revision: str, roots: dict[str, str]):
    listing = git(repo, "ls-tree", "-rlz", revision, "--", *roots)
    wanted = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        mode, _, oid, size = meta.split()
        name = raw.decode()
        if not mode.startswith(b"100") or not name.endswith(".md") or "node_modules" in Path(name).parts:
            continue
        if int(size) > LIMIT:
            raise ValueError(f"{name} exceeds the 2 MiB review limit")
        wanted[name] = oid
    with tempfile.TemporaryFile() as batch:
        batch.writelines(x + b"\n" for x in wanted.values())
        batch.seek(0)
        stream = io.BytesIO(git(repo, "cat-file", "--batch", stdin=batch.fileno()))
    for name in wanted:
        length = int(stream.readline().split()[2])
        yield name, stream.read(length).decode().replace("\r\n", "\n").replace("\r", "\n")
        stream.read(1)


def read_worktree(repo: Path, roots: dict[str, str]):
    if (repo / ".git").exists():
        names = git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *roots)
        paths = (repo / name for name in names.decode().split("\0") if name.endswith(".md"))
    else:
        paths = (p for root in roots for p in (repo / root).rglob("*.md"))
    for path in paths:
        name = path.relative_to(repo)
        if {"node_modules", ".git"} & set(name.parts) or path.resolve() != path or not path.is_file():
            continue
        if path.stat().st_size > LIMIT:
            raise ValueError(f"{name} exceeds the 2 MiB review limit")
        yield name.as_posix(), files.read_regular_text(path)


def load(source: Source, cache: Path, *, allow_empty=False, previous=None):
    repo = source.local_repo()
    local = repo is not None
    if local:
        if not repo.is_dir():
            raise ValueError(f"{source.name}: no such repository directory")
        ref = source.ref
    else:
        repo = Path(tempfile.mkdtemp(dir=cache))
        git(repo, "init", "--bare", "--quiet")
        git(repo, "fetch", "--quiet", "--depth=1", "--no-tags", "--", source.repo, source.ref)
        ref = "FETCH_HEAD"
    roots = source.roots()
    revision = None
    if ref != "WORKTREE" or (repo / ".git").exists():
        try:
            revision = git(repo, "rev-parse", "--verify", "--end-of-options",
                           ("HEAD" if ref == "WORKTREE" else ref) + "^{commit}").decode().strip()
        except ValueError:
            if ref != "WORKTREE":
                raise ValueError(f"{source.name}: cannot resolve {ref}") from None
    if local and ref != "WORKTREE" and previous and previous[0] == revision:
        return repo, revision, previous[1]
    pairs = read_worktree(repo, roots) if ref == "WORKTREE" else read_tree(repo, revision, roots)
    docs = {}
    for name, text in pairs:
        root = next(r for r in roots if PurePosixPath(name).is_relative_to(r))
        path = roots[root] + str(PurePosixPath(name).relative_to(root))
        if path in docs:
            raise ValueError(f"{source.name}: duplicate review path {path}")
        docs[path] = text
    if not docs and not allow_empty:
        raise ValueError(f"{source.name}: no Markdown files found under {source.path} at {source.ref}")
    return repo, revision, docs
