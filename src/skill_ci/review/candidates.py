"""Join private discussions to target-file evidence. Only explicit adoption enables a warning."""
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


def warnings(session):
    if not session.adoptions.is_dir():
        return
    for filename in sorted(session.adoptions.glob("*.json")):
        rule = json.loads(files.read_regular_text(filename))
        path, ident = rule["path"], rule["id"]
        if path not in session.docs or rule["source"] != source_path(session, path):
            continue
        lines = session.files[path]["columns"][session.target]
        for occurrence, number in enumerate(i for i, line in enumerate(lines, 1) if line == rule["removed"]):
            yield dict(id=f"local-{digest(ident)[:20]}-{occurrence}", rule_id="Local", review_id=ident,
                       message=f"Text removed in {rule['commit'][:10]} returned. Revisit discussion {ident}.",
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
        self.commits, self.patches, self.head_files = {}, {}, {}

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
                self.head_files[path] = set(raw.decode().splitlines())
            except (ValueError, UnicodeDecodeError):
                self.head_files[path] = set()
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
                # Older records sometimes anchor the new line. Only pair unambiguous replacements.
                if len(removed) != 1 or len(added) != 1 or not removed[0].strip() or not added[0].strip():
                    continue
                if expected and expected != added[0]:
                    continue
                if before and before not in removed[0]:
                    continue
                if original == added[0] and decision:
                    continue
                head = self.committed_lines(source)
                if added[0] not in head or removed[0] in head:
                    entry["result"] = "later change"
                    continue
                entry["result"] = "replacement verified"
                if entry["kind"] == "linked":
                    replacements.append(dict(id=ident, path=path, source=source, commit=entry["commit"],
                                             removed=removed[0], added=added[0]))
        evidence = [e for e in evidence if e["kind"] != "possible" or e["result"] == "replacement verified"]
        rules = dict.fromkeys(lesson.get("rules", []))
        if item.get("rule_id"):
            rules[item["rule_id"]] = None
        criteria = {key: self.session.rules.get(key) for key in rules}
        scope = lesson.get("scope")
        rule = None
        if decision.get("choice") == "decline" or scope in ("keep", "later", "mixed", "local", "held"):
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
            rule = replacements[0]
            stage, advice = "eligible", "Consider warning if the removed line returns in this file. Allow other valid wording."
        saved = rule_file(self.session, ident)
        if saved.is_file():
            active = json.loads(files.read_regular_text(saved))
            if active == rule:
                stage, advice = "adopted", "The local advisory is active for this file."
            else:
                stage, advice = "revisit", "The earlier adoption differs from current evidence. Review or withdraw it."
        return dict(id=ident, path=source, stage=stage, advice=advice, criteria=criteria, lesson=lesson,
                    comment=item["body"], reply=item.get("reply", ""), previous_reply=item.get("previous_reply"),
                    anchor=original, proposal=proposal, decision=decision, evidence=evidence, rule=rule)


def describe(row):
    fields = [f"{row['id']} · {row['path']} · {row['stage']}", row["advice"]]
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
        fields.extend(["Warn only on return of this line", row["rule"]["removed"],
                       f"skill-ci review --adopt {shlex.quote(row['id'])}"])
    if row["stage"] in ("adopted", "revisit"):
        fields.append(f"skill-ci review --withdraw {shlex.quote(row['id'])}")
    fields.append("For a broader rule, check other callers and exceptions. Test a violation and a valid alternative.")
    return "\n".join(fields)


def rule_brief(key, rows):
    """Separate evidence for a rule from counterexamples and decisions still needing review."""
    covered = [row for row in rows if key in row["criteria"]]
    if not covered:
        raise ValueError("No discussion or rule with that ID. Run skill-ci review --candidates.")
    groups = {"verified": [], "exceptions": [], "pending": []}
    for row in covered:
        group = ("verified" if row["stage"] in ("eligible", "adopted") else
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
            if row["rule"]:
                lines.append("  Verified change · " + row["rule"]["commit"][:10])
    lines.append("\nInspect individual replies and diffs with skill-ci review --candidates ID.")
    return "\n".join(lines)


def command(session, args):
    if args.withdraw is not None:
        path = rule_file(session, args.withdraw)
        if not path.is_file():
            raise ValueError("No local advisory for that discussion.")
        path.unlink()
        print("Local advisory withdrawn. Discussion retained.")
        return 0
    report = Report(session)
    if args.adopt is not None:
        row = report.one(args.adopt)
        if row["stage"] not in ("eligible", "adopted"):
            raise ValueError(row["advice"])
        session.adoptions.mkdir(mode=0o700, parents=True, exist_ok=True)
        files.atomic_write(rule_file(session, row["id"]), json.dumps(row["rule"]).encode())
        print(f"Adopted {row['id']} for {row['path']} in local review. Advisory only.")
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
        for row in sorted(rows, key=lambda c: c["stage"] not in ("eligible", "revisit", "adopted")):
            keys = ",".join(row["criteria"]) or "—"
            print(f"{row['stage']:10} {row['id']}  {keys}  {row['path']}")
        print("Inspect a recommendation with skill-ci review --candidates ID or group cases by rule ID.")
    return 0
