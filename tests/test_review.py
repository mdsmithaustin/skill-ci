import json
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
from support import ENVIRONMENT, ISOLATED_GIT


class Comparison(unittest.TestCase):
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
