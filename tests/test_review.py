import importlib.util
import json
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skill_ci.cli import build_parser
from skill_ci.review import Workspace
from skill_ci.review.comparison import align, anchor, preview, references
from skill_ci.review.sources import Source, load, profiles
from skill_ci.review.settings import remote_key
from support import ENVIRONMENT, ISOLATED_GIT, skill_ci


RULE = dict(title="Keep the handoff actionable", level="Generic", method="Review",
            principle="Name the recipient and the required result.", applies="Explicit handoffs",
            exceptions="Standalone steps", owner="Reviewer", coverage="Recipient checked",
            implementation="Compare the output with the recipient's inputs.",
            fail="Send an unspecified result.", **{"pass": "Send the reviewer the changed file list."})


class Comparison(unittest.TestCase):
    def test_each_file_dot_compares_one_source_to_the_configured_base(self):
        from skill_ci.review.comparison import compare
        left = {"one": "changed", "two": "", "three": "new", "four": "left"}
        base = {"one": "old", "two": "", "five": "base"}
        right = {"one": "old", "three": "other", "five": "change"}
        rows = compare([left, base, right], 2, 1)
        self.assertEqual(rows["one"]["sides"], ["changed", "base", "same"])
        self.assertEqual(rows["two"]["sides"], ["same", "base", "missing"])
        self.assertEqual(rows["three"]["sides"], ["new", "base", "new"])
        self.assertEqual(rows["four"]["sides"], ["new", "base", "missing"])
        self.assertEqual(rows["five"]["sides"], ["missing", "base", "changed"])
        self.assertEqual(compare([base, left, right], 1, 0)["one"]["sides"], ["base", "changed", "same"])
        self.assertEqual(compare([right, base], 0, 1)["one"]["sides"], ["same", "base"])

    def test_remote_key_ignores_transport_credentials_and_preserves_nonstandard_ports(self):
        for url in ("git@github.com:Org/Repo.git", "ssh://git@github.com:22/org/repo",
                    "https://user@github.com/Org/Repo.git/", "https://github.com/org/repo"):
            self.assertEqual(remote_key(url), "github.com/org/repo")
        self.assertEqual(remote_key("ssh://host:2222/Team/Repo.git"), "host:2222/Team/Repo")
        self.assertIsNone(remote_key("/local/mirror"))

    def test_alignment_preserves_order_repetition_and_shared_insertions(self):
        columns = [["a", "x", "y", "z"], ["a", "z"], ["a", "y", "z"]]
        self.assertEqual(align(columns, 1), [[1, 1, 1], [2, None, None], [3, None, 2], [4, 2, 3]])
        rng = random.Random(7)
        for _ in range(200):
            cols = [rng.choices("abc", k=rng.randrange(12)) or None for _ in range(rng.randint(1, 3))]
            rows = align(cols, rng.randrange(len(cols)))
            self.assertTrue(all(any(row) for row in rows))
            for n, col in enumerate(cols):
                self.assertEqual([r[n] for r in rows if r[n]], list(range(1, len(col or []) + 1)))

    def test_anchors_avoid_guessing_after_an_ambiguous_move(self):
        record = dict(sr7_text="Repeat", sr7_line=1)
        self.assertEqual(anchor(record, ["New", "Repeat"]), (2, False))
        self.assertEqual(anchor(record, ["New", "Repeat", "Repeat"]), (None, True))
        self.assertEqual(anchor(record, ["Changed"]), (None, True))

    def test_preview_and_references(self):
        text = "---\nname: demo\n---\n# Title\n<script>alert(1)</script>\n\n![image](https://example.org/x)\n\n[Other](../other/SKILL.md)\nUse $other."
        rendered = preview(text)
        self.assertIn("Frontmatter", rendered)
        self.assertIn("<h1>Title</h1>", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img", rendered)
        refs = references({"demo/SKILL.md": text, "other/SKILL.md": "Other"})
        self.assertEqual([r[2] for r in refs["other/SKILL.md"]], ["link", "skill"])


class Review(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", ENVIRONMENT | ISOLATED_GIT, clear=True))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        os.environ["XDG_CONFIG_HOME"] = str(self.root / ".private")
        os.environ["XDG_STATE_HOME"] = str(self.root / ".state")
        self.config = self.root / ".skill-review.toml"
        self.path = self.root / "skills/demo/SKILL.md"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("First\nTarget\n")
        self.git("init", "-q")
        self.git("add", "skills")
        self.git("commit", "-qm", "Original")
        self.git("tag", "before")
        self.git("branch", "baseline")
        self.config.write_text("""
[review]
default = "three"
[review.three]
sources = ["old","base","now"]
[review.two]
sources = ["old","now"]
[review.one]
sources = ["now"]
[review.sources.old]
ref = "before"
[review.sources.base]
ref = "baseline"
base = true
[review.sources.now]
ref = "WORKTREE"
target = true
""")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def workspace(self, *options):
        argv = ["review", "--config", str(self.config), "--state-dir", str(self.root / "state"), *options]
        args = build_parser("test").parse_args(argv)
        args.loaded = None
        return Workspace(args, self.root)

    def local(self, at, *options):
        from contextlib import chdir
        with chdir(at):
            args = build_parser("test").parse_args(["review", *options])
            args.loaded = None
            return Workspace(args, self.root)

    def test_automatic_comparison_and_private_storage(self):
        self.config.unlink()
        first = self.local(self.path.parent)
        self.assertEqual(first.initial, "changes")
        self.assertEqual([s.ref for s in first.profiles["changes"]], ["HEAD", "WORKTREE"])
        current = first.sessions["changes"]
        self.assertTrue(current.comment_file.is_relative_to(self.root / ".state"))
        current.change(dict(version=current.version, path="demo/SKILL.md", action="comment", body="Keep this"))
        other = first.load("browse")
        self.assertEqual(other.discussions()[0]["body"], "Keep this")
        self.assertNotEqual(current.review_file, other.review_file)
        self.assertEqual(other.comment_file, current.comment_file)
        with tempfile.TemporaryDirectory() as folder:
            leaf = Path(folder) / "demo"
            leaf.mkdir()
            (leaf / "SKILL.md").write_text("Local")
            self.assertEqual(self.local(leaf.parent).initial, "browse")

    def test_worktrees_share_history_and_use_their_own_sources(self):
        self.git("remote", "add", "origin", "git@github.com:org/repo.git")
        home = self.root / ".private/skill-ci"
        home.mkdir(parents=True)
        self.config.rename(home / "fallback.toml")
        (home / "review.toml").write_text("""
[repositories."github.com/org/repo"]
comments = "history.json"
default = "two"
fallback = "fallback.toml"
""")
        (home / "history.json").write_text("[]")
        first = self.local(self.root).sessions["two"]
        self.assertEqual(first.comment_file, home / "history.json")
        self.path.write_text("A different target\n")
        self.git("commit", "-qam", "Revised")
        first = self.local(self.root).sessions["two"]
        first.change(dict(version=first.version, path="demo/SKILL.md", action="comment", body="Shared",
                          commits=[first.head], line=1))
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / "linked"
            self.git("worktree", "add", "--quiet", "--detach", str(other), "before")
            second = self.local(other / "skills").sessions["two"]
            self.assertNotEqual(second.head, first.head)
            self.assertEqual(second.docs["demo/SKILL.md"], "First\nTarget\n")
            self.assertEqual(second.comment_file, first.comment_file)
            shared = second.state()["comments"][0]
            self.assertTrue(shared["stale"])
            self.assertIn("Revised", second.details({"commit": first.head})["diff"])
            second.change(dict(action="comment", version=second.version, id=shared["id"], etag=shared["etag"],
                               body=shared["body"], reply="From sibling", commits=shared["commits"]))
            self.assertEqual(first.discussions()[0]["reply"], "From sibling")
            with self.assertRaises(ValueError):
                second.change(dict(action="comment", version=second.version, body="New", path="demo/SKILL.md",
                                   commits=[first.head]))
            isolated = self.local(other, "--profile", "one", "--state-dir", str(self.root / "scratch"))
            self.assertEqual(isolated.initial, "one")
            self.assertEqual(isolated.sessions["one"].discussions(), [])

    def test_script_only_branch_retains_discussions(self):
        self.path.unlink()
        self.path.with_name("main.py").write_text("pass")
        comments = self.root / "history.json"
        comments.write_text(json.dumps([dict(id="old", path="demo/SKILL.md", body="Keep", sr7_text="Old")]))
        w = self.workspace("--comments", str(comments))
        self.assertEqual(w.sessions["three"].files["demo/SKILL.md"]["kind"], "missing")
        snap = w.load("one").snapshot()
        self.assertEqual(snap["files"], {})
        self.assertTrue(snap["comments"][0]["stale"])

    def test_local_mirrors_and_command_line_precedence(self):
        self.git("remote", "add", "origin", "https://github.com/org/repo.git")
        home = self.root / ".private/skill-ci"
        home.mkdir(parents=True)
        (home / "review.toml").write_text("""
[repositories."github.com/org/repo"]
default = "two"
[repositories."github.com/org/repo".mirrors]
old = "../.."
""")
        self.config.write_text(self.config.read_text().replace('ref = "before"',
                               'repo = "https://example.org/team/repo.git"\nref = "before"'))
        self.assertEqual(self.local(self.root).profiles["two"][0].repo, self.root.as_uri())
        with tempfile.TemporaryDirectory() as d:
            w = self.local(self.root, "--repo", "old=" + d, "--profile", "one")
            self.assertEqual(w.profiles["two"][0].repo, Path(d).resolve().as_uri())

    def test_review_uses_the_installed_ui_even_with_an_unreachable_old_pin(self):
        self.config.unlink()
        for setting in ("", 'skills_dir = "skills"'):
            (self.root / ".skill-ci.toml").write_text('version = "v1.0.0"\nsource = "./missing"\n' + setting)
            result = skill_ci("review", "--summary", cwd=self.path.parent, env=dict(os.environ))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("changes: 1 file", result.stdout)
            self.assertIn("Local discussion file:", result.stdout)

    def test_first_working_tree_skill_can_be_reviewed_before_commit(self):
        self.config.unlink()
        self.git("rm", "--cached", "skills/demo/SKILL.md")
        self.git("commit", "-qm", "Remove skill")
        comparison = self.local(self.root).sessions["changes"]
        self.assertEqual(comparison.files["demo/SKILL.md"]["kind"], "added")

    def test_deleting_last_skill_directory_keeps_head_visible(self):
        self.config.unlink()
        self.git("rm", "-qr", "skills")
        self.assertFalse((self.root / "skills").exists())
        comparison = self.local(self.root).sessions["changes"]
        self.assertEqual(comparison.files["demo/SKILL.md"]["kind"], "missing")
        self.git("commit", "-qm", "Remove skills")
        with self.assertRaisesRegex(ValueError, "no Markdown"):
            self.local(self.root)

    def test_git_and_worktree_use_the_same_line_endings(self):
        self.config.unlink()
        self.path.write_bytes(b"First\r\nSecond\rThird\r\n")
        self.git("commit", "-qam", "Mixed line endings")
        row = self.local(self.root).sessions["changes"].files["demo/SKILL.md"]
        self.assertEqual(row["kind"], "same")
        self.assertEqual(row["changes"], [])

    def test_empty_comparison_side_still_requires_a_valid_repository_and_ref(self):
        for repo, error in [(self.root / "absent", "no such repository"), (self.root, "cannot resolve")]:
            with self.subTest(repo=repo):
                source = Source("old", repo.as_uri(), "absent", "skills", None, False, False)
                with self.assertRaisesRegex(ValueError, error):
                    load(source, self.root, allow_empty=True)

    def test_profiles_and_revision_integrity(self):
        self.path.write_text("New\nFirst\nTarget\n")
        self.path.with_name("link.md").symlink_to(self.config)
        self.path.with_name("notes.md").write_text("Untracked")
        before = self.git("status", "--porcelain")
        w = self.workspace()
        for profile, length in [("one", 1), ("two", 2), ("three", 3)]:
            s = w.load(profile)
            self.assertEqual(len(s.sources), length)
            self.assertEqual(s.files["demo/SKILL.md"]["columns"][-1][0], "New")
            self.assertNotIn("demo/link.md", s.files)
            self.assertIn("demo/notes.md", s.files)
            if length > 1:
                self.assertEqual(s.files["demo/SKILL.md"]["columns"][0][0], "First")
        self.assertEqual(self.git("status", "--porcelain"), before)

    def test_reload_rebuilds_branch_and_worktree_against_pinned_source(self):
        path = "demo/SKILL.md"
        w = self.workspace()
        original = w.request("/snapshot", {}, None)
        s = w.sessions["three"]
        s.change(dict(version=s.version, action="comment", path=path, line=2, body="Preserve this"))
        self.path.write_text("Committed\nTarget\n")
        self.git("commit", "-qam", "Move comparison branch")
        self.git("branch", "-f", "baseline", "HEAD")
        self.path.write_text("Uncommitted\nInserted\nTarget\n")
        self.path.with_name("added.md").write_text("New file")
        snapshot = w.request("/reload", {"profile": "three"}, {})
        self.assertNotEqual(snapshot["version"], original["version"])
        self.assertEqual([col[0] for col in snapshot["files"][path]["columns"]],
                         ["First", "Committed", "Uncommitted"])
        self.assertEqual(snapshot["comments"][0]["line"], 3)
        self.assertIn("demo/added.md", snapshot["files"])
        self.path.with_name("added.md").unlink()
        self.assertNotIn("demo/added.md", w.request("/reload", {}, {})["files"])
        self.assertEqual(w.request("/snapshot", {}, None)["comments"][0]["body"], "Preserve this")

    def test_reload_reuses_immutable_evidence_but_rechecks_worktree_and_decisions(self):
        from skill_ci.review import sources

        self.path.write_text("First\nRevised\n")
        self.git("commit", "-qam", "Revise")
        commit = self.git("rev-parse", "HEAD")
        item = dict(id="entry", path="demo/SKILL.md", body="Check", reply="Done", commits=[commit],
                    sr7_text="Target", sr7_line=2)
        comments = self.root / "comments.json"
        comments.write_text(json.dumps([item]))
        w = self.workspace("--comments", str(comments))
        original = w.request("/snapshot", {}, None)
        self.assertEqual(original["candidates"][0]["stage"], "design")
        with patch.object(sources, "read_tree", wraps=sources.read_tree) as trees, \
                patch("skill_ci.review.candidates.git", wraps=sources.git) as evidence:
            same = w.request("/reload", {}, {})
            self.assertEqual(original, same)
            item["reply"] = "Clarification"
            comments.write_text(json.dumps([item]))
            self.path.write_text("Working tree\nRevised\n")
            changed = w.request("/reload", {}, {})
            self.assertEqual(changed["files"][item["path"]]["columns"][-1][0], "Working tree")
            self.assertEqual(changed["candidates"][0]["reply"], item["reply"])
            trees.assert_not_called()
            evidence.assert_not_called()
        self.path.write_text("Working tree\nSuperseded\n")
        self.git("commit", "-qam", "Supersede")
        self.assertEqual(w.request("/reload", {}, {})["candidates"], [])

    def test_review_mark_returns_only_reviewed_paths_and_preserves_notes(self):
        w = self.workspace()
        snap = w.request("/snapshot", {}, None)
        path = "demo/SKILL.md"
        w.request("/change", {}, dict(action="comment", version=snap["version"], body="Note", path=path))
        delta = w.request("/change", {}, dict(action="review", version=snap["version"], path=path, checked=True))
        self.assertEqual(delta, {"reviewed": [path]})
        self.assertEqual(w.request("/snapshot", {}, None)["comments"][0]["body"], "Note")

    def test_isolated_remote_fetch_and_mirror_override(self):
        from skill_ci.review import sources
        real_git = sources.git
        remote = "https://example.org/demo.git"

        def fetch(directory, *args, **kwargs):
            if args[0] == "fetch":
                self.assertEqual(args[-2], remote)
                args = (*args[:-2], self.root.as_uri(), args[-1])
            return real_git(directory, *args, **kwargs)

        source = Source("remote", remote, "before", "skills", None, False, True)
        with patch.object(sources, "git", side_effect=fetch):
            repo, rev, docs = load(source, self.root)
            self.assertNotEqual(repo, self.root)
            self.assertEqual(rev, self.git("rev-parse", "HEAD"))
            self.assertEqual(docs["demo/SKILL.md"], "First\nTarget\n")
            empty = Source("remote", remote, "before", "absent", None, False, False)
            self.assertEqual(load(empty, self.root, allow_empty=True)[2], {})
        self.config.write_text(self.config.read_text().replace('ref = "before"', f'repo = "{remote}"\nref = "before"'))
        self.assertEqual(self.workspace("--repo", f"old={self.root}").sessions["three"].documents[0], docs)

    def test_middle_target_requires_an_explicit_base(self):
        config = self.config.read_text().replace('["old","base","now"]', '["old","now","base"]')
        self.config.write_text(config.replace("base = true", ""))
        with self.assertRaisesRegex(ValueError, "base"):
            self.workspace()
        self.config.write_text(config)
        row = self.workspace().sessions["three"].files["demo/SKILL.md"]
        self.assertEqual(row["sides"], ["same", "same", "base"])

    def test_profile_validation(self):
        original = self.config.read_text()
        for bad in ['["old","base","now","old"]', '["old","old"]', '["missing"]', '[]']:
            self.config.write_text(original.replace('["old","base","now"]', bad))
            with self.assertRaises(ValueError):
                profiles(self.config, [])
        for line in ['path = "../private"', 'repo = "https://secret@example.org/private"', 'ref = "--help"']:
            self.config.write_text(original.replace('ref = "before"', line))
            with self.assertRaises(ValueError):
                profiles(self.config, [])

    def test_feedback_loop_and_stale_writes(self):
        comments = self.root / "comments.json"
        previous = {"path": "demo/SKILL.md", "id": "prior", "body": "Earlier", "reply": "Keep", "other": 9}
        comments.write_text(json.dumps([previous]))
        report = self.root / "report.json"
        issue = dict(id="lint-1", rule_id="G6", path="demo/SKILL.md", sr7_line=2, sr7_text="Target", row=1)
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--comments", str(comments), "--advisories", str(report))
        s = w.sessions["three"]
        post = dict(action="comment", version=s.version, id="lint-1", body="Question", reply="Evidence", commits=[s.head[:9]])
        record = s.change(post)["comments"][-1]
        self.assertEqual(record["commits"], [s.head])
        self.assertEqual(record["rule_id"], "G6")
        self.assertIn("diff --git", s.details({"commit": s.head})["diff"])
        self.assertEqual(json.loads(comments.read_text())[0], previous)
        with self.assertRaises(ValueError):
            s.change(post)
        with self.assertRaises(ValueError):
            s.change({**post, "etag": record["etag"], "commits": ["not-a-hash"]})
        s.change(dict(action="review", checked=True, path="demo/SKILL.md", version=s.version))
        self.assertEqual(s.state()["reviewed"], ["demo/SKILL.md"])
        report.write_text('{"findings":[]}')
        self.path.write_text("Inserted\nFirst\nTarget\n")
        refreshed = w.load("three")
        self.assertEqual(refreshed.state()["reviewed"], [])
        self.assertEqual(refreshed.state()["comments"][-1]["line"], 3)
        self.assertEqual(refreshed.findings, [])
        with self.assertRaises(ValueError):
            refreshed.change({**post, "etag": record["etag"]})

    def test_snapshot_distinguishes_a_scan_without_a_revision_from_no_scan(self):
        report = self.root / "scan.json"
        report.write_text(json.dumps({"findings": []}))
        for options, supplied in (([], False), (["--advisories", str(report)], True)):
            with self.subTest(supplied=supplied):
                snapshot = self.workspace(*options).request("/snapshot", {}, None)
                self.assertIsNone(snapshot["scanHead"])
                self.assertEqual(snapshot["hasScan"], supplied)

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_resolution_history_in_viewer(self):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from playwright.sync_api import sync_playwright, expect
        from skill_ci.review import Handler

        comments = self.root / "comments.json"
        comments.write_text(json.dumps([dict(id="old", path="demo/SKILL.md", body="Explain the change",
                                             sr7_line=2, sr7_text="Target", status="resolved")]))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        server.workspace = self.workspace("--comments", str(comments))
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(locale="en-US", timezone_id="UTC")
        page.goto(f"http://127.0.0.1:{server.server_port}/?view=chat")
        history = page.get_by_text("Resolution history", exact=True)
        edit = page.get_by_role("button", name="Edit or reply")
        expect(edit).to_be_visible()
        expect(history).to_have_count(0)
        for status in ("open", "resolved"):
            edit.click()
            page.locator("select[name=status]").select_option(status)
            page.get_by_role("button", name="Save").click()
            expect(page.locator("dialog")).not_to_be_visible()
        page.reload()
        history.click()
        events = json.loads(comments.read_text())[0]["status_history"]
        times = page.locator(".thread time")
        expect(times).to_have_count(2)
        for i, label in enumerate(("Reopened", "Resolved")):
            expect(times.nth(i)).to_have_attribute("datetime", events[i]["at"])
            expect(times.nth(i)).to_contain_text(events[i]["at"][:4])
            expect(page.locator(".thread li").nth(i)).to_contain_text(label)
        page.get_by_role("button", name="Files").first.click()
        page.get_by_role("button", name="Preview").click()
        history.click()
        expect(page.locator(".preview-note time")).to_have_count(2)

    def test_resolution_history_survives_edits_and_rejects_stale_writes(self):
        comments = self.root / "comments.json"
        comments.write_text(json.dumps([dict(id="old", path="demo/SKILL.md", body="Legacy", extra=42)]))
        w = self.workspace("--comments", str(comments))
        session = w.sessions[w.initial]
        old, = session.snapshot()["comments"]

        def edit(row, status):
            return session.change(dict(action="comment", id="old", body="Edited", status=status,
                                       etag=row["etag"], version=session.version, status_history=[]))["comments"][0]

        opened = edit(old, "open")
        self.assertNotIn("status_history", opened)
        closed = edit(opened, "resolved")
        edited = edit(closed, "resolved")
        reopened = edit(edited, "open")
        with self.assertRaises(ValueError):
            edit(edited, "resolved")
        saved, = json.loads(comments.read_text())
        self.assertEqual(saved["extra"], 42)
        self.assertEqual(saved["status_history"], [
            {"status": "resolved", "at": closed["updated"]},
            {"status": "open", "at": reopened["updated"]},
        ])

    def test_resolution_history_on_exception_and_undo_decision(self):
        report = self.root / "scan.json"
        issue = dict(id="advice", rule_id="G6", path="demo/SKILL.md", line=2,
                     recommendation={"summary": "Clarify", "after": "New"})
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--advisories", str(report))
        state = w.request("/snapshot", {}, None)
        for action, fields in [
            ("decision", dict(choice="accept")),
            ("comment", dict(body="", status="exception")),
            ("comment", dict(body="", status="keep-exception")),
            ("comment", dict(body="", status="exception")),
            ("comment", dict(body="", status="open")),
            ("decision", dict(choice="clear")),
        ]:
            row = next(iter(state["comments"]), {})
            state = w.request("/change", {}, dict(action=action, id="advice", etag=row.get("etag"),
                                                 version=state["version"], **fields))
        saved, = w.request("/reload", {}, {})["comments"]
        self.assertEqual([event["status"] for event in saved["status_history"]], ["resolved", "open"])
        self.assertNotIn("decision", saved)

    def test_undo_decision_preserves_resolution_without_a_comment(self):
        report = self.root / "scan.json"
        issue = dict(id="advice", rule_id="G6", path="demo/SKILL.md", line=2,
                     recommendation={"summary": "Clarify", "after": "New"})
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--advisories", str(report))

        def save(state, action, **fields):
            row = next(iter(state["comments"]), {})
            return w.request("/change", {}, dict(action=action, id="advice",
                             etag=row.get("etag"), version=state["version"], **fields))

        for status in ("resolved", "exception"):
            with self.subTest(status=status):
                state = w.request("/reload", {}, {})
                accepted = save(state, "decision", choice="accept", edited_text="Edited")
                resolved = save(accepted, "comment", body="", status=status)
                save(resolved, "decision", choice="clear")
                saved = w.request("/reload", {}, {})
                self.assertEqual(saved["exceptions"], resolved["exceptions"])
                self.assertEqual(saved["findings"], resolved["findings"])
                row, = saved["comments"]
                self.assertEqual(row["status"], "resolved")
                self.assertNotIn("decision", row)
                reopened = save(saved, "comment", body="", status="open")
                self.assertEqual(reopened["comments"][0]["status"], "open")
                self.assertEqual(reopened["findings"][0]["id"], "advice")

    def test_resolved_exception_tracks_only_target_source_and_direct_callers(self):
        caller = self.path.parent / "caller.md"
        caller.write_text("Use [demo](SKILL.md).")
        report = self.root / "scan.json"
        issue = dict(id="advice", rule_id="G6", path="demo/SKILL.md", line=2, sr7_text="Target")
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--advisories", str(report))
        def reload():
            return w.request("/reload", {}, {})
        def save(state, status):
            row = next(iter(state["comments"]), {})
            return w.request("/change", {}, dict(action="comment", id="advice", body="Intentional",
                             status=status, etag=row.get("etag"), version=state["version"]))
        resolved = save(reload(), "resolved")
        self.assertEqual(len(resolved["findings"]), 1)
        self.assertEqual(len(w.request("/snapshot", {"profile": "one"}, None)["findings"]), 1)
        done = save(resolved, "exception")
        self.assertEqual(w.request("/snapshot", {"profile": "one"}, None)["findings"], [])
        self.assertEqual(done["findings"], [])
        self.assertEqual(done["exceptions"][0]["id"], issue["id"])
        self.assertEqual(set(done["comments"][0]["exception"]), {"demo/SKILL.md", "demo/caller.md"})
        self.assertEqual(w.request("/candidate", {"id": "advice"}, None)["stage"], "exception")
        unrelated = self.path.parent / "other.md"
        unrelated.write_text("A general observation.")
        self.git("add", "skills")
        self.git("commit", "-qm", "Other files")
        self.assertEqual(reload()["findings"], [])
        self.assertEqual(w.request("/reload", {"profile": "one"}, {})["findings"], [])
        for text in ("Supply the context for [demo](SKILL.md).", "No longer a caller."):
            caller.write_text(text)
            changed = reload()
            self.assertEqual(changed["findings"][0]["changed_sources"], ["demo/caller.md"])
            self.assertEqual(changed["exceptions"], [])
            self.assertEqual(w.request("/candidate", {"id": "advice"}, None)["stage"], "manual")
            self.assertTrue(save(changed, "keep-exception")["findings"])
        caller.write_text("Use [demo](SKILL.md).")
        unrelated.write_text("Use $demo.")
        self.assertEqual(reload()["findings"][0]["changed_sources"], ["demo/other.md"])
        unrelated.unlink()
        self.path.write_text("New context\nTarget\n")
        self.assertEqual(reload()["findings"][0]["changed_sources"], [issue["path"]])
        self.assertFalse(save(reload(), "exception")["findings"])
        self.path.write_text("No target here.")
        with self.assertRaisesRegex(ValueError, "current Markdown"):
            save(reload(), "exception")
        self.assertTrue(save(reload(), "open")["findings"])
        self.assertNotIn("exception", reload()["comments"][0])

    def navigation_page(self, comments, scan):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from playwright.sync_api import sync_playwright
        from skill_ci.review import Handler

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        server.workspace = self.workspace("--comments", str(comments), "--advisories", str(scan))
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/?file=demo/SKILL.md")
        return page

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_open_comment_navigation_preserves_id_types(self):
        from playwright.sync_api import expect

        comments = self.root / "comments.json"
        scan = self.root / "scan.json"
        line = dict(path="demo/SKILL.md", sr7_line=2, sr7_text="Target")
        comments.write_text(json.dumps([
            dict(line, id=12, rule_id="G6", body="Numeric question"),
            dict(line, id="12", body="Text answer", status="resolved"),
            dict(line, id="120", body="Text question"),
            dict(line, id=120, body="Numeric answer", status="resolved"),
            dict(line, id="0", body="Zero answer", status="resolved"),
            dict(line, id=0, body="Zero question"),
        ]))
        scan.write_text(json.dumps({"findings": [dict(line, id=12, rule_id="G6", line=2)]}))
        page = self.navigation_page(comments, scan)
        page.get_by_role("button", name="Discussions").click()
        current = page.locator(".thread:focus")
        page.keyboard.press("[")
        expect(current).to_contain_text("Numeric question")
        page.keyboard.press("[")
        expect(current).to_contain_text("Text question")
        results = page.locator("#list button")
        results.nth(4).click()
        expect(current).to_contain_text("Text answer")
        results.nth(5).click()
        expect(current).to_contain_text("Numeric question")
        page.get_by_label("Search", exact=True).fill("question")
        expect(page.locator(".thread:visible")).to_have_count(3)
        results.nth(1).click()
        expect(current).to_contain_text("Text question")
        page.keyboard.press("]")
        expect(current).to_contain_text("Numeric question")
        page.get_by_role("navigation").get_by_role("button", name="Files").click()
        for body in ("Numeric question", "Text question", "Zero question", "Numeric question"):
            page.keyboard.press("]")
            expect(current).to_contain_text(body)

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_open_comment_navigation_after_advisory_moves_files(self):
        from playwright.sync_api import expect

        self.path.with_name("other.md").write_text("Other")
        comments = self.root / "comments.json"
        scan = self.root / "scan.json"
        comments.write_text(json.dumps([
            dict(id="moved", rule_id="G7", path="demo/SKILL.md", body="Moved question",
                 sr7_line=1, sr7_text="First", status="open"),
            dict(id="outside", rule_id="G7", path="demo/SKILL.md", body="Outside question",
                 sr7_line=1, sr7_text="First", status="open"),
        ]))
        scan.write_text(json.dumps({"findings": [
            dict(id="moved", rule_id="G7", path="demo/other.md", line=1, sr7_text="Other"),
            dict(id="outside", rule_id="G7", path="demo/gone.md", line=1, sr7_text="Gone"),
        ]}))
        page = self.navigation_page(comments, scan)
        page.get_by_role("button", name="Next open comment").wait_for()
        page.keyboard.press("]")
        expect(page.locator(".thread:focus")).to_contain_text("Moved question")
        expect(page.locator("#toolbar")).to_contain_text("demo/other.md")
        page.get_by_role("button", name="Close panel").click()
        search = page.get_by_label("Search", exact=True)
        search.fill("SKILL.md")
        page.get_by_role("button", name="Next open comment").click()
        expect(page.get_by_role("status")).to_contain_text("No open comments")
        search.fill("other.md")
        page.get_by_role("button", name="Next open comment").click()
        expect(page.locator(".thread:focus")).to_contain_text("Moved question")
        page.get_by_role("button", name="Discussions").click()
        search.fill("gone.md")
        page.get_by_role("button", name="Next open comment").click()
        expect(page.locator(".thread:focus")).to_contain_text("Outside question")
        expect(page.locator(".thread:focus")).to_contain_text("demo/gone.md")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_open_comment_navigation(self):
        from playwright.sync_api import expect

        self.path.with_name("notes.md").write_text("Other file")
        comments = self.root / "comments.json"
        line = dict(path="demo/SKILL.md", sr7_line=2, sr7_text="Target")
        scan = self.root / "scan.json"
        scan.write_text(json.dumps({"findings": [dict(line, id="changed", rule_id="G6", line=2)]}))
        comments.write_text(json.dumps([
            dict(line, id="legacy", body="First question"),
            dict(line, id="closed", body="Already fixed", status="resolved"),
            dict(line, id="second", body="Second question", status="open"),
            dict(line, id="changed", rule_id="G6", body="Exception", sr7_text="Old target",
                 status="resolved", exception={line["path"]: "before"}),
            dict(path="demo/notes.md", id="file", body="Whole file"),
            dict(path="demo/notes.md", id="old", sr7_line=1, sr7_text="Removed", body="Old note"),
            dict(path="demo/gone.md", id="missing", body="Missing file"),
        ]))
        page = self.navigation_page(comments, scan)
        current = page.locator(".thread:focus")
        forward = page.get_by_role("button", name="Next open comment")
        forward.click()
        expect(current).to_contain_text("First question")
        page.keyboard.press("]")
        expect(current).to_contain_text("Second question")
        forward.click()
        expect(current).to_contain_text("Needs review")
        forward.click()
        expect(current).to_contain_text("Whole file")
        page.keyboard.press("]")
        expect(current).to_contain_text("Original line changed")
        page.keyboard.press("]")
        expect(current).to_contain_text("First question")
        page.keyboard.press("[")
        expect(current).to_contain_text("Old note")
        page.get_by_role("button", name="Discussions").click()
        forward.click()
        expect(current).to_contain_text("Missing file")
        page.get_by_role("button", name="Previous open comment").click()
        expect(current).to_contain_text("First question")
        search = page.get_by_label("Search", exact=True)
        search.press("]")
        expect(search).to_have_value("]")
        search.fill("Already fixed")
        forward.click()
        expect(page.get_by_role("status")).to_contain_text("No open comments")

    def test_comment_status_preserves_discussion_and_rejects_stale_changes(self):
        comments = self.root / "comments.json"
        original = dict(id="legacy", path="demo/SKILL.md", body=" Question ", reply="Answer",
                        commits=["1234567"], decision={"choice": "decline"}, sr7_line=2, sr7_text="Target")
        comments.write_text(json.dumps([original]))
        w = self.workspace("--comments", str(comments))
        state = w.request("/snapshot", {}, None)
        request = dict(action="status", id="legacy", status="resolved",
                       version=state["version"], etag=state["comments"][0]["etag"])
        for invalid in (dict(version="old"), dict(status="exception"), dict(etag=None)):
            with self.assertRaises(ValueError):
                w.request("/change", {}, request | invalid)
        w.request("/change", {}, request)
        with self.assertRaisesRegex(ValueError, "Another reviewer"):
            w.request("/change", {}, request | dict(status="open"))
        saved, = json.loads(comments.read_text())
        updated = saved.pop("updated")
        self.assertTrue(updated)
        self.assertEqual(saved.pop("status_history"), [{"status": "resolved", "at": updated}])
        self.assertEqual(saved, dict(original, status="resolved"))

    def test_comment_status_reopens_exception_without_suppressing_warning(self):
        report = self.root / "scan.json"
        issue = dict(id="advice", rule_id="G6", path="demo/SKILL.md", line=2, sr7_text="Target")
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--advisories", str(report))
        state = w.request("/snapshot", {}, None)
        saved = w.request("/change", {}, dict(action="comment", id="advice", body="Keep it",
                                              status="exception", version=state["version"]))
        self.assertFalse(saved["findings"])
        reopened = w.request("/change", {}, dict(action="status", id="advice", status="open",
                             version=saved["version"], etag=saved["comments"][0]["etag"]))
        self.assertNotIn("exception", reopened["comments"][0])
        self.assertEqual(reopened["findings"][0]["id"], "advice")
        self.assertEqual([e["status"] for e in reopened["comments"][0]["status_history"]], ["resolved", "open"])
        resolved = w.request("/change", {}, dict(action="status", id="advice", status="resolved",
                             version=reopened["version"], etag=reopened["comments"][0]["etag"]))
        self.assertEqual(resolved["findings"], reopened["findings"])

    def viewer_page(self, *options):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from playwright.sync_api import sync_playwright
        from skill_ci.review import Handler

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        server.workspace = self.workspace(*options)
        worker = Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        return page

    def test_typed_id_with_commits_survives_snapshot_and_save(self):
        comments = self.root / "comments.json"
        numeric = dict(path="demo/SKILL.md", id=0, body="Numeric", commits=[self.git("rev-parse", "HEAD")])
        other = dict(path=numeric["path"], id="0", body="Text")
        comments.write_text(json.dumps([numeric, other]))
        workspace = self.workspace("--comments", str(comments))
        snapshot = workspace.request("/snapshot", {}, None)
        self.assertEqual(snapshot["candidates"], [])
        action = dict(action="status", id=0, status="resolved", version=snapshot["version"])
        with self.assertRaisesRegex(ValueError, "Another reviewer"):
            workspace.request("/change", {}, dict(action, etag=snapshot["comments"][1]["etag"]))
        result = workspace.request("/change", {}, dict(action, etag=snapshot["comments"][0]["etag"]))
        self.assertEqual(result["candidates"], [])
        saved, neighbor = json.loads(comments.read_text())
        self.assertEqual(neighbor, other)
        self.assertEqual(saved["commits"], numeric["commits"])
        self.assertEqual(saved["status"], "resolved")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_typed_id_actions(self):
        from playwright.sync_api import expect

        comments = self.root / "comments.json"
        line = dict(path="demo/SKILL.md", sr7_line=2, sr7_text="Target")
        other = dict(line, id="12", body="Text")
        comments.write_text(json.dumps([dict(line, id=12, body="Numeric"), other]))
        page = self.viewer_page("--comments", str(comments))
        page.get_by_role("button", name="Discussions").click()
        numeric = page.locator(".thread").filter(has_text="Numeric")
        expect(numeric.get_by_role("button", name="Lint candidate")).to_have_count(0)
        expect(page.get_by_role("button", name="Lint candidate", exact=True)).to_have_count(1)
        numeric.get_by_role("button", name="Resolve", exact=True).click()
        expect(page.get_by_role("status")).to_have_text("Discussion resolved")
        saved, neighbor = json.loads(comments.read_text())
        self.assertEqual(neighbor, other)
        self.assertEqual(saved["status"], "resolved")
        numeric.get_by_role("button", name="Reopen").click()
        expect(page.get_by_role("status")).to_have_text("Discussion reopened")
        numeric.get_by_role("button", name="Edit or reply").click()
        expect(page.locator("textarea[name=body]")).to_have_value("Numeric")
        page.locator("textarea[name=reply]").fill("Updated")
        page.get_by_role("button", name="Save").click()
        expect(numeric).to_contain_text("Updated")
        saved, neighbor = json.loads(comments.read_text())
        self.assertEqual(neighbor, other)
        self.assertEqual((saved["id"], saved["reply"]), (12, "Updated"))
        self.assertEqual([e["status"] for e in saved["status_history"]], ["resolved", "open"])
        page.locator("aside").get_by_label("Comment status").select_option("open")
        page.get_by_role("button", name="Next open comment").click()
        expect(page.locator(".thread:focus")).to_contain_text("Text")
        page.keyboard.press("]")
        expect(numeric).to_be_focused()

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_typed_id_marker_and_reload(self):
        from playwright.sync_api import expect

        comments = self.root / "comments.json"
        comments.write_text("[]")
        report = self.root / "scan.json"
        issue = dict(path="demo/SKILL.md", rule_id="G6")
        report.write_text(json.dumps({"findings": [
            dict(issue, id=0, line=2, sr7_text="Target", message="Numeric warning"),
            dict(issue, id="0", rule_id="G7", line=1, sr7_text="First", message="Text warning"),
        ]}))
        page = self.viewer_page("--comments", str(comments), "--advisories", str(report))
        panel = page.locator("#panel")
        page.get_by_role("button", name="G6 · Review advisory").click()
        expect(panel).to_contain_text("Numeric warning")
        page.reload()
        expect(panel).to_contain_text("Numeric warning")
        panel.get_by_role("button", name="Comment", exact=True).click()
        page.locator("textarea[name=body]").fill("Check zero")
        page.get_by_role("button", name="Save").click()
        expect(panel).to_contain_text("Check zero")
        panel.get_by_role("button", name="Resolve", exact=True).click()
        expect(panel.get_by_role("button", name="Reopen")).to_be_visible()
        saved, = json.loads(comments.read_text())
        self.assertEqual((saved["id"], saved["status"]), (0, "resolved"))
        page.goto(page.url.split("?")[0] + "?file=demo/SKILL.md&advisory=0")
        expect(panel).to_contain_text("Text warning")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_comment_status_reload_shared_line(self):
        from playwright.sync_api import expect
        from skill_ci.children import stopping_signals

        comments = self.root / "comments.json"
        report = self.root / "scan.json"
        line = dict(path="demo/SKILL.md", sr7_line=2, sr7_text="Target")
        comments.write_text(json.dumps([
            dict(line, id="legacy", body="Active"),
            dict(line, id="follow", rule_id="G6", body="Follow", status="resolved"),
        ]))
        first = dict(line, id="first", rule_id="G5", message="First warning")
        second = dict(line, id="follow", rule_id="G6", message="Second warning")
        report.write_text(json.dumps({"findings": [first, second]}))
        page = self.viewer_page("--comments", str(comments), "--advisories", str(report))
        status = page.locator("aside").get_by_label("Comment status")
        status.select_option("open")
        panel = page.locator("#panel")
        page.locator("button.ln.has").click()
        expect(panel).to_contain_text("Active")
        page.reload()
        expect(panel.locator(".thread")).to_have_count(1)
        expect(panel).to_contain_text("Active")
        expect(panel.locator("option:checked")).to_have_text("Open (1)")
        expect(panel.get_by_role("button", name="Resolve", exact=True)).to_be_visible()
        page.get_by_role("button", name="Close panel").click()
        page.get_by_role("button", name="G6 · Review advisory").click()
        expect(panel).to_contain_text("Follow")
        page.reload()
        expect(status).to_have_value("open")
        expect(panel.get_by_role("button", name="Reopen")).to_be_visible()
        expect(panel).not_to_contain_text("Active")
        report.write_text(json.dumps({"findings": [first, dict(second, sr7_line=1, sr7_text="First")]}))
        with stopping_signals():
            page.get_by_role("button", name="Rebuild comparison and reload files").click()
            expect(panel).to_contain_text("Line 1")
        expect(panel).to_contain_text("Follow")
        expect(panel).not_to_contain_text("First warning")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_comment_status_filter_moved_advisory(self):
        from playwright.sync_api import expect

        self.path.write_text("# Demo\n\nFirst\n\nOther\n\nNow\n")
        comments = self.root / "comments.json"
        report = self.root / "scan.json"
        old = dict(path="demo/SKILL.md", rule_id="G6", sr7_line=5, sr7_text="Other", status="resolved")
        comments.write_text(json.dumps([dict(old, id=key, body=key) for key in ("Follow", "Stale", "Outside")]))
        current = dict(path=old["path"], rule_id="G6", line=7, sr7_text="Now", message="Check this")
        report.write_text(json.dumps({"findings": [
            dict(current, id="Follow"), dict(current, id="Stale", sr7_text="Gone"),
            dict(current, id="Outside", path="other/SKILL.md"),
        ]}))
        page = self.viewer_page("--comments", str(comments), "--advisories", str(report))
        marker = page.locator("button.ln.has")
        expect(marker).to_have_text(["7"])
        page.locator("aside").get_by_label("Comment status").select_option("resolved")
        expect(marker).to_have_text(["7"])
        expect(page.locator("#actions")).to_contain_text("Comments 2")
        marker.click()
        expect(page.locator("#panel option:checked")).to_have_text("Resolved (1)")
        expect(page.locator("#panel .thread")).to_contain_text("Follow")
        page.get_by_role("button", name="Close panel").click()
        page.get_by_role("button", name="Preview").click()
        expect(page.locator(".preview-note")).to_have_count(2)
        expect(page.locator(".file-notes")).to_contain_text("Stale")
        note = page.locator(".preview-note").filter(has_text="Follow")
        expect(note).to_contain_text("Line 7")
        note.get_by_role("button", name="Reopen").click()
        expect(note).to_have_count(0)
        saved = json.loads(comments.read_text())[0]
        self.assertEqual((saved["status"], saved["sr7_line"], saved["sr7_text"]), ("open", 5, "Other"))

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "browser test requires Playwright and Chromium")
    def test_comment_status_filter_in_viewer(self):
        from playwright.sync_api import expect

        comments = self.root / "comments.json"
        line = dict(path="demo/SKILL.md", sr7_line=2, sr7_text="Target")
        comments.write_text(json.dumps([
            dict(line, id="legacy", body="Still open", reply="Acknowledged"),
            dict(line, id="closed", body="Fixed", status="resolved"),
            dict(path=line["path"], id="file", body="File note", status="resolved"),
        ]))
        page = self.viewer_page("--comments", str(comments))
        status = page.locator("aside").get_by_label("Comment status")
        marker = page.locator("button.ln.has")
        expect(marker).to_have_count(1)
        open_color = marker.evaluate("el => getComputedStyle(el).backgroundColor")
        status.select_option("resolved")
        self.assertNotEqual(marker.evaluate("el => getComputedStyle(el).backgroundColor"), open_color)
        marker.click()
        expect(page.locator("#panel .thread")).to_have_count(1)
        expect(page.locator("#panel .thread")).to_contain_text("Fixed")
        page.get_by_role("button", name="Close panel").click()
        page.get_by_role("button", name="Preview").click()
        expect(page.locator(".preview-note")).to_have_count(2)
        expect(page.locator(".file-notes")).to_contain_text("File note")
        status.select_option("open")
        expect(page.locator(".preview-note")).to_have_count(1)
        expect(page.locator(".preview-note")).to_contain_text("Still open")
        page.get_by_role("button", name="Discussions").click()
        page.reload()
        expect(status).to_have_value("open")
        expect(page.locator(".thread:visible")).to_have_count(1)
        page.get_by_role("button", name="Edit or reply").click()
        page.locator("select[name=status]").select_option("resolved")
        page.get_by_role("button", name="Save").click()
        expect(page.locator(".thread:visible")).to_have_count(0)
        status.select_option("all")
        expect(page.locator(".thread:visible")).to_have_count(3)

        status.select_option("resolved")
        page.locator(".thread:visible").filter(has_text="Still open").get_by_role("button", name="Reopen").click()
        expect(page.locator(".thread:visible")).to_have_count(2)
        expect(status.locator("option:checked")).to_have_text("Resolved (2)")
        page.locator("nav").get_by_role("button", name="Files").click()
        status.select_option("open")
        page.get_by_role("button", name="Preview").click()
        page.locator(".preview-note").get_by_role("button", name="Resolve", exact=True).click()
        expect(status.locator("option:checked")).to_have_text("Open (0)")
        expect(page.locator(".preview-note")).to_have_count(0)
        expect(page.locator("dialog")).not_to_be_visible()
        page.reload()
        status.select_option("resolved")
        expect(page.locator(".preview-note")).to_have_count(3)
        note = page.locator(".preview-note").filter(has_text="Still open")
        expect(note).to_contain_text("Acknowledged")
        note.get_by_text("Resolution history").click()
        expect(note.locator("li")).to_contain_text(["Resolved", "Reopened", "Resolved"])
        expect(note.locator("time")).to_have_count(3)

    def test_preview_exposes_target_line_ranges_without_findings(self):
        self.path.write_bytes(b"---\r\nname: demo\r\n---\r\n# Hi\r\n\r\nFirst\r\nsecond\r\n\r\n- Item\r\n")
        s = self.workspace().sessions["three"]
        html = s.details({"path": "demo/SKILL.md"})["html"]
        for expected in ("1 3", "4 4", "6 7", "9 9"):
            self.assertIn(f'data-lines="{expected}"', html[2])
        self.assertNotIn("data-lines=", html[1])
        self.assertNotIn("data-lines=", html[0])

    def test_advisory_moves_with_source_and_preserves_the_original_discussion(self):
        report = self.root / "scan.json"
        issue = dict(id="lint", rule_id="G6", path="demo/SKILL.md", line=2, sr7_text="Target",
                     message="Check this", recommendation={"summary": "Change this", "after": "New"})
        report.write_text(json.dumps({"findings": [issue]}))
        self.path.write_text("---\nname: demo\n---\nFirst\n\nTarget\n")
        w = self.workspace("--advisories", str(report))
        s = w.sessions["three"]
        self.assertEqual(s.findings[0]["line"], 6)
        html = s.details({"path": issue["path"]})["html"]
        self.assertIn('data-lines="6 6"', html[2])
        self.assertNotIn('data-lines=', html[0])
        saved = s.change(dict(action="comment", id="lint", version=s.version, body="Keep my note",
                              reply="Reply", commits=[s.head]))["comments"][0]
        request = dict(action="decision", id="lint", version=s.version, choice="accept", etag=saved["etag"])
        accepted = s.change(request)["comments"][0]
        for key in ("body", "reply", "commits", "created", "status"):
            self.assertEqual(accepted[key], saved[key])
        self.assertEqual(accepted["decision"]["recommendation"], issue["recommendation"])
        with self.assertRaisesRegex(ValueError, "Another reviewer"):
            s.change(request)
        issue["recommendation"]["after"] = "Other"
        report.write_text(json.dumps({"findings": [issue]}))
        new = w.load("three")
        with self.assertRaisesRegex(ValueError, "Snapshot changed"):
            new.change({**request, "etag": accepted["etag"]})
        self.assertEqual(new.state()["comments"][0]["decision"]["recommendation"]["after"], "New")
        self.path.write_text("First\nDifferent\nTarget\nTarget\n")
        changed = w.load("three")
        self.assertTrue(changed.findings[0]["stale"])
        self.assertIsNone(changed.findings[0]["line"])
        with self.assertRaisesRegex(ValueError, "source changed"):
            changed.change({**request, "version": changed.version, "etag": accepted["etag"]})

    def test_accept_edited_text_keeps_original_proposal_and_discussion(self):
        report = self.root / "scan.json"
        proposal = {"summary": "Clarify", "after": "Read the guide.\nKeep this line."}
        issue = dict(id="lint", rule_id="A3", path="demo/SKILL.md", line=2, sr7_text="Target",
                     recommendation=proposal)
        report.write_text(json.dumps({"findings": [issue]}))
        w = self.workspace("--advisories", str(report))
        s = w.sessions["three"]
        args = dict(version=s.version, id="lint")
        prior = s.change(dict(args, action="comment", body="My note", reply="Why", commits=[s.head]))["comments"][0]
        request = dict(args, action="decision", etag=prior["etag"], choice="accept")
        for invalid in (None, 32, "   "):
            with self.assertRaisesRegex(ValueError, "replacement"):
                s.change(dict(request, edited_text=invalid))
        with self.assertRaisesRegex(ValueError, "replacement"):
            s.change(dict(request, choice="decline", edited_text="Something else"))
        edit = "Check the guide.\nKeep this line."
        s.change(dict(request, edited_text=edit))
        saved = w.load("three").state()["comments"][0]
        self.assertEqual(saved["decision"]["choice"], "accept")
        self.assertEqual(saved["decision"]["edited_text"], edit)
        self.assertEqual(saved["decision"]["recommendation"], proposal)
        for key in ("body", "reply", "status", "commits"):
            self.assertEqual(saved[key], prior[key])
        with self.assertRaisesRegex(ValueError, "Another reviewer"):
            s.change(request)
        reset = s.change(dict(request, etag=saved["etag"], edited_text=proposal["after"]))["comments"][0]
        self.assertNotIn("edited_text", reset["decision"])
        self.assertEqual(self.path.read_text(), "First\nTarget\n")

    def test_decision_without_typing_can_be_undone_or_kept_with_a_comment(self):
        report = self.root / "scan.json"
        issue = dict(id="lint", rule_id="A3", path="demo/SKILL.md", line=2, recommendation={"summary": "Keep"})
        report.write_text(json.dumps({"findings": [issue]}))
        s = self.workspace("--advisories", str(report)).sessions["three"]
        request = dict(action="decision", id="lint", version=s.version, choice="decline")
        with self.assertRaisesRegex(ValueError, "replacement"):
            s.change(dict(request, choice="accept", edited_text="No proposed text"))
        decision = s.change(request)["comments"][0]
        self.assertEqual(decision["decision"]["choice"], "decline")
        self.assertEqual(decision["status"], "open")
        self.assertEqual(s.change(dict(request, choice="clear", etag=decision["etag"]))["comments"], [])
        decision = s.change(request)["comments"][0]
        edited = s.change(dict(request, action="comment", etag=decision["etag"], body="Reason"))["comments"][0]
        self.assertEqual(edited["decision"], decision["decision"])
        kept = s.change(dict(request, choice="clear", etag=edited["etag"]))["comments"][0]
        self.assertNotIn("decision", kept)
        self.assertEqual(kept["body"], "Reason")
        self.assertEqual(self.path.read_text(), "First\nTarget\n")

    def test_candidate_approval_uses_commits_and_never_enables_line_warnings(self):
        report = self.root / "scan.json"
        issue = dict(id="edit-1", rule_id="A3", path="demo/SKILL.md", line=2, sr7_text="Target",
                     recommendation={"summary": "Change", "before": "Target", "after": "Proposed"})
        report.write_text(json.dumps(dict(findings=[issue], head=self.git("rev-parse", "HEAD"))))
        w = self.local(self.root, "--advisories", str(report))
        s = w.sessions["three"]
        args = dict(id="edit-1", version=s.version)
        item = s.change(dict(args, action="comment", body="One adjustment", reply="Use the owner's term"))["comments"][0]
        s.change(dict(args, action="decision", etag=item["etag"], choice="accept", edited_text="My edit"))
        self.path.write_text("First\nMy edit\n")
        report.write_text(json.dumps({"rules": {"A3": "Check the handoff."}}))

        def run(*options, status=0):
            out = skill_ci("review", "--advisories", str(report), *options, cwd=self.path.parent, env=dict(os.environ))
            self.assertEqual(out.returncode, status, out.stderr)
            return out.stdout

        run("--adopt", "edit-1", status=2)
        self.git("commit", "-qam", "Implement edited wording")
        sha = self.git("rev-parse", "HEAD")
        candidate = json.loads(run("--candidates", "edit-1", "--json"))
        self.assertEqual(candidate["stage"], "verify")
        self.assertEqual(candidate["evidence"][0]["commit"], sha)
        self.assertIn("+My edit", candidate["evidence"][0]["diff"])
        self.assertEqual(candidate["decision"]["edited_text"], "My edit")
        self.assertEqual(candidate["proposal"]["after"], "Proposed")
        self.assertEqual(candidate["reply"], "Use the owner's term")
        self.assertEqual(candidate["comment"], "One adjustment")
        run("--adopt", "edit-1", status=2)
        s = w.load("three")
        item = s.state()["comments"][0]
        s.change(dict(action="comment", version=s.version, id=item["id"], etag=item["etag"],
                      body=item["body"], reply=item["reply"], commits=[sha]))
        before = s.comment_file.read_bytes()
        self.assertIn("VERIFIED (1)", run("--candidates", "A3"))
        self.assertIn("design", run("--candidates"))
        run("--approve", "edit-1", status=2)
        report.write_text(json.dumps(dict(lessons={"edit-1": dict(commit=sha, rule=RULE)})))
        self.assertIn(RULE["implementation"], run("--candidates", "edit-1"))
        self.assertIn("eligible", run("--candidates"))
        run("--adopt", "edit-1")
        self.assertIn("0 advisories", run("--summary"))
        self.path.write_text("First\nAnother valid alternative\n")
        self.assertIn("0 advisories", run("--summary"))
        self.path.write_text("First\nTarget\n")
        self.assertIn("0 advisories", run("--summary"))
        self.assertIn("approved", run("--candidates", "edit-1"))
        self.assertIn("0 advisories", run("--state-dir", str(self.root / "isolated"), "--summary"))
        self.git("commit", "-qam", "Revert replacement")
        self.assertEqual(json.loads(run("--candidates", "edit-1", "--json"))["stage"], "revisit")
        run("--withdraw", "edit-1")
        self.assertIn("0 advisories", run("--summary"))
        self.assertEqual(s.comment_file.read_bytes(), before)

    def test_candidates_keep_exceptions_citations_and_wrong_file_commits_separate(self):
        self.path.write_text("First\nOther wording\n")
        self.git("commit", "-qam", "Different from the proposal")
        sha = self.git("rev-parse", "HEAD")
        other = self.root / "skills/demo/other.md"
        other.write_text("My edit\n")
        self.git("add", "skills")
        self.git("commit", "-qm", "Unrelated")
        comments = self.root / "comments.json"
        common = dict(path="demo/SKILL.md", body="Review", reply="See " + sha[:10], sr7_text="Target",
                      commits=[sha], status="resolved")
        decision = dict(choice="accept", recommendation={"after": "Other wording"}, edited_text="My edit")
        comments.write_text(json.dumps([
            dict(common, id="wrong", decision=decision),
            dict(common, id="declined", decision=dict(decision, choice="decline")),
            dict(common, id="unrelated", commits=[self.git("rev-parse", "HEAD")]),
            dict(common, id="cited", commits=[]),
            dict(common, id="superseded"),
        ]))
        report = self.root / "scan.json"
        report.write_text(json.dumps({"lessons": {"superseded": {"scope": "later", "rules": ["A3"]}}}))
        w = self.workspace("--comments", str(comments), "--advisories", str(report))
        def inspect(key):
            return w.request("/candidate", {"id": key}, None)
        self.assertEqual(inspect("wrong")["stage"], "manual")
        self.assertEqual(inspect("declined")["stage"], "exception")
        self.assertEqual(inspect("unrelated")["stage"], "manual")
        self.assertEqual(inspect("cited")["stage"], "verify")
        self.assertEqual(inspect("superseded")["stage"], "exception")
        self.assertIn("A3", inspect("superseded")["criteria"])
        self.assertNotIn("My edit", inspect("unrelated")["evidence"][0].get("diff", ""))

    def test_existing_line_watch_stays_active_until_withdrawn(self):
        from skill_ci.review.candidates import rule_file
        self.path.write_text("First\nReplacement\n")
        self.git("commit", "-qam", "Change")
        comments = self.root / "history.json"
        comments.write_text(json.dumps([dict(id="x", path="demo/SKILL.md", sr7_text="Target", body="Fix",
                                             reply="Done", commits=[self.git("rev-parse", "HEAD")])]))
        self.path.write_text("First\nTarget\n")
        w = self.workspace("--comments", str(comments))
        row, = w.request("/snapshot", {}, None)["candidates"]
        saved = rule_file(w.sessions["three"], "x")
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(dict(row["change"], status="adopted", message="Old warning")))
        state = w.request("/reload", {}, {})
        self.assertEqual(state["findings"][0]["message"], "Old warning")
        row, = state["candidates"]
        self.assertEqual(row["stage"], "adopted")
        cleared = w.request("/change", {}, dict(action="candidate", operation="withdraw", id="x",
                                                etag=row["etag"], version=state["version"]))
        self.assertEqual(cleared["findings"], [])

    def test_curated_hunk_checks_commit_and_invalidates_approval_on_revision(self):
        self.path.write_text("First\nNew line\nSecond line\n")
        self.git("commit", "-qam", "Rewrite instruction")
        sha = self.git("rev-parse", "HEAD")
        comments = self.root / "history.json"
        comments.write_text(json.dumps([dict(id="x", path="demo/SKILL.md", sr7_text="Target", body="Fix",
                                             reply="Done", commits=[sha])]))
        report = self.root / "advisories.json"
        def scan(commit, rule):
            report.write_text(json.dumps(dict(lessons={"x": dict(commit=commit, rule=rule)})))
        scan("0" * 40, RULE)
        w = self.workspace("--comments", str(comments), "--advisories", str(report))
        self.assertEqual(w.request("/snapshot", {}, None)["candidates"], [])
        scan(sha, RULE)
        state = w.request("/reload", {}, {})
        row, = state["candidates"]
        self.assertEqual(row["change"]["added"], "New line\nSecond line")
        w.request("/change", {}, dict(action="candidate", operation="adopt", id="x",
                                      etag=row["etag"], version=state["version"]))
        scan(sha, dict(RULE, exceptions="New exception"))
        changed, = w.request("/reload", {}, {})["candidates"]
        self.assertEqual(changed["stage"], "revisit")
        self.assertEqual(changed["saved_rule"]["rule"], RULE)

    def test_candidate_tab_refines_approves_rejects_and_withdraws_privately(self):
        self.path.write_text("First\nReplacement\n")
        self.git("commit", "-qam", "Apply the decision")
        comments = self.root / "history.json"
        old = dict(id="example", path="demo/SKILL.md", sr7_text="Target", body="Choose this", reply="Done")
        recorded = json.dumps([old, dict(old, id="linked", commits=[self.git("rev-parse", "HEAD")])])
        comments.write_text(recorded)
        self.path.write_text("First\nTarget\n")
        w = self.workspace("--comments", str(comments))
        state = w.request("/snapshot", {}, None)
        self.assertEqual([r["id"] for r in state["candidates"]], ["linked"])

        def apply(snapshot, operation, rule=None):
            row, = snapshot["candidates"]
            return w.request("/change", {}, dict(action="candidate", operation=operation, rule=rule,
                                                 id=row["id"], etag=row["etag"], version=snapshot["version"]))

        self.assertEqual(state["candidates"][0]["stage"], "design")
        with self.assertRaisesRegex(ValueError, "complete rule"):
            apply(state, "refine", {"title": "Partial"})
        with self.assertRaisesRegex(ValueError, "Proposed rule"):
            apply(state, "refine", dict(RULE, principle=" "))
        draft = apply(state, "refine", RULE)
        self.assertEqual(draft["findings"], [])
        with self.assertRaisesRegex(ValueError, "Candidate changed"):
            apply(state, "adopt")
        approved = apply(draft, "adopt")
        self.assertEqual(approved["candidates"][0]["stage"], "approved")
        self.assertEqual(approved["findings"], [])
        changed = apply(approved, "refine", dict(RULE, title="Better"))
        self.assertEqual(changed["candidates"][0]["saved_status"], "draft")
        self.assertEqual(w.request("/reload", {}, {})["candidates"][0]["rule"]["title"], "Better")
        withdrawn = apply(changed, "withdraw")
        self.assertEqual(withdrawn["findings"], [])
        withdrawn = apply(withdrawn, "refine", RULE)
        rejected = apply(withdrawn, "reject")
        self.assertEqual(rejected["candidates"][0]["stage"], "rejected")
        self.assertEqual(w.request("/reload", {}, {})["candidates"][0]["stage"], "rejected")
        with self.assertRaises(ValueError):
            apply(rejected, "adopt")
        restored = apply(rejected, "reopen")
        self.assertEqual(restored["candidates"][0]["stage"], "eligible")
        self.assertEqual(restored["candidates"][0]["rule"], RULE)
        self.git("commit", "-qam", "Change the target")
        with self.assertRaisesRegex(ValueError, "Target commit changed"):
            apply(restored, "adopt")
        self.assertEqual(comments.read_text(), recorded)

    def test_legacy_review_marks_and_comments(self):
        comments = self.root / "comments.json"
        comments.write_text("[]")
        (self.root / "reviewed.json").write_text('["demo/SKILL.md"]')
        for file, text in [("s/demo/SKILL.md", self.path.read_text()),
                           ("rows/demo/SKILL.md.json", '[[null,null,null],[null,null,"First"]]')]:
            path = self.root / "raw" / file
            path.parent.mkdir(parents=True)
            path.write_text(text)
        session = self.workspace("--comments", str(comments)).sessions["three"]
        self.assertEqual(session.state()["reviewed"], ["demo/SKILL.md"])
        data = dict(version=session.version, path="demo/SKILL.md", line=1, action="comment", body="Question")
        saved = session.change(data)["comments"][0]
        self.assertEqual(saved["row"], 1)
        self.assertEqual(saved["sr7_text"], "First")
        session.change({**data, "id": saved["id"], "etag": saved["etag"], "action": "delete"})
        self.assertEqual(json.loads(comments.read_text()), [])
