"""Resolve local review storage separately from the repository's shared comparison data."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from skill_ci import files
from .comparison import digest
from .sources import git, profiles


def remote_key(url: str) -> str | None:
    """Match SSH, scp and HTTPS origins without keeping credentials or query strings."""
    if "://" not in url:
        match = re.fullmatch(r"(?:[^/@:]+@)?([^/:]+):(.+)", url)
        if not match:
            return None
        url = f"ssh://{match[1]}/{match[2]}"
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https", "ssh", "git"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if parsed.port and parsed.port != {"http": 80, "https": 443, "ssh": 22, "git": 9418}[parsed.scheme]:
        host += f":{parsed.port}"
    path = parsed.path.strip("/").removesuffix(".git")
    if not path:
        return None
    return host + "/" + (path.lower() if host == "github.com" else path)


def repository_key(root: Path) -> str:
    if not (root / ".git").exists():
        return str(root)
    try:
        key = remote_key(git(root, "remote", "get-url", "origin").decode().strip())
    except ValueError:
        key = None
    if key:
        return key
    common = git(root, "rev-parse", "--git-common-dir").decode().strip()
    return str((root / common).resolve())


def private_settings(key: str):
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "skill-ci/review.toml"
    if not path.exists():
        return {}
    data = tomllib.loads(files.read_regular_text(path))
    if set(data) - {"repositories"} or not isinstance(data.get("repositories", {}), dict):
        raise ValueError(f"{path}: expected [repositories] tables")
    settings = data.get("repositories", {}).get(key, {})
    if not isinstance(settings, dict) or set(settings) - {"default", "fallback", "comments", "advisories", "mirrors"}:
        raise ValueError(f"{path}: invalid review settings for {key}")
    if not isinstance(settings.get("mirrors", {}), dict):
        raise ValueError(f"{path}: expected a mirrors table")
    if "default" in settings and not isinstance(settings["default"], str):
        raise ValueError(f"{path}: expected a default profile name")

    def local(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{path}: expected a local path")
        return (path.parent / Path(value).expanduser()).resolve()

    for name in ("fallback", "comments", "advisories"):
        if name in settings:
            settings[name] = local(settings[name])
    settings["mirrors"] = {k: str(local(v)) for k, v in settings.get("mirrors", {}).items()}
    return settings


@dataclass
class Settings:
    root: Path
    initial: str
    profiles: dict
    state: Path
    comments: Path
    advisories: Path | None


def resolve(loaded, skills_dir=None, *, config=None, profile=None, repo=(), state_dir=None,
            comments=None, advisories=None) -> Settings:
    cwd = Path.cwd()
    if config:
        root = config.resolve().parent
    elif loaded:
        root = loaded.path.parent.resolve()
    else:
        root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()
                     or (p / ".skill-review.toml").is_file()), cwd)
    key = repository_key(root)
    local = private_settings(key)
    shared = root / ".skill-review.toml"
    fallback = local.get("fallback") if not shared.exists() else None
    path = config or fallback or shared
    folder = Path("skills")
    if not path.exists() and skills_dir is not None:
        folder = (cwd / skills_dir).resolve().relative_to(root)
    if (not loaded and not (root / ".git").exists() and not (root / folder).exists()
            and ((root / "SKILL.md").is_file() or any(root.glob("*/SKILL.md")))):
        folder = Path(".")
    default, choices = profiles(path, repo, str(folder), root=root, mirrors=local.get("mirrors"),
                                required=bool(config or fallback))
    initial = profile or (None if config else local.get("default")) or default
    if initial not in choices:
        raise ValueError("Choose a profile from " + ", ".join(choices))
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    state = state_dir or state_home / "skill-ci/reviews" / digest(key)[:20]
    if not comments and not state_dir:
        comments = local.get("comments")
        if comments and not comments.is_file():
            raise ValueError(f"Configured review history is missing: {comments}")
    return Settings(root, initial, choices, state, comments or state / "comments.json",
                    advisories or local.get("advisories"))
