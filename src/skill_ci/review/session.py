from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from skill_ci import files
from . import candidates, sources
from .comparison import anchor, compare, digest, preview, references


def read(path, fallback):
    return json.loads(files.read_regular_text(path)) if path.exists() else fallback


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    files.atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode())


def read_discussions(path):
    data = read(path, [])
    if not isinstance(data, list) or not all(isinstance(c, dict) and {"id", "path", "body"} <= c.keys() for c in data):
        raise ValueError("expected an array of viewer comments")
    return data


class Session:
    def __init__(self, name, selected, directory, cache, comments=None, advisories=None, previous=None):
        self.name = name
        self.target = next(i for i, s in enumerate(selected) if s.target)
        self.source = selected[self.target]
        self.adoptions = directory.parent / "adopted"
        self.base = next((i for i, s in enumerate(selected) if s.base),
                         1 if len(selected) == 3 else 1 - self.target if len(selected) == 2 else 0)
        self.comment_file = comments or directory / "comments.json"
        history = self.comment_file.is_file()
        trees = [sources.load(s, cache, allow_empty=history or len(selected) > 1,
                              previous=(previous.sources[i]["revision"], previous.documents[i]) if previous else None)
                 for i, s in enumerate(selected)]
        if not history and not any(docs for _, _, docs in trees):
            raise ValueError("The comparison contains no Markdown files.")
        self.sources = [dict(name=s.name, ref=s.ref, revision=revision, path=s.path, base=s.base,
                             target=s.target) for s, (_, revision, _) in zip(selected, trees)]
        self.repo, self.head, self.docs = trees[self.target]
        self.documents = [t[2] for t in trees]
        if previous and self.documents == previous.documents:
            self.files, self.refs = previous.files, previous.refs
        else:
            self.files = compare(self.documents, self.target, self.base)
            self.refs = references(self.docs)
        self.legacy = comments.parent if comments and (comments.parent / "raw/rows").is_dir() else None
        self.review_file = directory / "reviewed.json"
        if advisories is not None and not advisories.exists():
            raise ValueError("advisory snapshot not found")
        report = read(advisories, {}) if advisories else {}
        self.rules = report.get("rules", {})
        self.lessons = report.get("lessons", {})
        self.has_scan = advisories is not None
        self.scan_head = report.get("head")
        self.scan_findings = [self.locate(issue) for issue in report.get("findings", [])]
        self.git_cache = {}, {}, {}
        if previous and self.head and self.head == previous.head and self.repo == previous.repo:
            commits, patches, lines = previous.git_cache
            # Retry unavailable objects and re-resolve abbreviated names on rebuild.
            self.git_cache = ({ref: sha for ref, sha in commits.items() if ref == sha},
                              patches, {name: text for name, text in lines.items() if text})
        self.refresh_warnings()
        self.recent = {}
        if self.head:
            log = sources.git(self.repo, "log", "-100", "--format=%H %s", self.head)
            self.recent = dict(line.partition(" ")[::2] for line in log.decode(errors="replace").splitlines())

    def exception_sources(self, issue):
        path = issue["path"]
        callers = {source for source, _, kind, _ in self.refs.get(path, []) if kind in ("link", "skill", "path")}
        return {name: digest(self.docs[name]) for name in sorted(callers | {path}) if name in self.docs}

    def refresh_warnings(self, entries=None):
        if entries is None:
            entries = self.discussions()
        decisions = {c["id"]: c for c in entries if c.get("exception") and c.get("status") == "resolved"}
        self.findings, self.exceptions = [], []
        for issue in self.scan_findings:
            item = decisions.get(issue["id"])
            if item and (item["path"], item.get("rule_id")) == (issue["path"], issue["rule_id"]):
                saved, current = item["exception"], self.exception_sources(issue)
                changed = sorted(p for p in saved.keys() | current.keys() if saved.get(p) != current.get(p))
                if not changed:
                    self.exceptions.append(issue)
                    continue
                issue = dict(issue, changed_sources=changed)
            self.findings.append(issue)
        self.findings.extend(candidates.warnings(self))
        self.version = digest(repr(self.sources) + repr([f["fingerprint"] for f in self.files.values()])
                              + repr((self.scan_head, self.findings, self.exceptions)))

    def locate(self, issue):
        path = issue["path"]
        number = issue.get("sr7_line") or issue.get("line")
        result = dict(issue, sr7_line=number)
        if path not in self.docs:
            return dict(result, line=None, outside=True,
                        stale=path in self.files or bool(self.scan_head and self.scan_head != self.head))
        lines = self.files[path]["columns"][self.target]
        if issue.get("sr7_text"):
            line, stale = anchor(result, lines)
            return dict(result, line=line, stale=stale)
        valid = type(number) is int and 1 <= number <= len(lines)
        stale = bool(number and (not valid or self.scan_head and self.scan_head != self.head))
        return dict(result, line=number if valid and not stale else None, stale=stale,
                    sr7_text=lines[number - 1] if valid and not stale else None)

    def discussions(self):
        return read_discussions(self.comment_file)

    def state(self, entries=None):
        if entries is None:
            entries = self.discussions()
        comments = []
        for item in entries:
            path = item["path"]
            lines = (self.files[path]["columns"][self.target] or []) if path in self.files else []
            line, stale = anchor(item, lines)
            comments.append({**item, "line": line, "stale": stale, "etag": digest(repr(item))})
        return dict(comments=comments, reviewed=self.reviewed(self.marks()))

    def reviewed(self, marked):
        return [p for p, f in self.files.items() if marked.get(p) == f["fingerprint"]]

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
                    files=self.files, refs=self.refs, findings=self.findings, exceptions=self.exceptions,
                    rules=self.rules, hasScan=self.has_scan, scanHead=self.scan_head,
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
        import fcntl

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
        if data.get("action") == "candidate":
            candidates.update(self, data)
            return self.review_state()
        if data.get("action") == "review":
            if path not in self.files:
                raise ValueError("Unknown file")
            marks = self.marks()
            if data.get("checked"):
                marks[path] = self.files[path]["fingerprint"]
            else:
                marks.pop(path, None)
            write(self.review_file, marks)
            return dict(reviewed=self.reviewed(marks))
        entries = self.discussions()
        ident = data.get("id")
        existing = next((c for c in entries if c["id"] == ident), None)
        finding = next((f for f in self.scan_findings if f["id"] == ident), None)
        if (existing and data.get("etag") != digest(repr(existing))) or (not existing and data.get("etag")):
            raise ValueError("Another reviewer changed this thread. Copy your draft and reload.")
        now = datetime.now(UTC).isoformat()
        if existing:
            item = existing
        elif finding:
            item = {k: finding[k] for k in ("id", "path", "rule_id", "row", "sr7_line", "sr7_text", "source",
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
        previous_status = item.get("status", "open")
        if data.get("action") == "decision":
            choice = data.get("choice")
            proposal = finding.get("recommendation") if finding else None
            if "edited_text" in data:
                text = data["edited_text"]
                if (choice != "accept" or not proposal or not isinstance(proposal.get("after"), str)
                        or not isinstance(text, str) or not text.strip()):
                    raise ValueError("Enter replacement text for a proposed edit.")
            if choice == "clear" and existing and item.get("decision"):
                del item["decision"]
                item["updated"] = now
                if item.get("status") == "open" and not (
                    item["body"] or item.get("reply") or item.get("commits") or item.get("status_history")
                ):
                    entries.remove(item)
            elif choice in ("accept", "decline") and proposal:
                if finding["stale"] or (item["path"], item.get("rule_id")) != (finding["path"], finding["rule_id"]):
                    raise ValueError("The source changed. Refresh the advisory scan before deciding.")
                if not existing:
                    item.update(body="", reply="", commits=[], status="open", created=now)
                    entries.append(item)
                if finding.get("source"):
                    item["source"] = finding["source"]
                decision = dict(choice=choice, recommendation=proposal, message=finding.get("message"),
                                head=self.scan_head, target=self.head, at=now)
                if "edited_text" in data and data["edited_text"] != proposal["after"]:
                    decision["edited_text"] = data["edited_text"]
                item.update(updated=now, decision=decision)
            else:
                raise ValueError("Choose a current recommendation.")
        elif data.get("action") == "delete":
            if not existing:
                raise ValueError("Discussion no longer exists")
            entries.remove(existing)
        elif data.get("action") == "status":
            if not existing:
                raise ValueError("Discussion no longer exists")
            status = data.get("status")
            if status not in ("open", "resolved"):
                raise ValueError("Unknown comment status")
            if status == "open":
                item.pop("exception", None)
            item.update(status=status, updated=now)
        elif data.get("action") == "comment":
            body, reply = data.get("body"), data.get("reply", "")
            body_optional = item.get("decision") or item.get("body") == ""
            if not isinstance(body, str) or not (body.strip() or body_optional) or not isinstance(reply, str):
                raise ValueError("Please enter a comment.")
            hashes = data.get("commits", [])
            if not isinstance(hashes, list) or len(hashes) > 50:
                raise ValueError("Expected a list of commit hashes")
            status = data.get("status", "open")
            if status == "keep-exception" and item.get("exception"):
                status = "resolved"
            elif status == "exception":
                if (not finding or finding["stale"] or finding["path"] not in self.docs
                        or (finding["path"], finding["rule_id"]) != (item["path"], item.get("rule_id"))):
                    raise ValueError("Resolve an exception against a current Markdown advisory.")
                item["exception"] = self.exception_sources(finding)
                status = "resolved"
            elif status in ("open", "resolved"):
                item.pop("exception", None)
            else:
                raise ValueError("Unknown comment status")
            linked = item.get("commits", [])
            item.update(body=body.strip(), reply=reply.strip(), updated=now, status=status,
                        commits=list(dict.fromkeys(h if h in linked else self.commit(h) for h in hashes)))
            if not existing:
                item["created"] = now
                entries.append(item)
        else:
            raise ValueError("Unknown action")
        if item.get("status", "open") != previous_status:
            item.setdefault("status_history", []).append(dict(status=item["status"], at=now))
        write(self.comment_file, entries)
        return self.review_state(entries)

    def review_state(self, entries=None):
        if entries is None:
            entries = self.discussions()
        self.refresh_warnings(entries)
        return dict(findings=self.findings, exceptions=self.exceptions, version=self.version, **self.state(entries))

    def details(self, query):
        if "commit" in query:
            linked = {sha for item in self.discussions() for sha in item.get("commits", [])}
            sha = self.commit(query["commit"], linked)
            diff = sources.git(self.repo, "show", "--no-ext-diff", "--no-textconv", "--format=short", sha)
            return {"diff": diff[:200000].decode(errors="replace"), "truncated": len(diff) > 200000}
        path = query.get("path")
        if path not in self.files:
            raise ValueError("Unknown file")
        return {"html": [preview(d[path], i == self.target) if path in d else None
                         for i, d in enumerate(self.documents)]}
