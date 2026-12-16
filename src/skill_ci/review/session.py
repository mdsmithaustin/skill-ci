from __future__ import annotations

import fcntl
import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from skill_ci import files
from . import sources
from .comparison import anchor, compare, digest, preview, references


def read(path, fallback):
    return json.loads(files.read_regular_text(path)) if path.exists() else fallback


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    files.atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode())


class Session:
    def __init__(self, name, selected, directory, cache, comments=None, advisories=None):
        self.name = name
        self.target = next(i for i, s in enumerate(selected) if s.target)
        self.base = next((i for i, s in enumerate(selected) if s.base),
                         1 if len(selected) == 3 else 1 - self.target if len(selected) == 2 else 0)
        self.comment_file = comments or directory / "comments.json"
        history = self.comment_file.is_file()
        trees = [sources.load(s, cache, allow_empty=history or len(selected) > 1) for s in selected]
        if not history and not any(docs for _, _, docs in trees):
            raise ValueError("The comparison contains no Markdown files.")
        self.sources = [dict(name=s.name, ref=s.ref, revision=revision, path=s.path, base=s.base,
                             target=s.target) for s, (_, revision, _) in zip(selected, trees)]
        self.repo, self.head, self.docs = trees[self.target]
        self.documents = [t[2] for t in trees]
        self.files = compare(self.documents, self.target, self.base)
        self.refs = references(self.docs)
        self.legacy = comments.parent if comments and (comments.parent / "raw/rows").is_dir() else None
        self.review_file = directory / "reviewed.json"
        if advisories is not None and not advisories.exists():
            raise ValueError("advisory snapshot not found")
        report = read(advisories, {}) if advisories else {}
        self.findings = report.get("findings", [])
        self.rules = report.get("rules", {})
        self.scan_head = report.get("head")
        self.version = digest(repr(self.sources) + repr([f["fingerprint"] for f in self.files.values()]))
        self.recent = {}
        if self.head:
            log = sources.git(self.repo, "log", "-100", "--format=%H %s", self.head)
            self.recent = dict(line.partition(" ")[::2] for line in log.decode(errors="replace").splitlines())

    def discussions(self):
        data = read(self.comment_file, [])
        if not isinstance(data, list) or not all(isinstance(c, dict) and {"id", "path", "body"} <= c.keys() for c in data):
            raise ValueError("expected an array of viewer comments")
        return data

    def state(self):
        marked = self.marks()
        comments = []
        for item in self.discussions():
            path = item["path"]
            lines = self.docs.get(path, "").splitlines()
            line, stale = anchor(item, lines)
            comments.append({**item, "line": line, "stale": stale, "etag": digest(repr(item))})
        return dict(comments=comments, reviewed=[p for p, f in self.files.items() if marked.get(p) == f["fingerprint"]])

    def marks(self):
        if self.review_file.exists() or not self.legacy:
            return read(self.review_file, {})
        marks = {}
        for path in read(self.legacy / "reviewed.json", []):
            if path not in self.docs:
                continue
            old = self.legacy / "raw/s" / path
            if old.is_file() and files.read_regular_text(old) == self.docs[path]:
                marks[path] = self.files[path]["fingerprint"]
        return marks

    def snapshot(self):
        return dict(name=self.name, sources=self.sources, target=self.target, base=self.base, version=self.version,
                    files=self.files, refs=self.refs, findings=self.findings, rules=self.rules, scanHead=self.scan_head,
                    recent=self.recent, **self.state())

    def commit(self, value, linked=()):
        if not self.head or not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{7,40}", value):
            raise ValueError("Enter at least seven characters of a target commit hash.")
        try:
            full = sources.git(self.repo, "rev-parse", "--verify", value + "^{commit}").decode().strip()
            if full not in linked:
                sources.git(self.repo, "merge-base", "--is-ancestor", full, self.head)
        except ValueError:
            raise ValueError("Commit missing or outside the target history. Refresh after committing.") from None
        return full

    def change(self, data):
        if data.get("version") != self.version:
            raise ValueError("Snapshot changed. Reload before saving.")
        # Atomic writes replace the file inode. Lock its parent across the read and update.
        parent = (self.review_file if data.get("action") == "review" else self.comment_file).parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return self._change(data)
        finally:
            os.close(fd)

    def _change(self, data):
        path = data.get("path")
        if data.get("action") == "review":
            if path not in self.files:
                raise ValueError("Unknown file")
            marks = self.marks()
            if data.get("checked"):
                marks[path] = self.files[path]["fingerprint"]
            else:
                marks.pop(path, None)
            write(self.review_file, marks)
            return self.state()
        entries = self.discussions()
        ident = data.get("id")
        existing = next((c for c in entries if c["id"] == ident), None)
        finding = next((f for f in self.findings if f["id"] == ident), None)
        if (existing and data.get("etag") != digest(repr(existing))) or (not existing and data.get("etag")):
            raise ValueError("Another reviewer changed this thread. Copy your draft and reload.")
        now = datetime.now(UTC).isoformat()
        if existing:
            item = existing
        elif finding:
            item = {k: finding[k] for k in ("id", "path", "rule_id", "row", "sr7_line", "sr7_text",
                                            "open_pstack_text", "cursor_text") if k in finding}
        elif not ident and path in self.files:
            line = data.get("line")
            f = self.files[path]
            if line is not None and (type(line) is not int or not 1 <= line <= len(f["columns"][self.target] or [])):
                raise ValueError("Unknown target line")
            row = next((i for i, r in enumerate(f["rows"]) if line and r[self.target] == line), -1)
            text = f["columns"][self.target][line - 1] if line else None
            # The existing three-way viewer can still be showing an older snapshot.
            if self.legacy:
                if path.startswith("/") or ".." in Path(path).parts:
                    raise ValueError("Invalid path")
                old_rows = read(self.legacy / "raw/rows" / (path + ".json"), [])
                matches = [i for i, r in enumerate(old_rows) if text is not None and r[2] == text]
                row = matches[0] if len(matches) == 1 else -1
            item = dict(id=uuid.uuid4().hex, path=path, row=row, sr7_line=line, sr7_text=text,
                        open_pstack_text=None, cursor_text=None)
        else:
            raise ValueError("Unknown discussion")
        if data.get("action") == "delete":
            if not existing:
                raise ValueError("Discussion no longer exists")
            entries.remove(existing)
        elif data.get("action") == "comment":
            body, reply = data.get("body"), data.get("reply", "")
            if not isinstance(body, str) or not body.strip() or not isinstance(reply, str):
                raise ValueError("Please enter a comment.")
            hashes = data.get("commits", [])
            if not isinstance(hashes, list) or len(hashes) > 50:
                raise ValueError("Expected a list of commit hashes")
            status = data.get("status", "open")
            if status not in ("open", "resolved"):
                raise ValueError("Unknown comment status")
            linked = item.get("commits", [])
            item.update(body=body.strip(), reply=reply.strip(), updated=now, status=status,
                        commits=list(dict.fromkeys(h if h in linked else self.commit(h) for h in hashes)))
            if not existing:
                item["created"] = now
                entries.append(item)
        else:
            raise ValueError("Unknown action")
        write(self.comment_file, entries)
        return self.state()

    def details(self, query):
        if "commit" in query:
            linked = {sha for item in self.discussions() for sha in item.get("commits", [])}
            sha = self.commit(query["commit"], linked)
            diff = sources.git(self.repo, "show", "--no-ext-diff", "--no-textconv", "--format=short", sha)
            return {"diff": diff[:200000].decode(errors="replace"), "truncated": len(diff) > 200000}
        path = query.get("path")
        if path not in self.files:
            raise ValueError("Unknown file")
        return {"html": [preview(d[path]) if path in d else None for d in self.documents]}
