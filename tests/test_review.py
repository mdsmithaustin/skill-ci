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


class Comparison(unittest.TestCase):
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
        self.config.write_text(self.config.read_text().replace('ref = "before"', f'repo = "{remote}"\nref = "before"'))
        self.assertEqual(self.workspace("--repo", f"old={self.root}").sessions["three"].documents[0], docs)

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
