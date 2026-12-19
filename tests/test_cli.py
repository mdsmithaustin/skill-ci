from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skill_ci import cli, suite
from skill_ci.checks import package
from support import ENVIRONMENT, INSTALLED_COMMAND, ISOLATED_GIT, PLANTED_EMAIL, REPOSITORY, FakeHarness, case, git, manifest, run_in_a_broken_cwd, skill_ci, write, write_skill


def lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return result.stdout.splitlines()


class FixtureContractTests(unittest.TestCase):
    def test_fixture_contract(self) -> None:
        result = skill_ci(
            "check",
            "--skills-dir",
            ".github/fixtures/skills",
            "--evals-dir",
            ".github/fixtures/evals",
            "--require-manifests",
            cwd=REPOSITORY,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(".github/fixtures/evals/example/shared-benchmark.json: no cases yet, readiness audit skipped", lines(result))
        self.assertIn("manifests checked: 1", lines(result))
        self.assertEqual(lines(result)[-1], "checks run: 4; failed: 0")

    def test_populated_contract(self) -> None:
        result = skill_ci(
            "check",
            "--skills-dir",
            ".github/fixtures/populated/skills",
            "--evals-dir",
            ".github/fixtures/populated/evals",
            "--require-populated-manifests",
            cwd=REPOSITORY,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skill manifests checked: 1; failed: 0", lines(result))
        self.assertIn("manifests checked: 1", lines(result))
        self.assertEqual(lines(result)[-1], "checks run: 5; failed: 0")
        self.assertNotIn("warning", result.stderr)


class ConsumerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="skill-ci-cli-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "consumer"
        self.root.mkdir()
        git("init", "-q", cwd=self.root)

    def skill_ci(self, *arguments: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        git("add", "-A", cwd=self.root)
        return skill_ci(*arguments, cwd=self.root, env=env)


class ManifestTests(ConsumerTestCase):
    def test_empty_inventory_is_optional_and_can_be_required(self) -> None:
        write_skill(self.root / "skills" / "example")
        optional = self.skill_ci("check")
        self.assertEqual(optional.returncode, 0, optional.stdout + optional.stderr)
        self.assertIn("manifests checked: 0", lines(optional))
        self.assertEqual(lines(optional)[-1], "checks run: 4; failed: 0")
        required = self.skill_ci("check", "--require-manifests")
        self.assertEqual(required.returncode, 1, required.stdout + required.stderr)
        self.assertIn("skill-ci: require-manifests is enabled, but no manifest files were checked", required.stderr)
        self.assertEqual(lines(required)[-1], "checks run: 4; failed: 1 (manifests)")

    def test_an_empty_scaffold_in_either_layout_is_validated_and_its_audit_skipped(self) -> None:
        write_skill(self.root / "skills" / "example")
        for external in (False, True):
            with self.subTest(external=external):
                relative = "evals/example/shared-benchmark.json" if external else "skills/example/evals/shared-benchmark.json"
                path = write(self.root / relative, manifest("example", ["skills/example/SKILL.md"] if external else ["SKILL.md"]))
                result = self.skill_ci("check", "--require-manifests", *(("--evals-dir", "evals") if external else ()))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("OK: example — 0 cases, 0 ablations", lines(result))
                self.assertIn(f"{relative}: no cases yet, readiness audit skipped", lines(result))
                self.assertIn("manifests checked: 1", lines(result))
                path.unlink()

    def test_audit_includes_the_empty_manifests_that_check_skips(self) -> None:
        write_skill(self.root / "skills" / "example")
        write(self.root / "evals/example/shared-benchmark.json", manifest("example", ["skills/example/SKILL.md"]))
        audited = self.skill_ci("audit", "--evals-dir", "evals")
        self.assertEqual(audited.returncode, 1, audited.stdout + audited.stderr)
        self.assertIn("readiness blocker: no adversarial cases (kind: adversarial)", audited.stderr)
        self.assertIn("manifests checked: 1", lines(audited))
        checked = self.skill_ci("check", "--evals-dir", "evals")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_a_populated_manifest_is_validated_and_audited(self) -> None:
        write_skill(self.root / "with spaces/skills/a")
        write(self.root / "with spaces/evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case()]))
        result = self.skill_ci("check", "--skills-dir", "with spaces/skills", "--evals-dir", "with spaces/evals", "--require-manifests")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK: a — 1 cases, 0 ablations", lines(result))
        self.assertIn('"manifest": "with spaces/evals/a/shared-benchmark.json"', result.stdout)
        self.assertEqual(lines(result)[-1], "checks run: 4; failed: 0")

    def test_a_manifest_that_fails_validation_is_not_audited_and_the_next_still_runs(self) -> None:
        write_skill(self.root / "skills" / "a")
        write_skill(self.root / "skills" / "b")
        write(self.root / "evals/b/shared-benchmark.json", manifest("b", ["skills/b/SKILL.md"], [case()]))
        write(self.root / "ancillary.txt", "Not a skill marker.\n")
        for invalid, error in (
            (
                manifest("a", ["skills/a/SKILL.md"], [case(prompt="Repair the thing and say repaired.")]),
                "FAIL: prompt/assertion leakage found in 1 assertion value(s)",
            ),
            (manifest("a", ["ancillary.txt"], [case()]), "ancillary.txt is not a SKILL.md file"),
        ):
            with self.subTest(error=error):
                write(self.root / "evals/a/shared-benchmark.json", invalid)
                result = self.skill_ci("check", "--evals-dir", "evals")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stderr.count(error), 1, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn('"manifest": "evals/a/shared-benchmark.json"', result.stdout)
                self.assertIn("OK: b — 1 cases, 0 ablations", lines(result))
                self.assertIn('"manifest": "evals/b/shared-benchmark.json"', result.stdout)
                self.assertIn("manifests checked: 2", lines(result))
                self.assertEqual(lines(result)[-1], "checks run: 4; failed: 1 (manifests)")

    def test_a_validated_manifest_that_fails_the_audit(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case(kind=None)]))
        checked = self.skill_ci("check", "--evals-dir", "evals")
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("OK: a — 1 cases, 0 ablations", lines(checked))
        self.assertIn("readiness blocker: no adversarial cases (kind: adversarial)", checked.stderr)
        self.assertEqual(lines(checked)[-1], "checks run: 4; failed: 1 (manifests)")
        validated = self.skill_ci("validate", "--evals-dir", "evals")
        self.assertEqual(validated.returncode, 0, validated.stdout + validated.stderr)
        self.assertEqual(lines(validated), ["OK: a — 1 cases, 0 ablations", "manifests checked: 1"])
        audited = self.skill_ci("audit", "--evals-dir", "evals")
        self.assertEqual(audited.returncode, 1, audited.stdout + audited.stderr)
        self.assertIn("audit-manifest: 1 readiness blocker(s) for 'a'", audited.stderr)

    def test_discovery_never_descends_into_a_symlinked_directory(self) -> None:
        write_skill(self.root / "skills" / "a")
        write_skill(self.root / "skills" / "b")
        elsewhere = self.root.parent / "elsewhere"
        write(elsewhere / "shared-benchmark.json", "not a manifest")
        write(self.root / "skills/b/evals/shared-benchmark.json", manifest("b", ["SKILL.md"]))
        write(self.root / "evals/b/shared-benchmark.json", manifest("b", ["skills/b/SKILL.md"]))
        (self.root / "skills/a/evals").symlink_to(elsewhere, target_is_directory=True)
        (self.root / "evals/a").symlink_to(elsewhere, target_is_directory=True)
        (self.root / "linked root").symlink_to(self.root, target_is_directory=True)
        (self.root / "linked skills").symlink_to(self.root / "skills", target_is_directory=True)
        for layout in ((), ("--evals-dir", "evals"), ("--evals-dir", "linked root/evals"), ("--skills-dir", "linked skills")):
            with self.subTest(layout=layout):
                result = self.skill_ci("validate", *layout)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(lines(result), ["OK: b — 0 cases, 0 ablations", "manifests checked: 1"])

    def test_a_manifest_directly_inside_a_skills_root_named_evals_is_checked(self) -> None:
        write_skill(self.root / "sub/evals/a")
        write(self.root / "sub/evals/shared-benchmark.json", manifest("a", ["evals/a/SKILL.md"]))
        git("add", "-A", cwd=self.root)
        for cwd, spelling in (
            (self.root / "sub", "evals"),
            (self.root / "sub", "./evals"),
            (self.root, "sub/evals"),
            (self.root, str(self.root / "sub/evals")),
        ):
            with self.subTest(spelling=spelling):
                result = skill_ci("validate", "--skills-dir", spelling, cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(lines(result), ["OK: a — 0 cases, 0 ablations", "manifests checked: 1"])

    def test_an_unreadable_directory_under_the_root_fails_discovery_and_is_named(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"]))
        locked = write(self.root / "evals/locked/shared-benchmark.json", "not a manifest").parent
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        if os.access(locked, os.R_OK):
            self.skipTest("this user can read a directory without read permission")
        for command, stdout in (("validate", []), ("audit", []), ("check", ["checks run: 4; failed: 1 (manifests)"])):
            with self.subTest(command=command):
                result = self.skill_ci(command, "--evals-dir", "evals")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("skill-ci: cannot search evals/locked for manifests: Permission denied", result.stderr.splitlines())
                self.assertEqual(lines(result)[-1:], stdout)
                self.assertNotIn("manifests checked", result.stdout)

    def test_an_unreadable_manifest_is_one_failure_line_and_the_other_manifests_still_run(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case()]))
        locked = write(self.root / "evals/locked/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case()]))
        git("add", "-A", cwd=self.root)
        failure = "skill-ci: evals/locked/shared-benchmark.json: PermissionError: [Errno 13] Permission denied: 'evals/locked/shared-benchmark.json'"
        readable = {
            "validate": "OK: a — 1 cases, 0 ablations",
            "audit": '"manifest": "evals/a/shared-benchmark.json"',
            "check": "checks run: 4; failed: 1 (manifests)",
        }
        for unreadable, mode, restore in ((locked, 0o000, 0o644), (locked.parent, 0o444, 0o755)):
            with self.subTest(unreadable=unreadable.name, mode=oct(mode)):
                unreadable.chmod(mode)
                self.addCleanup(unreadable.chmod, restore)
                if os.access(locked, os.R_OK):
                    self.skipTest("this user can read a manifest without read permission")
                for command, evidence in readable.items():
                    result = skill_ci(command, "--evals-dir", "evals", cwd=self.root)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual([line for line in result.stderr.splitlines() if "evals/locked" in line], [failure])
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertIn("manifests checked: 2", lines(result))
                    self.assertIn(evidence, result.stdout)
                unreadable.chmod(restore)

    def test_a_directory_named_like_a_manifest_is_one_failure_line_and_check_runs_its_other_checks(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case()]))
        (self.root / "evals/b/shared-benchmark.json").mkdir(parents=True)
        (self.root / "evals/c").mkdir()
        (self.root / "evals/c/shared-benchmark.json").symlink_to(self.root / "evals/b/shared-benchmark.json")
        failures = [
            f"skill-ci: evals/{name}/shared-benchmark.json: IsADirectoryError: [Errno 21] Is a directory: 'evals/{name}/shared-benchmark.json'"
            for name in ("b", "c")
        ]
        for command, evidence in (
            ("validate", "OK: a — 1 cases, 0 ablations"),
            ("audit", '"manifest": "evals/a/shared-benchmark.json"'),
            ("check", "checks run: 4; failed: 1 (manifests)"),
        ):
            with self.subTest(command=command):
                result = self.skill_ci(command, "--evals-dir", "evals")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([line for line in result.stderr.splitlines() if "Is a directory" in line], failures)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("manifests checked: 3", lines(result))
                self.assertIn(evidence, result.stdout)

    def test_a_root_named_like_a_manifest_is_checked_with_the_manifests_below_it(self) -> None:
        root = "sub/evals/shared-benchmark.json"
        write_skill(self.root / root / "b")
        write(self.root / root / "b/evals/shared-benchmark.json", manifest("b", ["SKILL.md"]))
        failure = f"skill-ci: {root}: IsADirectoryError: [Errno 21] Is a directory: '{root}'"
        for layout in ("--evals-dir", "--skills-dir"):
            with self.subTest(layout=layout):
                result = self.skill_ci("validate", layout, root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                banner, *rest = result.stderr.splitlines()
                self.assertRegex(banner, r"^skill-ci \S+ \(commit unknown\)$")
                self.assertEqual(rest, [failure])
                self.assertEqual(lines(result), ["OK: b — 0 cases, 0 ablations", "manifests checked: 2"])

    def test_the_skills_tree_checks_only_manifests_directly_inside_an_evals_directory(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "skills/a/evals/shared-benchmark.json", manifest("a", ["SKILL.md"]))
        write(self.root / "skills/a/shared-benchmark.json", "not a manifest")
        write(self.root / "skills/a/evals/drafts/shared-benchmark.json", "not a manifest")
        result = self.skill_ci("validate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(lines(result), ["OK: a — 0 cases, 0 ablations", "manifests checked: 1"])

    def test_a_manifest_path_that_starts_with_a_dash_is_checked_not_read_as_an_option(self) -> None:
        write_skill(self.root / "skills" / "a")
        write(self.root / "-h/a/shared-benchmark.json", json.dumps({"version": 2}))
        for command, last in (
            ("validate", "manifests checked: 1"),
            ("audit", "manifests checked: 1"),
            ("check", "checks run: 4; failed: 1 (manifests)"),
        ):
            with self.subTest(command=command):
                result = self.skill_ci(command, "--evals-dir=-h")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("FAIL: manifest.skill_name is required", result.stderr.splitlines())
                self.assertNotIn("usage:", result.stdout + result.stderr)
                self.assertEqual(lines(result)[-1], last)

    def test_a_manifest_whose_judge_is_a_model_under_test_fails_the_audit(self) -> None:
        write_skill(self.root / "skills" / "a")
        self_judging = {**json.loads(manifest("a", ["skills/a/SKILL.md"], [case()])), "judge": {"model": "m"}, "jetty": {"model": "m"}}
        write(self.root / "evals/a/shared-benchmark.json", json.dumps(self_judging))
        for command in ("audit", "check"):
            with self.subTest(command=command):
                result = self.skill_ci(command, "--evals-dir", "evals")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("strict-judge: judge model 'm' is also a model under test", result.stderr)

    def test_a_missing_evals_directory_fails_before_the_harness(self) -> None:
        write_skill(self.root / "skills" / "example")
        result = self.skill_ci("validate", "--evals-dir", "does-not-exist")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("does-not-exist is not a directory", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_populated_coverage_rejects_missing_empty_and_wrong_bindings(self) -> None:
        write_skill(self.root / "skills" / "a")
        write_skill(self.root / "skills" / "b")
        write(self.root / "evals/a/shared-benchmark.json", manifest("a", ["skills/a/SKILL.md"], [case()]))
        populated = ("check", "--evals-dir", "evals", "--require-populated-manifests")
        missing = self.skill_ci(*populated)
        self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
        self.assertIn("evals/b/shared-benchmark.json", missing.stderr)
        self.assertEqual(lines(missing)[-1], "checks run: 5; failed: 1 (coverage)")
        other = self.root / "evals/b/shared-benchmark.json"
        for cases, paths, message in (
            ([], ["skills/b/SKILL.md"], "nonempty cases"),
            ([case()], ["skills/a/SKILL.md"], "does not bind"),
        ):
            with self.subTest(message=message):
                write(other, manifest("b", paths, cases))
                result = self.skill_ci(*populated)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertIn("(coverage", lines(result)[-1])
        write(other, manifest("b", ["skills/b"], [case()]))
        complete = self.skill_ci(*populated)
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)
        self.assertIn("skill manifests checked: 2; failed: 0", lines(complete))
        self.assertIn("manifests checked: 2", lines(complete))

    def test_populated_coverage_uses_directory_names_in_both_layouts(self) -> None:
        for external in (False, True):
            with self.subTest(external=external):
                source = write_skill(self.root / "skills with spaces" / "directory-name")
                if external:
                    write(
                        self.root / "evals/directory-name/shared-benchmark.json",
                        manifest("example", [str(source)], [case()]),
                    )
                else:
                    write(source / "evals/shared-benchmark.json", manifest("example", ["SKILL.md"], [case()]))
                result = self.skill_ci(
                    "check",
                    "--skills-dir",
                    "skills with spaces",
                    *(("--evals-dir", "evals") if external else ()),
                    "--require-populated-manifests",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("skill manifests checked: 1; failed: 0", lines(result))
                self.assertIn("manifests checked: 1", lines(result))
                shutil.rmtree(self.root / "skills with spaces")
                shutil.rmtree(self.root / "evals", ignore_errors=True)

    def test_coverage_requires_cases_in_every_manifest(self) -> None:
        source = write_skill(self.root / "skills" / "example")
        path = write(source / "evals/shared-benchmark.json", manifest("example", ["SKILL.md"], [case()]))
        complete = self.skill_ci("coverage")
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)
        self.assertEqual(lines(complete), ["skill manifests checked: 1; failed: 0"])
        path.write_text(manifest("example", ["SKILL.md"]))
        empty = self.skill_ci("coverage")
        self.assertEqual(empty.returncode, 1, empty.stdout + empty.stderr)
        self.assertIn("nonempty cases", empty.stderr)


class PackageTests(ConsumerTestCase):
    def test_default_collection_passes(self) -> None:
        write_skill(self.root / "skills" / "example")
        result = self.skill_ci("package")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("packages checked: 1; passed: 1; failed: 0; copies compared: 0", lines(result))

    def test_compare_to_detects_a_changed_copy_with_spaces_in_paths(self) -> None:
        source = write_skill(self.root / "source skills" / "an example")
        destination = self.root / "installed skills" / "an example"
        shutil.copytree(source, destination)
        arguments = ("package", "--skills-dir", "source skills", "--compare-to", "installed skills")
        same = self.skill_ci(*arguments)
        self.assertEqual(same.returncode, 0, same.stdout + same.stderr)
        self.assertIn("packages checked: 1; passed: 1; failed: 0; copies compared: 1", lines(same))
        (destination / "SKILL.md").write_text("changed")
        drift = self.skill_ci(*arguments)
        self.assertEqual(drift.returncode, 1, drift.stdout + drift.stderr)
        self.assertIn("an example: content changed: SKILL.md", lines(drift))

    def test_missing_empty_and_symlinked_collections_fail(self) -> None:
        missing = self.skill_ci("package")
        self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
        self.assertIn("missing or unreadable", missing.stdout)
        (self.root / "skills").mkdir()
        empty = self.skill_ci("package")
        self.assertEqual(empty.returncode, 1, empty.stdout + empty.stderr)
        self.assertIn("inventory is empty", empty.stdout)
        source = write_skill(self.root / "skills" / "example")
        (source / "linked").symlink_to("SKILL.md")
        linked = self.skill_ci("package")
        self.assertEqual(linked.returncode, 1, linked.stdout + linked.stderr)
        self.assertIn("package contains a symlink", linked.stdout)
        checked = self.skill_ci("check", "--package")
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertEqual(lines(checked)[-1], "checks run: 5; failed: 1 (package)")

    def test_a_relative_skills_dir_from_a_deleted_working_directory_fails_on_one_line(self) -> None:
        write_skill(self.root / "skills" / "example")
        # Past the shebang length limit, uv writes a /bin/sh launcher, which warns on stderr when the working directory is gone.
        result = run_in_a_broken_cwd(self.root / "gone", "rmdir", sys.executable, "-I", "-m", "skill_ci", "package", "--skills-dir", "../skills")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertRegex(result.stderr, r"^skill-ci \S+ \(commit unknown\)\nskill-ci: FileNotFoundError: \[Errno 2\] No such file or directory\n$")


class LintTests(ConsumerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.skill = write_skill(self.root / "skills" / "example")

    def append(self, text: str) -> None:
        with (self.skill / "SKILL.md").open("a") as skill:
            skill.write(text)

    def test_strict_frontmatter_reaches_lint_full_and_fast_checks(self) -> None:
        path = self.skill / "SKILL.md"
        for command, count in ((["lint"], 2), (["check"], 4), (["check", "--fast"], 3)):
            with self.subTest(command=command):
                write_skill(self.skill)
                valid = self.skill_ci(*command, "--strict-frontmatter")
                self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
                self.assertEqual(lines(valid)[-1], f"checks run: {count}; failed: 0")
                write(path, "---\nname: example\ndescription: Use when asked for example.\ncustom: accepted by default\n---\n# example\n")
                for flags in ((), ("--no-strict-frontmatter",)):
                    accepted = self.skill_ci(*command, *flags)
                    self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
                    self.assertEqual(lines(accepted)[-1], f"checks run: {count}; failed: 0")
                strict = self.skill_ci(*command, "--strict-frontmatter")
                self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)
                self.assertIn(
                    "skills/example/SKILL.md: unexpected frontmatter key 'custom'; strict frontmatter permits only name and description",
                    lines(strict),
                )
                self.assertIn("frontmatter: 1 skills, 1 errors", strict.stderr.splitlines())
                self.assertEqual(lines(strict)[-1], f"checks run: {count}; failed: 1 (frontmatter)")

    def test_link_exceptions_file_allows_a_named_missing_link(self) -> None:
        self.append("\n[report](output.md)\n")
        policy = write(
            self.root / "link exceptions.json",
            json.dumps({"version": 1, "inline_link_exceptions": {"example/SKILL.md": ["output.md"]}}),
        )
        missing = self.skill_ci("lint")
        self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
        self.assertIn("skills/example/SKILL.md:7: relative-link: target does not exist: output.md", lines(missing))
        self.assertEqual(lines(missing)[-1], "checks run: 2; failed: 1 (content)")
        allowed = self.skill_ci("lint", "--content-link-exceptions-file", str(policy))
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertEqual(lines(allowed), ["checks run: 2; failed: 0"])

    def test_invocation_policy_chooses_where_a_skill_is_gated(self) -> None:
        write(self.skill / "agents/openai.yaml", "policy:\n  allow_implicit_invocation: false\n")
        paired = self.skill_ci("lint")
        self.assertEqual(paired.returncode, 1, paired.stdout + paired.stderr)
        self.assertIn(
            "skills/example/agents/openai.yaml: policy.allow_implicit_invocation must match disable-model-invocation",
            lines(paired),
        )
        gated = self.skill_ci("lint", "--invocation-policy", "openai-yaml")
        self.assertEqual(gated.returncode, 0, gated.stdout + gated.stderr)
        self.assertEqual(lines(gated), ["checks run: 2; failed: 0"])
        write(self.skill / "SKILL.md", "---\nname: example\ndescription: Use when asked for example.\ndisable-model-invocation: true\n---\n# example\n")
        flagged = self.skill_ci("lint", "--invocation-policy", "openai-yaml")
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        self.assertIn(
            "skills/example/SKILL.md: disable-model-invocation: true makes Claude's Skill tool refuse this skill by name, "
            "even when another skill names it; remove it and set policy.allow_implicit_invocation: false in agents/openai.yaml",
            lines(flagged),
        )
        invalid = self.skill_ci("lint", "--invocation-policy", "claude")
        self.assertEqual(invalid.returncode, 2, invalid.stdout + invalid.stderr)
        self.assertIn("argument --invocation-policy: invalid InvocationPolicy value: 'claude'", invalid.stderr)

    def test_conventions_file_flags_retired_text(self) -> None:
        self.append("\nRun /retired here.\n")
        quiet = self.skill_ci("lint")
        self.assertEqual(quiet.returncode, 0, quiet.stdout + quiet.stderr)
        conventions = write(
            self.root / "content conventions.json",
            json.dumps({"version": 1, "retired_text": {"/retired": "use the new command"}}),
        )
        flagged = self.skill_ci("lint", "--content-conventions-file", str(conventions))
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        self.assertIn("skills/example/SKILL.md:7: retired-text: use the new command", lines(flagged))

    def test_ignore_file_names_skills_that_live_elsewhere(self) -> None:
        self.append("\nUse the **other-tool** skill.\nThen the **x-tool** and **y-tool** skills.\n")
        flagged = self.skill_ci("lint")
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        self.assertIn("skills/example/SKILL.md:7: sibling-skill: **other-tool** has no matching directory under skills/", lines(flagged))
        self.assertIn("skills/example/SKILL.md:8: sibling-skill: **y-tool** has no matching directory under skills/", lines(flagged))
        ignore = write(self.root / "ignore list", "# skills from another repository\n\n  other-tool  \nx-tool, y-tool\n")
        ignored = self.skill_ci("lint", "--content-ignore-file", str(ignore))
        self.assertEqual(ignored.returncode, 0, ignored.stdout + ignored.stderr)
        self.assertEqual(lines(ignored), ["checks run: 2; failed: 0"])
        unreadable = self.skill_ci("lint", "--content-ignore-file", "missing list")
        self.assertEqual(unreadable.returncode, 2, unreadable.stdout + unreadable.stderr)
        self.assertIn("skill-ci: cannot read content ignore file missing list:", unreadable.stderr)
        self.assertEqual(lines(unreadable)[-1], "checks run: 2; failed: 1 (content)")

    def test_an_indented_comment_line_in_the_ignore_file_names_no_skill(self) -> None:
        self.append("\nUse the **other-tool** skill.\n")
        ignore = write(self.root / "ignore list", "  # moved out later: x-tool, other-tool\n")
        result = self.skill_ci("lint", "--content-ignore-file", str(ignore))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("skills/example/SKILL.md:7: sibling-skill: **other-tool** has no matching directory under skills/", lines(result))

    def test_trigger_cases_must_declare_every_skill(self) -> None:
        quiet = self.skill_ci("lint")
        self.assertEqual(quiet.returncode, 0, quiet.stdout + quiet.stderr)
        corpus = write(
            self.root / "trigger cases.json",
            json.dumps(
                {
                    "version": 1,
                    "triggers": [
                        {
                            "skill": "example",
                            "example_request": "Give me an example.",
                            "description_contains": ["missing anchor"],
                            "implicit_allowed": True,
                        }
                    ],
                }
            ),
        )
        flagged = self.skill_ci("lint", "--trigger-cases", str(corpus))
        self.assertEqual(flagged.returncode, 1, flagged.stdout + flagged.stderr)
        self.assertIn("anchor 'missing anchor' is absent from 'example' description", flagged.stdout)
        self.assertEqual(lines(flagged)[-1], "checks run: 2; failed: 1 (frontmatter)")

    def test_an_unreadable_skill_file_is_one_finding_in_each_check(self) -> None:
        skill_file = self.skill / "SKILL.md"
        skill_file.chmod(0)
        self.addCleanup(skill_file.chmod, 0o644)
        if os.access(skill_file, os.R_OK):
            self.skipTest("this user can read a file without read permission")
        result = skill_ci("lint", cwd=self.root)
        error = "[Errno 13] Permission denied: 'skills/example/SKILL.md'"
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(
            lines(result),
            [
                f"skills/example/SKILL.md: cannot read file: {error}",
                f"skills/example/SKILL.md:1: unreadable: cannot read file: {error}",
                "checks run: 2; failed: 2 (frontmatter, content)",
            ],
        )
        self.assertNotIn("Traceback", result.stderr)

    def test_a_skill_file_that_is_a_directory_is_one_finding_in_each_check(self) -> None:
        (self.root / "skills/other/SKILL.md").mkdir(parents=True)
        result = self.skill_ci("lint")
        error = "[Errno 21] Is a directory: 'skills/other/SKILL.md'"
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(
            lines(result),
            [
                f"skills/other/SKILL.md: cannot read file: {error}",
                f"skills/other/SKILL.md:1: unreadable: cannot read file: {error}",
                "checks run: 2; failed: 2 (frontmatter, content)",
            ],
        )
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_utf8_is_diagnosed_by_both_markdown_checks(self) -> None:
        (self.root / "skills/other").mkdir()
        (self.root / "skills/other/SKILL.md").write_bytes(b"---\nname: other\ndescription: caf\xe9\n---\n")
        result = self.skill_ci("lint")
        decode = "invalid UTF-8 at byte 33 (0xE9): invalid continuation byte"
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(
            lines(result),
            [
                f"skills/other/SKILL.md:3: {decode}",
                f"skills/other/SKILL.md:3: invalid-utf8: {decode}",
                "checks run: 2; failed: 2 (frontmatter, content)",
            ],
        )
        self.assertNotIn("Traceback", result.stderr)

    def test_new_author_findings_run_in_all_model_free_modes(self) -> None:
        marker = self.root.parent / "harness-loaded"
        plant = write(
            self.root.parent / "plant/skill_benchmark.py",
            f"open({str(marker)!r}, 'w').close()\nraise RuntimeError('model harness loaded')\n",
        )
        self.append(
            "\nRead `scripts/MISSING.py`.\n\n"
            "[x]: https://example.com/first\n[x]: https://example.com/second\n\n"
            "Text\u202e\n"
        )
        empty = write(
            self.root / "skills/empty/SKILL.md",
            "---\nname: empty\ndescription: Empty example.\n---\n\n<!-- Only a comment. -->\n",
        )
        invalid = write_skill(self.root / "skills/invalid") / "SKILL.md"
        invalid.write_bytes(b"---\nname: invalid\ndescription: \xff\n---\nBody.\n")
        expected = [
            "skills/invalid/SKILL.md:3: invalid UTF-8 at byte 32 (0xFF): invalid start byte",
            "skills/empty/SKILL.md:5: empty-skill-body: body has no content after frontmatter",
            "skills/example/SKILL.md:7: relative-link: target does not exist: scripts/MISSING.py",
            "skills/example/SKILL.md:10: conflicting-reference: label 'X' conflicts with definition on line 9",
            "skills/example/SKILL.md:12: unsafe-character: literal U+202E at column 5",
            "skills/invalid/SKILL.md:3: invalid-utf8: invalid UTF-8 at byte 32 (0xFF): invalid start byte",
        ]
        modes = (
            (("lint",), 2, []),
            (("check", "--fast"), 3, []),
            (("check",), 4, ["manifests checked: 0"]),
        )
        for arguments, count, extra in modes:
            with self.subTest(arguments=arguments):
                result = self.skill_ci(*arguments, env={**ENVIRONMENT, "PYTHONPATH": str(plant.parent)})
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(lines(result), expected + extra + [f"checks run: {count}; failed: 2 (frontmatter, content)"])
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(marker.exists())
        write_skill(self.skill)
        write_skill(empty.parent)
        write_skill(invalid.parent)
        for arguments, count, extra in modes:
            with self.subTest(repaired=arguments):
                result = self.skill_ci(*arguments, env={**ENVIRONMENT, "PYTHONPATH": str(plant.parent)})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(lines(result), extra + [f"checks run: {count}; failed: 0"])
                self.assertFalse(marker.exists())


class ReviewWarningTests(ConsumerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.env = {**ENVIRONMENT, **ISOLATED_GIT, "XDG_CONFIG_HOME": str(self.root.parent),
                    "XDG_STATE_HOME": str(self.root.parent / "state"), "GITHUB_EVENT_PATH": ""}
        self.file = write_skill(self.root / "skills/demo") / "SKILL.md"
        write_skill(self.root / "skills/other")
        git("add", "skills", cwd=self.root)
        git("commit", "-qm", "Initial", cwd=self.root, env=self.env)
        self.file.write_text(self.file.read_text() + "\nNew line.\n")
        self.comment = dict(id="a", path="demo/SKILL.md", body="Private wording", status="open", sr7_line=1)
        self.config = write(self.root.parent / "skill-ci/review.toml",
                            f'[repositories."{self.root}/.git"]\ncomments = "private.json"\n')
        self.history = self.config.parent / "private.json"

    def test_open_comments_on_changed_files(self) -> None:
        """OC-1, OC-2, OC-6, OC-13. add a non-blocking warning for open comments on changed files when the review history is available, and stay silent when it isn't."""
        self.history.write_text(json.dumps([self.comment, dict(self.comment, id="b"), dict(self.comment, id="c", status="resolved")]))
        for flags, code in [((), 0), (("--require-manifests",), 1)]:
            with self.subTest(flags=flags):
                result = skill_ci("check", *flags, cwd=self.root, env=self.env)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(f"checks run: 4; failed: {code}", result.stdout)
                warnings = [line for line in result.stderr.splitlines() if "open review comment" in line]
                self.assertEqual(warnings, ["skill-ci: warning: skills/demo/SKILL.md: 2 open review comments"])
                self.assertNotIn("Private wording", result.stdout + result.stderr)
                self.assertNotIn("private.json", result.stdout + result.stderr)

    def test_review_target_file_uri_must_resolve_to_this_checkout(self) -> None:
        """OC-1. add a non-blocking warning for open comments on changed files when the review history is available, and stay silent when it isn't."""
        self.history.write_text(json.dumps([self.comment]))
        for target, count in [(self.root, 1), (self.root.parent, 0)]:
            with self.subTest(target=target):
                write(self.root / ".skill-review.toml",
                      f'[review.browse]\nsources = ["local"]\n[review.sources.local]\nrepo = "{target.as_uri()}/"\n')
                result = skill_ci("check", cwd=self.root, env=self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.count("skills/demo/SKILL.md: 1 open review comment"), count)

    def test_no_matching_or_usable_history_is_silent(self) -> None:
        """OC-3, OC-4, OC-5, OC-12. add a non-blocking warning for open comments on changed files when the review history is available, and stay silent when it isn't."""
        closed = dict(self.comment, status="resolved")
        unchanged = dict(self.comment, id="b", path="other/SKILL.md")
        for history in (None, "{", "[null]", "[]", json.dumps([closed, unchanged])):
            with self.subTest(history=history):
                if history is not None:
                    self.history.write_text(history)
                result = skill_ci("check", cwd=self.root, env=self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("warning", result.stderr)
                self.assertNotIn("private.json", result.stderr)
                self.assertNotIn("review", result.stderr)

    def test_fast_uses_staged_files_and_default_review_history(self) -> None:
        """OC-8. add a non-blocking warning for open comments on changed files when the review history is available, and stay silent when it isn't."""
        self.config.unlink()
        result = skill_ci("review", "--summary", cwd=self.root, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        history = Path(result.stdout.split("Local discussion file: ")[1].splitlines()[0])
        write(history, json.dumps([self.comment]))
        unstaged = skill_ci("check", "--fast", cwd=self.root, env=self.env)
        self.assertNotIn("open review comment", unstaged.stderr)
        staged = self.skill_ci("check", "--fast", env=self.env)
        self.assertEqual(staged.returncode, 0, staged.stderr)
        self.assertIn("skills/demo/SKILL.md: 1 open review comment", staged.stderr)
        self.assertIn("checks run: 3; failed: 0", staged.stdout)

    def test_ci_compares_a_clean_checkout_with_the_event_base(self) -> None:
        """OC-7. add a non-blocking warning for open comments on changed files when the review history is available, and stay silent when it isn't."""
        base = git("rev-parse", "HEAD", cwd=self.root)
        git("commit", "-qam", "Changed", cwd=self.root, env=self.env)
        self.history.write_text(json.dumps([self.comment]))
        for event in ({"pull_request": {"base": {"sha": base}}}, {"before": base}):
            with self.subTest(event=event):
                payload = write(self.root.parent / "event.json", json.dumps(event))
                env = {**self.env, "CI": "true", "GITHUB_EVENT_PATH": str(payload)}
                result = skill_ci("check", cwd=self.root, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("skills/demo/SKILL.md: 1 open review comment", result.stderr)


class FastCheckTests(ConsumerTestCase):
    def setUp(self) -> None:
        super().setUp()
        write_skill(self.root / "skills" / "example")

    def test_staged_pii_under_the_skills_directory_fails(self) -> None:
        write(self.root / "skills/example/notes.md", f"# Notes\n\nWrite to {PLANTED_EMAIL}.\n")
        result = self.skill_ci("check", "--fast")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("skills/example/notes.md:3: possible email address", lines(result))
        self.assertEqual(lines(result)[-1], "checks run: 3; failed: 1 (pii)")

    def test_findings_print_in_check_order_when_output_is_piped(self) -> None:
        write(self.root / "skills/example/notes.md", f"# Notes\n\nWrite to {PLANTED_EMAIL}.\n")
        git("add", "-A", cwd=self.root)
        result = subprocess.run(
            [str(INSTALLED_COMMAND), "check", "--fast"],
            cwd=self.root,
            env=ENVIRONMENT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        )
        banner, *findings = result.stdout.splitlines()
        self.assertRegex(banner, r"^skill-ci \S+ \(commit unknown\)$")
        self.assertEqual(
            findings,
            [
                "skills/example/notes.md:3: possible email address",
                "frontmatter: 1 skills, 0 errors",
                "content: 2 files, 0 findings",
                "checks run: 3; failed: 1 (pii)",
            ],
        )

    def test_a_pii_scan_git_cannot_run_names_the_reason(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-ci-no-git-") as temporary:
            outside = Path(temporary).resolve()
            write_skill(outside / "skills" / "example")
            no_repository = skill_ci("check", "--fast", cwd=outside)
            skills_elsewhere = self.skill_ci("check", "--fast", "--skills-dir", str(outside / "skills"))
            untrusted = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            dubious_owner = self.skill_ci("check", "--fast", env={**ENVIRONMENT, **untrusted})
            no_git = self.skill_ci("check", "--fast", env={**ENVIRONMENT, "PATH": str(outside / "empty")})
        failed = "skill-ci: pii: the PII scan lists files with git, which failed: "
        self.assertEqual(no_repository.returncode, 2, no_repository.stdout + no_repository.stderr)
        self.assertIn(f"{failed}fatal: not a git repository", no_repository.stderr)
        self.assertEqual(lines(no_repository)[-1], "checks run: 3; failed: 1 (pii)")
        self.assertEqual(skills_elsewhere.returncode, 2, skills_elsewhere.stdout + skills_elsewhere.stderr)
        self.assertRegex(skills_elsewhere.stderr, rf"{failed}fatal: .*skills.* is outside repository")
        self.assertEqual(dubious_owner.returncode, 2, dubious_owner.stdout + dubious_owner.stderr)
        self.assertIn(f"{failed}fatal: detected dubious ownership in repository", dubious_owner.stderr)
        self.assertEqual(no_git.returncode, 2, no_git.stdout + no_git.stderr)
        self.assertIn("skill-ci: pii: unable to read input: [Errno 2] No such file or directory: 'git'", no_git.stderr)

    def test_the_scope_decides_whether_pii_outside_the_skills_directory_counts(self) -> None:
        write(self.root / "docs/notes.md", f"Write to {PLANTED_EMAIL}.\n")
        skills = self.skill_ci("check", "--fast")
        self.assertEqual(skills.returncode, 0, skills.stdout + skills.stderr)
        self.assertEqual(lines(skills), ["checks run: 3; failed: 0"])
        repository = self.skill_ci("check", "--fast", "--pii-scope", "repository")
        self.assertEqual(repository.returncode, 1, repository.stdout + repository.stderr)
        self.assertIn("docs/notes.md:1: possible email address", lines(repository))

    def test_fast_ignores_the_other_check_flags_and_never_loads_the_harness(self) -> None:
        marker = self.root.parent / "harness-loaded"
        plant = write(self.root.parent / "plant" / "skill_benchmark.py", f"open({str(marker)!r}, 'w').close()\n")
        result = self.skill_ci(
            "check",
            "--fast",
            "--evals-dir",
            "missing",
            "--require-manifests",
            "--require-populated-manifests",
            "--package",
            env={**ENVIRONMENT, "PYTHONPATH": str(plant.parent)},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(lines(result), ["checks run: 3; failed: 0"])
        self.assertFalse(marker.exists())


class FullCheckTests(ConsumerTestCase):
    def test_check_scans_every_tracked_file_in_the_pii_scope(self) -> None:
        write_skill(self.root / "skills" / "example")
        write(self.root / "skills/example/notes.md", f"# Notes\n\nWrite to {PLANTED_EMAIL}.\n")
        write(self.root / "docs/notes.md", f"Write to {PLANTED_EMAIL}.\n")
        git("add", "-A", cwd=self.root)
        author = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        git(*author, "commit", "-q", "-m", "committed findings", cwd=self.root)
        skills = skill_ci("check", cwd=self.root)
        self.assertEqual(skills.returncode, 1, skills.stdout + skills.stderr)
        self.assertIn("skills/example/notes.md:3: possible email address", lines(skills))
        self.assertNotIn("docs/notes.md:1: possible email address", lines(skills))
        self.assertEqual(lines(skills)[-1], "checks run: 4; failed: 1 (pii)")
        repository = skill_ci("check", "--pii-scope", "repository", cwd=self.root)
        self.assertEqual(repository.returncode, 1, repository.stdout + repository.stderr)
        self.assertIn("docs/notes.md:1: possible email address", lines(repository))
        self.assertIn("skills/example/notes.md:3: possible email address", lines(repository))

    def test_an_unreadable_skill_file_does_not_stop_the_manifest_check(self) -> None:
        write_skill(self.root / "skills" / "a")
        write_skill(self.root / "skills" / "b")
        write(self.root / "evals/b/shared-benchmark.json", '{"version": 2}\n')
        git("add", "-A", cwd=self.root)
        skill_file = self.root / "skills/a/SKILL.md"
        skill_file.chmod(0)
        self.addCleanup(skill_file.chmod, 0o644)
        if os.access(skill_file, os.R_OK):
            self.skipTest("this user can read a file without read permission")
        result = skill_ci("check", "--evals-dir", "evals", cwd=self.root)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(
            "skills/a/SKILL.md:1: unreadable: cannot read file: [Errno 13] Permission denied: 'skills/a/SKILL.md'", lines(result)
        )
        self.assertIn("FAIL: manifest.skill_name is required", result.stderr.splitlines())
        self.assertIn("manifests checked: 1", lines(result))
        self.assertEqual(lines(result)[-1], "checks run: 4; failed: 4 (pii, frontmatter, content, manifests)")
        self.assertNotIn("Traceback", result.stderr)


class CheckRunnerTests(unittest.TestCase):
    def test_a_check_that_exits_with_a_message_prints_it_and_counts_as_failed(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = suite.run_checks([("first", lambda: sys.exit("the first check gave up")), ("second", lambda: 0)])
        self.assertEqual(code, 1)
        self.assertEqual(stderr.getvalue(), "the first check gave up\n")
        self.assertEqual(stdout.getvalue(), "checks run: 2; failed: 1 (first)\n")

    def test_a_check_that_exits_with_a_status_keeps_that_status(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = suite.run_checks([("zero", lambda: sys.exit(0)), ("bare", lambda: sys.exit()), ("three", lambda: sys.exit(3))])
        self.assertEqual(code, 3)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(stdout.getvalue(), "checks run: 3; failed: 1 (three)\n")

    def test_a_check_that_raises_is_named_on_one_line_and_counts_as_failed(self) -> None:
        def unreadable() -> int:
            raise PermissionError(13, "Permission denied", "skills/a/SKILL.md")

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = suite.run_checks([("first", unreadable), ("second", lambda: 0)])
        self.assertEqual(code, 1)
        self.assertEqual(stderr.getvalue(), "skill-ci: first check: PermissionError: [Errno 13] Permission denied: 'skills/a/SKILL.md'\n")
        self.assertEqual(stdout.getvalue(), "checks run: 2; failed: 1 (first)\n")


ONE_LINE = r"^skill-ci \S+ \(commit unknown\)\nskill-ci: RuntimeError: the inventory broke\n$"


class UnexpectedErrorTests(unittest.TestCase):
    def package_that_raises(self, error: BaseException, **variables: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with (
            mock.patch.object(package, "check_packages", side_effect=error),
            mock.patch.dict(os.environ, ENVIRONMENT | variables, clear=True),
            contextlib.redirect_stderr(stderr),
        ):
            code = cli.main(["package"])
        return code, stderr.getvalue()

    def test_an_unexpected_error_in_a_command_prints_one_line_and_exits_1(self) -> None:
        code, stderr = self.package_that_raises(RuntimeError("the inventory broke"))
        self.assertEqual(code, 1)
        self.assertRegex(stderr, ONE_LINE)

    def test_skill_ci_debug_of_exactly_1_prints_the_traceback_instead(self) -> None:
        code, stderr = self.package_that_raises(RuntimeError("the inventory broke"), SKILL_CI_DEBUG="1")
        banner, printed = stderr.split("\n", 1)
        self.assertEqual(code, 1)
        self.assertRegex(banner, r"^skill-ci \S+ \(commit unknown\)$")
        self.assertTrue(printed.startswith("Traceback (most recent call last):\n"), stderr)
        self.assertTrue(printed.endswith("\nRuntimeError: the inventory broke\n"), stderr)

    def test_any_other_skill_ci_debug_value_keeps_the_one_line(self) -> None:
        for value in ("0", "true", "", "11", " 1"):
            with self.subTest(value=value):
                code, stderr = self.package_that_raises(RuntimeError("the inventory broke"), SKILL_CI_DEBUG=value)
                self.assertEqual(code, 1)
                self.assertRegex(stderr, ONE_LINE)

    def test_a_system_exit_passes_through_with_its_code(self) -> None:
        for code in (0, 3):
            with self.subTest(code=code):
                with self.assertRaises(SystemExit) as raised:
                    self.package_that_raises(SystemExit(code))
                self.assertEqual(raised.exception.code, code)

    def test_a_run_without_an_installed_distribution_ends_on_one_line(self) -> None:
        dependencies = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="skill-ci-uninstalled-")))
        for entry in Path(sysconfig.get_path("purelib")).iterdir():
            if not entry.name.startswith("skill_ci"):
                (dependencies / entry.name).symlink_to(entry)
        result = subprocess.run(
            [sys.executable, "-S", "-m", "skill_ci", "--version"],
            cwd=dependencies,
            env={**ENVIRONMENT, "PYTHONPATH": os.pathsep.join((str(REPOSITORY / "src"), str(dependencies)))},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertEqual(result.stderr, "skill-ci: PackageNotFoundError: No package metadata was found for skill-ci\n")


class PaidRunTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="skill-ci-paid-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.checkout = self.root / "checkout"
        self.package = write_skill(self.checkout / "skills" / "example")
        git("init", "-q", cwd=self.checkout)
        source = self.root / "skill ci source"
        shutil.copytree(REPOSITORY / "src", source, ignore=shutil.ignore_patterns("__pycache__"))
        self.launchers = source / "skill_ci" / "launchers"
        self.fake = FakeHarness(self.root, source)
        self.runs_root = self.root / "checkout.eval-runs"

    def paid(self, *arguments: str, cwd: Path | None = None, **variables: str) -> subprocess.CompletedProcess[str]:
        return self.fake.run(*arguments, cwd=cwd or self.checkout, **variables)

    def output(self, command: str) -> Path:
        stage = self.fake.arguments()[0 if command == "trigger" else 1]
        return Path(stage[stage.index("--out") + 1]).parent

    def test_run_defaults_to_one_paired_repetition_and_one_judgment(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o")
        self.assertEqual(result.returncode, 0, result.stderr)
        stages = self.fake.arguments()
        prepare = next(stage for stage in stages if stage[0] == "prepare")
        self.assertEqual(prepare[prepare.index("--runs-per-variant") + 1], "1")
        judges = [stage for stage in stages if stage[0] == "judge"]
        self.assertEqual(len(judges), 2)
        for stage in judges:
            self.assertEqual(stage[stage.index("--judge-runs") + 1], "1")

    def test_codex_judge_uses_its_command_and_selected_model(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o", "--agent", "claude",
                           "--judge-backend", "codex", "--judge-model", "judge-model",
                           "--codex-cmd", "custom codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        judge = next(stage for stage in self.fake.arguments() if stage[0] == "judge")
        self.assertEqual(judge[judge.index("--judge-backend") + 1], "codex")
        self.assertEqual(judge[judge.index("--judge-model") + 1], "judge-model")
        self.assertEqual(judge[judge.index("--codex-cmd") + 1], "custom codex")
        self.assertNotIn("--claude-bin", judge)

    def test_codex_answer_and_fallback_judge_use_codex_model(self) -> None:
        '''CI-1: "| Codex model | `gpt-5.6-sol` | `gpt-6-luna` |"'''
        for flags, model in (((), "gpt-6-luna"), (("--codex-model", "selected-model"), "selected-model")):
            with self.subTest(flags=flags):
                result = self.paid("run", "skills/example", "--agent", "codex", "--judge-backend", "codex",
                                   "--dry-run", "--out", "o", *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                stages = json.loads(result.stdout)["stages"]
                answer = next(stage for stage in stages if stage[0] == "run-agent")
                judge = next(stage for stage in stages if stage[0] == "judge")
                self.assertEqual(answer[answer.index("--agent") + 1], "codex")
                self.assertEqual(judge[judge.index("--judge-backend") + 1], "codex")
                self.assertEqual(answer[answer.index("--model") + 1], model)
                self.assertEqual(judge[judge.index("--judge-model") + 1], model)

    def test_claude_answer_and_judge_keep_their_default_models(self) -> None:
        """Preserve the Sonnet answer and Opus judge defaults from f16deb2."""
        result = self.paid("run", "skills/example", "--agent", "claude", "--dry-run", "--out", "o")
        self.assertEqual(result.returncode, 0, result.stderr)
        stages = json.loads(result.stdout)["stages"]
        answer = next(stage for stage in stages if stage[0] == "run-agent")
        judge = next(stage for stage in stages if stage[0] == "judge")
        self.assertEqual(answer[answer.index("--model") + 1], "sonnet")
        self.assertEqual(judge[judge.index("--judge-model") + 1], "opus")

    def test_dry_run_prints_stages_without_dispatch_or_output_creation(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertFalse(plan["validated"])
        self.assertEqual(plan["stages"][0][0], "audit-manifest")
        self.assertEqual(sum(stage[0] == "run-agent" for stage in plan["stages"]), 2)
        self.assertEqual(self.fake.calls(), [])
        self.assertFalse((self.checkout / "o").exists())
        self.assertFalse(self.runs_root.exists())

    def test_invalid_run_budget_and_unlocated_preview_dispatch_nothing(self) -> None:
        for flags in (("--runs", "0"), ("--judge-runs", "-1"), ("--timeout", "0"), ("--dry-run",)):
            with self.subTest(flags=flags):
                result = self.paid("run", "skills/example", *flags)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.fake.calls(), [])
                self.assertFalse(self.runs_root.exists())

    def test_trigger_passes_the_launchers_and_flags_to_the_matrix(self) -> None:
        result = self.paid(
            "trigger", "skills/example", "--evals-dir", "evals", "--out", "run output", "--runs", "2", "--model", "m1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.fake.calls()
        self.assertEqual(call["command"], "skill-trigger-matrix")
        arguments = call["arguments"]
        codex = arguments[arguments.index("--codex-cmd") + 1]
        self.assertEqual(shlex.split(codex)[0], str(self.launchers / "codex-project-only"))
        self.assertEqual(
            arguments,
            [
                "evals/example/shared-benchmark.json",
                "--agent", "claude", "--agent", "codex",
                "--claude-bin", str(self.launchers / "claude-project-only"),
                "--codex-cmd", codex,
                "--runs-per-query", "2", "--model", "m1",
                "--trace-runs", "run output/traces",
                "--out", "run output/trigger-matrix.json",
            ],
        )
        self.assertTrue((self.checkout / "run output").is_dir())

    def test_run_stages_each_agent_through_the_harness(self) -> None:
        result = self.paid(
            "run", "skills/example",
            "--evals-dir", "evals",
            "--out", "run output",
            "--runs", "2",
            "--model", "m1",
            "--codex-model", "m2",
            "--codex-cmd", "my codex --flag",
            "--timeout", "99",
            "--judge-model", "j1",
            "--judge-runs", "4",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest_path = "evals/example/shared-benchmark.json"
        claude = str(self.launchers / "claude-project-only")

        def agent(name: str, flags: list[str]) -> list[list[str]]:
            runs = f"run output/{name}"
            return [
                ["run-agent", "--agent", name, *flags, "--tasks", "run output/tasks.jsonl", "--runs", runs, "--timeout", "99"],
                ["grade", manifest_path, "--runs", runs, "--allow-scripts"],
                [
                    "judge", manifest_path, "--runs", runs, "--judge-backend", "claude", "--judge-model", "j1",
                    "--claude-bin", claude, "--judge-runs", "4", "--out", f"{runs}-judge.jsonl",
                ],
                [
                    "benchmark", manifest_path, "--runs", runs, "--split", "tune", "--allow-scripts",
                    "--judge-results", f"{runs}-judge.jsonl", "--out", f"{runs}-benchmark.json",
                ],
                ["report", "--benchmark", f"{runs}-benchmark.json", "--format", "github"],
            ]

        self.assertEqual(
            self.fake.arguments(),
            [
                ["audit-manifest", manifest_path, "--fail-on-blockers", "--strict-judge"],
                ["prepare", manifest_path, "--split", "tune", "--runs-per-variant", "2", "--out", "run output/tasks.jsonl"],
                *agent("claude", ["--model", "m1", "--claude-bin", claude]),
                *agent("codex", ["--model", "m2", "--codex-cmd", "my codex --flag"]),
            ],
        )
        self.assertEqual({call["command"] for call in self.fake.calls()}, {"skill-benchmark"})

    def test_a_failing_stage_stops_the_pipeline_with_its_exit_code(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o", FAKE_HARNESS_EXIT="7", FAKE_HARNESS_FAIL_STAGE="grade")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual([stage[0] for stage in self.fake.arguments()], ["audit-manifest", "prepare", "run-agent", "grade"])

    def test_a_harness_stage_killed_by_a_signal_exits_128_plus_its_number(self) -> None:
        for command in (("trigger", "skills/example", "--out", "t"), ("run", "skills/example", "--out", "r")):
            with self.subTest(command=command[0]):
                result = self.paid(*command, FAKE_HARNESS_SIGNAL=str(int(signal.SIGTERM)))
                self.assertEqual(result.returncode, 128 + signal.SIGTERM, result.stderr)

    def test_a_failed_readiness_audit_leaves_an_explicit_output_uncreated(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o/nested", FAKE_HARNESS_EXIT="2", FAKE_HARNESS_FAIL_STAGE="audit-manifest")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual([stage[0] for stage in self.fake.arguments()], ["audit-manifest"])
        self.assertFalse((self.checkout / "o").exists())

    def test_one_agent_runs_only_its_stages(self) -> None:
        result = self.paid("run", "skills/example", "--out", "o", "--agent", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        stages = self.fake.arguments()
        self.assertEqual([stage[0] for stage in stages], ["audit-manifest", "prepare", "run-agent", "grade", "judge", "benchmark", "report"])
        self.assertEqual(stages[2][:3], ["run-agent", "--agent", "claude"])

    def test_default_outputs_sit_beside_the_checkout_in_both_layouts(self) -> None:
        write_skill(self.checkout / "skills" / "a skill")
        for evals in ((), ("--evals-dir", "evals")):
            for command in ("trigger", "run"):
                with self.subTest(evals=evals, command=command):
                    result = self.paid(command, "skills/a skill", *evals)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = self.output(command)
                    self.assertEqual(output.parent, self.runs_root / "a skill")
                    self.assertRegex(output.name, rf"^{command}-\d{{8}}-\d{{6}}-")
                    self.assertTrue(output.is_dir())
                    self.fake.log.unlink()

    def test_explicit_outputs_reach_the_harness_unchanged(self) -> None:
        for base in ("output with spaces", str(self.root / "absolute output")):
            for command, product in (("trigger", "trigger-matrix.json"), ("run", "tasks.jsonl")):
                out = f"{base} {command}"
                with self.subTest(out=out, command=command):
                    result = self.paid(command, "skills/example", "--out", out)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    stage = self.fake.arguments()[0 if command == "trigger" else 1]
                    self.assertEqual(stage[stage.index("--out") + 1], f"{out}/{product}")
                    self.assertTrue((self.checkout / out).is_dir())
                    self.fake.log.unlink()

    def test_a_manifest_path_that_starts_with_a_dash_reaches_the_harness_as_a_path(self) -> None:
        manifest_path = "./-h/example/shared-benchmark.json"
        trigger = self.paid("trigger", "skills/example", "--evals-dir=-h", "--out", "trigger output")
        self.assertEqual(trigger.returncode, 0, trigger.stderr)
        [matrix] = self.fake.arguments()
        self.assertEqual(matrix[0], manifest_path)
        self.fake.log.unlink()
        run = self.paid("run", "skills/example", "--evals-dir=-h", "--out", "run output", "--agent", "claude")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(
            [stage[:2] for stage in self.fake.arguments()],
            [
                ["audit-manifest", manifest_path],
                ["prepare", manifest_path],
                ["run-agent", "--agent"],
                ["grade", manifest_path],
                ["judge", manifest_path],
                ["benchmark", manifest_path],
                ["report", "--benchmark"],
            ],
        )

    def test_an_output_that_starts_with_a_dash_reaches_the_harness_as_a_path(self) -> None:
        trigger = self.paid("trigger", "skills/example", "--out", "./-results")
        self.assertEqual(trigger.returncode, 0, trigger.stderr)
        [matrix] = self.fake.arguments()
        self.assertEqual([argument for argument in matrix if "-results/" in argument], ["./-results/traces", "./-results/trigger-matrix.json"])
        self.assertTrue((self.checkout / "-results").is_dir())
        shutil.rmtree(self.checkout / "-results")
        self.fake.log.unlink()
        run = self.paid("run", "skills/example", "--out", "./-results", "--agent", "claude")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(
            [[argument for argument in stage if "-results/" in argument] for stage in self.fake.arguments()],
            [
                [],
                ["./-results/tasks.jsonl"],
                ["./-results/tasks.jsonl", "./-results/claude"],
                ["./-results/claude"],
                ["./-results/claude", "./-results/claude-judge.jsonl"],
                ["./-results/claude", "./-results/claude-judge.jsonl", "./-results/claude-benchmark.json"],
                ["./-results/claude-benchmark.json"],
            ],
        )
        self.assertTrue((self.checkout / "-results").is_dir())

    def test_an_output_that_cannot_be_created_fails_on_one_line(self) -> None:
        write(self.checkout / "afile", "")
        for command, stages in (("trigger", []), ("run", ["audit-manifest"])):
            with self.subTest(command=command):
                result = self.paid(command, "skills/example", "--out", "afile/sub")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertRegex(result.stderr, r"^skill-ci \S+ \(commit unknown\)\nskill-ci: output allocation failed: \[Errno 20\] Not a directory: 'afile/sub'\n$")
                self.assertEqual([stage[0] for stage in self.fake.arguments()], stages)

    def test_an_explicit_output_still_needs_a_selected_package(self) -> None:
        missing = rf"\[Errno 2\] No such file or directory: '(?:{re.escape(str(self.checkout))}/)?example'"
        for selection, error in (("example", missing), ("skills", "selected skill is not a package: skills")):
            for out in ("skills/example/runs", "elsewhere"):
                for command in ("trigger", "run"):
                    with self.subTest(selection=selection, out=out, command=command):
                        result = self.paid(command, selection, "--evals-dir", "evals", "--out", out)
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertRegex(result.stderr, rf"^skill-ci \S+ \(commit unknown\)\nskill-ci: output allocation failed: {error}\n$")
        self.assertEqual(self.fake.calls(), [])
        self.assertEqual(list(self.package.iterdir()), [self.package / "SKILL.md"])
        self.assertFalse((self.checkout / "elsewhere").exists())

    def test_a_symlink_loop_in_the_output_or_the_selection_fails_without_a_traceback(self) -> None:
        loop = self.checkout / "links" / "loop"
        loop.parent.mkdir()
        loop.symlink_to("loop")
        for selection, out in (("skills/example", "links/loop/sub"), ("links/loop", "elsewhere")):
            for command in ("trigger", "run"):
                with self.subTest(selection=selection, out=out, command=command):
                    result = self.paid(command, selection, "--out", out)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertRegex(result.stderr, rf"^skill-ci \S+ \(commit unknown\)\nskill-ci: output allocation failed: .*'({re.escape(str(self.checkout))}/)?links/loop(/sub)?'\n$")
        self.assertEqual(self.fake.calls(), [])
        self.assertFalse((self.checkout / "elsewhere").exists())

    def test_a_default_output_that_resolves_into_the_package_fails_before_any_harness_call(self) -> None:
        self.runs_root.symlink_to(self.package, target_is_directory=True)
        for command in ("trigger", "run"):
            with self.subTest(command=command):
                result = self.paid(command, "skills/example")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("pass --out with a directory outside the package", result.stderr)
        self.assertEqual(self.fake.calls(), [])
        self.assertEqual(list(self.package.iterdir()), [self.package / "SKILL.md"])

    def test_an_explicit_output_that_overlaps_the_skill_fails_before_any_harness_call(self) -> None:
        for out in ("skills/example/runs", "skills/example", "skills", "."):
            for command in ("trigger", "run"):
                with self.subTest(out=out, command=command):
                    result = self.paid(command, "skills/example", "--out", out)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("pass --out with a directory outside the package", result.stderr)
        self.assertEqual(self.fake.calls(), [])
        self.assertFalse((self.package / "runs").exists())

    def test_an_explicit_output_reached_through_a_symlink_is_judged_by_its_target(self) -> None:
        links = self.root / "links"
        links.mkdir()
        (links / "package").symlink_to(self.package, target_is_directory=True)
        (links / "skills").symlink_to(self.package.parent, target_is_directory=True)
        for out in (links / "package", links / "package" / "runs", links / "skills"):
            for command in ("trigger", "run"):
                with self.subTest(out=out, command=command):
                    result = self.paid(command, "skills/example", "--out", str(out))
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(f"skill-ci: output allocation failed: {out} overlaps the selected skill package", result.stderr)
        self.assertEqual(self.fake.calls(), [])
        self.assertEqual(list(self.package.iterdir()), [self.package / "SKILL.md"])

    def test_an_explicit_output_that_leaves_the_package_through_dot_dot_reaches_the_harness(self) -> None:
        links = self.root / "links"
        links.mkdir()
        (links / "package").symlink_to(self.package, target_is_directory=True)
        for out, landed in (
            ("skills/example/../example-runs", self.checkout / "skills" / "example-runs"),
            (str(links / "package" / ".." / "beside"), self.checkout / "skills" / "beside"),
        ):
            with self.subTest(out=out):
                result = self.paid("trigger", "skills/example", "--out", out)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.fake.arguments()[0][-1], f"{out}/trigger-matrix.json")
                self.assertTrue(landed.is_dir())
                self.fake.log.unlink()
        self.assertEqual(list(self.package.iterdir()), [self.package / "SKILL.md"])

    def test_an_output_spelled_in_another_case_still_overlaps_on_a_case_insensitive_filesystem(self) -> None:
        if not (self.checkout / "SKILLS").exists():
            self.skipTest("the filesystem is case-sensitive")
        for out in ("SKILLS/EXAMPLE/runs", "SKILLS/EXAMPLE", "SKILLS"):
            for command in ("trigger", "run"):
                with self.subTest(out=out, command=command):
                    result = self.paid(command, "skills/example", "--out", out)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(f"skill-ci: output allocation failed: {out} overlaps the selected skill package", result.stderr)
        installed = write_skill(self.runs_root / "example")
        for command in ("trigger", "run"):
            with self.subTest(default=True, command=command):
                result = self.paid(command, str(self.root / "CHECKOUT.EVAL-RUNS" / "example"))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("default output overlaps the selected skill package", result.stderr)
        self.assertEqual(self.fake.calls(), [])
        self.assertEqual(list(self.package.iterdir()), [self.package / "SKILL.md"])
        self.assertEqual(list(installed.iterdir()), [installed / "SKILL.md"])

    def test_root_and_absolute_skill_selections(self) -> None:
        write_skill(self.checkout)
        for selection, manifest_path, name in (
            (".", "evals/shared-benchmark.json", "checkout"),
            (str(self.package), f"{self.package}/evals/shared-benchmark.json", "example"),
        ):
            for command in ("trigger", "run"):
                with self.subTest(selection=selection, command=command):
                    result = self.paid(command, selection)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    first = self.fake.arguments()[0]
                    self.assertEqual(first[0] if command == "trigger" else first[1], manifest_path)
                    self.assertEqual(self.output(command).parent, self.runs_root / name)
                    self.fake.log.unlink()

    def test_a_nested_caller_writes_beside_the_repository_root(self) -> None:
        nested = self.checkout / "nested" / "caller"
        nested.mkdir(parents=True)
        result = self.paid("trigger", "../../skills/example", cwd=nested)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output("trigger").parent, self.runs_root / "example")

    def test_a_launcher_without_its_exec_bit_fails_before_any_output_or_harness_call(self) -> None:
        launcher = self.launchers / "codex-project-only"
        launcher.chmod(0o644)
        result = self.paid("trigger", "skills/example")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"skill-ci: launcher {launcher} is not an executable file", result.stderr)
        self.assertEqual(self.fake.calls(), [])
        self.assertFalse(self.runs_root.exists())
        claude_only = self.paid("run", "skills/example", "--agent", "claude", "--out", "o")
        self.assertEqual(claude_only.returncode, 0, claude_only.stderr)


if __name__ == "__main__":
    unittest.main()
