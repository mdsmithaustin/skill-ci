"""Join private discussions to target-file evidence. Approval records an implementation proposal."""
from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from pathlib import PurePosixPath

from skill_ci import files
from .comparison import digest
from .sources import git

HASH = re.compile(r"\b[0-9a-fA-F]{7,40}\b")


def source_path(session, path):
    source = session.source
    if source.agents and path.startswith("agents/"):
        return str(PurePosixPath(source.agents, path.removeprefix("agents/")))
    return str(PurePosixPath(source.path, path))


def valid_path(path):
    return (isinstance(path, str) and bool(path) and not path.startswith(("/", "-"))
            and not {"..", ".git"}.intersection(PurePosixPath(path).parts) and "\0" not in path)


def rule_file(session, ident):
    return session.adoptions / (digest(ident) + ".json")


RULE_FIELDS = {
    "title": "Title", "level": "Level", "method": "Method", "principle": "Proposed rule",
    "applies": "Applies to", "exceptions": "Exceptions", "owner": "Implementation owner",
    "coverage": "Existing coverage", "implementation": "Proposed implementation",
    "fail": "Should flag", "pass": "Should allow",
}


def validate_rule(value):
    if not isinstance(value, dict) or value.keys() != RULE_FIELDS.keys():
        raise ValueError("Provide a complete rule proposal with scope, implementation and regression cases.")
    result = {}
    for key, label in RULE_FIELDS.items():
        field = value[key]
        if not isinstance(field, str) or not field.strip() or len(field) > 2000:
            raise ValueError(f"{label} must contain 1 to 2000 characters.")
        result[key] = field.strip()
    return result


def default_message(rule):
    return f"Text removed in {rule['commit'][:10]} returned. Revisit discussion {rule['id']}."


def warnings(session):
    """Honor previously enabled line watches until withdrawn. Proposals never run here."""
    if not session.adoptions.is_dir():
        return
    for filename in sorted(session.adoptions.glob("*.json")):
        rule = json.loads(files.read_regular_text(filename))
        if "basis" in rule or rule.get("status", "adopted") != "adopted":
            continue
        path, ident = rule["path"], rule["id"]
        if path not in session.docs or rule["source"] != source_path(session, path):
            continue
        lines = session.files[path]["columns"][session.target]
        for occurrence, number in enumerate(i for i, line in enumerate(lines, 1) if line == rule["removed"]):
            yield dict(id=f"local-{digest(ident)[:20]}-{occurrence}", rule_id="Local", review_id=ident,
                       message=rule.get("message") or default_message(rule),
                       path=path, source=rule["source"], line=number, sr7_line=number,
                       sr7_text=rule["removed"], stale=False)


def hunks(patch):
    for body in re.split(r"^@@ [^\n]*\n", patch, flags=re.M)[1:]:
        lines = body.splitlines()
        yield ([s[1:] for s in lines if s.startswith("-")], [s[1:] for s in lines if s.startswith("+")])


class Report:
    def __init__(self, session):
        self.session = session
        self.threads = {c["id"]: c for c in session.discussions()}
        self.findings = {f["id"]: f for f in session.findings}
        self.commits, self.patches, self.head_files = session.git_cache

    def queue(self):
        rows = []
        saved = {p.stem for p in self.session.adoptions.glob("*.json") if p.is_file()}
        for ident, item in reversed(self.threads.items()):
            if not isinstance(ident, str):
                continue
            if not item.get("commits") and (not saved or digest(ident) not in saved):
                continue
            row = self.one(ident)
            if row["stage"] in ("eligible", "design", "approved", "adopted", "rejected", "revisit"):
                rows.append(row)
        return rows

    def evidence(self, ref, kind, path):
        if ref not in self.commits:
            try:
                self.commits[ref] = self.session.commit(ref)
            except ValueError:
                self.commits[ref] = None
        sha = self.commits[ref]
        entry = dict(ref=ref, kind=kind, commit=sha)
        if not sha:
            return dict(entry, result="unavailable or outside target history")
        if (sha, path) not in self.patches:
            patch = git(self.session.repo, "show", "--format=", "--no-color", "--no-ext-diff",
                        "--no-textconv", "--no-renames", "-U0", sha, "--", path)
            self.patches[sha, path] = patch.decode(errors="replace")
        patch = self.patches[sha, path]
        return dict(entry, result="file changed" if patch else "no file change", diff=patch[:32000],
                    truncated=len(patch)>32000)

    def committed_lines(self, path):
        if path not in self.head_files:
            try:
                raw = git(self.session.repo, "show", "--no-textconv", self.session.head + ":" + path)
                self.head_files[path] = raw.decode().splitlines()
            except (ValueError, UnicodeDecodeError):
                self.head_files[path] = []
        return self.head_files[path]

    def recent_edits(self, decision, source):
        start = decision.get("target") or decision.get("head")
        if not start or start == self.session.head or not self.session.head:
            return []
        try:
            base = self.session.commit(start)
        except ValueError:
            return []
        return git(self.session.repo, "log", "-30", "--format=%H", base + ".." + self.session.head,
                   "--", source).decode().splitlines()

    def one(self, ident):
        item = self.threads.get(ident)
        if not item:
            raise ValueError("Unknown discussion. Run skill-ci review --candidates for IDs.")
        finding = self.findings.get(ident, {})
        lesson = self.session.lessons.get(ident, {})
        decision = item.get("decision") or {}
        proposal = decision.get("recommendation") or finding.get("recommendation") or {}
        expected = decision.get("edited_text") or proposal.get("after")
        original = item.get("original_sr7_text") or item.get("sr7_text")
        before = proposal.get("before")
        if expected and before and original and original.count(before) == 1:
            expected = original.replace(before, expected)
        path = item["path"]
        source = item.get("source") or finding.get("source") or source_path(self.session, path)
        if not valid_path(source) or not valid_path(path):
            raise ValueError("Invalid review path")
        linked = item.get("commits", [])
        cited = HASH.findall(item.get("reply", "")) + lesson.get("citations", [])
        refs = dict.fromkeys(linked, "linked")
        for ref in cited:
            if not any(sha.startswith(ref) for sha in linked):
                refs.setdefault(ref, "cited")
        if not linked and decision.get("choice") == "accept" and expected:
            for sha in self.recent_edits(decision, source):
                if not any(sha.startswith(ref) for ref in refs):
                    refs[sha] = "possible"
        evidence = [self.evidence(ref, kind, source) for ref, kind in refs.items()]
        replacements = []
        for entry in evidence:
            if entry["result"] != "file changed":
                continue
            patch = self.patches[entry["commit"], source]
            for removed, added in hunks(patch):
                if original not in removed + added:
                    continue
                entry["result"] = "anchor changed"
                # A reviewed multi-line hunk needs explicit attribution. Never auto-link one.
                multiline = len(removed) != 1 or len(added) != 1
                if multiline and (entry["kind"] != "linked" or lesson.get("commit") != entry["commit"]
                                  or not lesson.get("rule")):
                    continue
                old, new = "\n".join(removed), "\n".join(added)
                if not old.strip() or not new.strip() or (expected and expected != new):
                    continue
                if (before and before not in old) or (decision and original in added):
                    continue
                head = "\n" + "\n".join(self.committed_lines(source)) + "\n"
                if f"\n{new}\n" not in head or f"\n{old}\n" in head:
                    entry["result"] = "later change"
                    continue
                entry["result"] = "replacement verified"
                if entry["kind"] == "linked":
                    replacements.append(dict(id=ident, path=path, source=source, commit=entry["commit"],
                                             removed=old, added=new))
        evidence = [e for e in evidence if e["kind"] != "possible" or e["result"] == "replacement verified"]
        rules = dict.fromkeys(lesson.get("rules", []))
        if item.get("rule_id"):
            rules[item["rule_id"]] = None
        criteria = {key: self.session.rules.get(key) for key in rules}
        scope = lesson.get("scope")
        change = None
        if finding.get("changed_sources"):
            stage, advice = "manual", "Review the changed source or caller before renewing this exception."
        elif item.get("exception") and item.get("status") == "resolved":
            stage, advice = "exception", "Resolved for the reviewed source and its callers."
        elif decision.get("choice") == "decline" or scope in ("keep", "later", "mixed", "local", "held"):
            stage, advice = "exception", "Review the exception or later decision. Do not infer a general rule."
        elif not decision and not item.get("reply"):
            stage, advice = "open", "Record the outcome or reply before drawing a lesson."
        elif proposal and not decision:
            stage, advice = "open", "Compare the proposal with the reply. Confirm whether the proposal was accepted."
        elif decision and not expected:
            stage, advice = "manual", "Review the outcome and any needed live evidence. No wording change was proposed."
        elif not linked:
            stage, advice = "unlinked", "Check the evidence and link the implementing commit, or retain as discussion only."
            if any(e["result"] == "replacement verified" for e in evidence):
                stage, advice = "verify", "A matching change was found. Confirm attribution in the discussion's Commits field."
        elif source != source_path(self.session, path) or path not in self.session.files:
            stage, advice = "manual", "Review the owning checker or runtime evidence outside this Markdown comparison."
        elif len(replacements) != 1 or any(e["kind"] == "linked" and not e["commit"] for e in evidence):
            stage, advice = "manual", "Reconcile the original, reply and committed diff. No unique surviving replacement."
        else:
            change = replacements[0]
            stage, advice = "design", "Use the verified change to draft a reusable rule and two regression cases."

        rule = None
        if change and lesson.get("rule") is not None:
            if lesson.get("commit", change["commit"]) != change["commit"]:
                stage, advice = "manual", "The rule proposal cites a different change. Recheck the discussion."
                change = None
            else:
                rule = validate_rule(lesson["rule"])
        # A refinement is relative to the reviewed discussion and source proposal.
        basis = digest(json.dumps([item, change, lesson, criteria], sort_keys=True))
        saved = rule_file(self.session, ident)
        active = json.loads(files.read_regular_text(saved)) if saved.is_file() else {}
        status = active.get("status", "adopted") if active else None
        if active and "basis" not in active:
            legacy = {k: v for k, v in active.items() if k not in ("status", "message")}
            if legacy == change and status == "adopted":
                stage, advice = "adopted", "A legacy line warning is active. Withdraw it to review a reusable rule."
            else:
                stage, advice = "revisit", "Review the earlier line-based decision before clearing it."
        elif active and (not change or active["basis"] != basis):
            stage, advice = "revisit", "Evidence or the original proposal changed. Review the saved decision."
        elif change:
            if active:
                rule = validate_rule(active["rule"])
            if rule:
                stage, advice = "eligible", "Approval records a proposal for implementation. It enables no checks."
                if status == "approved":
                    stage, advice = "approved", "Approved for implementation. The checker still needs to be built and tested."
                elif status == "rejected":
                    stage, advice = "rejected", "This rule proposal was set aside."
        etag = digest(repr((basis, active, stage)))
        return dict(id=ident, path=source, stage=stage, advice=advice, criteria=criteria, lesson=lesson, etag=etag,
                    basis=basis, change=change, saved_rule=active, saved_status=status,
                    comment=item["body"], reply=item.get("reply", ""), previous_reply=item.get("previous_reply"),
                    anchor=original, proposal=proposal, decision=decision, evidence=evidence, rule=rule)


def update(session, data):
    ident, action = data.get("id"), data.get("operation")
    if not isinstance(ident, str):
        raise ValueError("Choose a discussion.")
    if session.source.ref == "WORKTREE" and session.head:
        if git(session.repo, "rev-parse", "HEAD").decode().strip() != session.head:
            raise ValueError("Target commit changed. Rebuild the comparison before deciding.")
    row = Report(session).one(ident)
    if data.get("etag") != row["etag"]:
        raise ValueError("Candidate changed. Rebuild before saving.")
    path = rule_file(session, ident)
    stage = row["stage"]
    if action == "withdraw" and row["saved_status"]:
        path.unlink()
        return
    if action == "reopen" and stage == "rejected":
        rule, status = row["rule"], "draft"
    elif action == "refine" and stage in ("design", "eligible", "approved"):
        rule = validate_rule(data.get("rule"))
        status = "draft"
    elif action in ("adopt", "reject") and stage == "eligible":
        rule = row["rule"]
        status = "approved" if action == "adopt" else "rejected"
    else:
        raise ValueError(row["advice"])
    session.adoptions.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = dict(basis=row["basis"], change=row["change"], status=status, rule=rule)
    files.atomic_write(path, json.dumps(record).encode())


def describe(row):
    fields = [f"{row['id']} · {row['path']} · {row['stage']}", row["advice"]]
    if row["rule"]:
        fields.extend(f"{label} · {row['rule'][key]}" for key, label in RULE_FIELDS.items())
    if row["stage"] == "revisit":
        fields.append("Saved decision · " + json.dumps(row["saved_rule"], ensure_ascii=False))
    proposal, decision = row["proposal"], row["decision"]
    for label, value in [
        ("Historical scope", row["lesson"].get("scope")), ("Prior lesson", row["lesson"].get("note")),
        *row["criteria"].items(), ("Review anchor", row["anchor"]), ("Proposal", proposal.get("summary")),
        ("Reason", proposal.get("reason")), ("Suggested text", proposal.get("after")), ("Decision", decision.get("choice")),
        ("Accepted wording", decision.get("edited_text")), ("Comment", row["comment"]),
        ("Previous reply", row["previous_reply"]), ("Reply", row["reply"]),
    ]:
        if value:
            fields.append(f"{label} · {value}")
    for e in row["evidence"]:
        fields.append(f"{e['kind']} · {e['commit'] or e['ref']} · {e['result']}")
        if e.get("diff"):
            fields.append(e["diff"])
            if e["truncated"]:
                fields.append("Diff excerpt only. Inspect the full commit before deciding.")
    if row["stage"] == "eligible":
        fields.append(f"skill-ci review --approve {shlex.quote(row['id'])}")
    if row["saved_status"]:
        fields.append(f"skill-ci review --withdraw {shlex.quote(row['id'])}")
    return "\n".join(fields)


def rule_brief(key, rows):
    """Separate evidence for a rule from counterexamples and decisions still needing review."""
    covered = [row for row in rows if key in row["criteria"]]
    if not covered:
        raise ValueError("No discussion or rule with that ID. Run skill-ci review --candidates.")
    groups = {"verified": [], "exceptions": [], "pending": []}
    for row in covered:
        group = ("verified" if row["stage"] in ("design", "eligible", "approved", "adopted") else
                 "exceptions" if row["stage"] == "exception" else "pending")
        groups[group].append(row)
    question = covered[0]["criteria"][key] or "Review this criterion in its owning repository."
    lines = [f"{key} · {question}", "Advisory only. Review these cases together before changing the checker."]
    for group, members in groups.items():
        lines.append(f"\n{group.upper()} ({len(members)})")
        for row in members:
            note = row["lesson"].get("note") or row["proposal"].get("summary") or row["comment"]
            lines.append(f"{row['id']} · {row['stage']} · {note}")
            if row["decision"].get("edited_text"):
                lines.append("  Accepted wording · " + row["decision"]["edited_text"])
            if row["reply"] and not row["lesson"]:
                lines.append("  Reply · " + row["reply"])
            if row["change"]:
                lines.append("  Verified change · " + row["change"]["commit"][:10])
            if row["rule"]:
                rule = row["rule"]
                lines.append(f"  {rule['level']} · {rule['principle']}")
                lines.append(f"  {rule['owner']} · {rule['implementation']}")
    lines.append("\nInspect individual replies and diffs with skill-ci review --candidates ID.")
    return "\n".join(lines)


def command(session, args):
    if args.withdraw is not None:
        path = rule_file(session, args.withdraw)
        if not path.is_file():
            raise ValueError("No saved decision for that discussion.")
        path.unlink()
        print("Saved decision withdrawn. Discussion retained.")
        return 0
    report = Report(session)
    if args.adopt is not None:
        row = report.one(args.adopt)
        if row["stage"] not in ("eligible", "approved"):
            raise ValueError(row["advice"])
        if row["stage"] == "eligible":
            session.change(dict(action="candidate", operation="adopt", version=session.version,
                                id=row["id"], etag=row["etag"]))
        print(f"Approved {row['id']} for implementation. No checks enabled.")
        return 0
    key = args.candidates
    if key in report.threads:
        row = report.one(key)
        print(json.dumps(row, ensure_ascii=False) if args.json else describe(row))
        return 0
    ids = [ident for ident in reversed(report.threads) if not key or report.threads[ident].get("rule_id") == key
           or key in session.lessons.get(ident, {}).get("rules", [])]
    rows = [report.one(ident) for ident in ids]
    brief = rule_brief(key, rows) if key else None
    if args.json:
        print(json.dumps(dict(profile=session.name, head=session.head, brief=brief, candidates=rows), ensure_ascii=False))
    elif brief:
        print(brief)
    else:
        print(f"{len(rows)} discussions · {session.name} · {session.head or 'local'}")
        print(" · ".join(f"{n} {key}" for key, n in Counter(row["stage"] for row in rows).items()))
        for row in sorted(rows, key=lambda c: c["stage"] not in ("eligible", "approved", "design", "revisit", "adopted")):
            keys = ",".join(row["criteria"]) or "—"
            label = row["rule"]["title"] if row["rule"] else row["path"]
            print(f"{row['stage']:10} {row['id']}  {keys}  {label}")
        print("Inspect a recommendation with skill-ci review --candidates ID or group cases by rule ID.")
    return 0
