# Review skills locally

Run `skill-ci review` from a repository or any of its worktrees. The command prints the active profile, private discussion file and loopback URL. Add `--open` to open your browser, or `--summary` to check the selection and exit. Stop a running viewer with Ctrl+C.

With no review configuration, Git repositories compare HEAD with the current working tree. The **browse** profile shows just the working files. New repositories without a first commit and ordinary skill directories start in **browse**. The viewer uses the repository's `skills_dir` when configured and otherwise looks under `skills/`. A plain directory containing a skill or skill folders also works. A script-only worktree with existing history can still open **Discussions**.

Review runs in the installed launcher so it can open older worktrees with pre-viewer pins. Repository checks and evaluations still use the pinned version.

The viewer compares Markdown files at matching relative paths. Use **Rebuild / reload** after editing a file, committing or regenerating an advisory snapshot. It rereads every source in the selected comparison, including uncommitted Markdown, and reports how many files changed. Branch refs resolve again. A pinned commit stays fixed. The viewer reloads comments and the saved advisory scan without running a scanner. A browser reload reads the active snapshot. Switching profiles also rebuilds the selected comparison.

## Choose up to three sources

Place a separate `.skill-review.toml` next to `.skill-ci.toml` or at the repository root. An explicit `--config PATH` also works when the viewer runs from another directory.

```toml
[review]
default = "changes"

[review.browse]
sources = ["local"]

[review.changes]
sources = ["head", "local"]

[review.upstream]
sources = ["upstream", "base", "local"]

[review.sources.local]
ref = "WORKTREE"
target = true

[review.sources.head]
ref = "HEAD"

[review.sources.upstream]
repo = "https://example.org/team/skills.git"
ref = "main"
path = "plugin/skills"

[review.sources.base]
repo = "."
ref = "v1.0.0"
base = true
```

Use the profile picker or pass `--profile browse`, `--profile changes` or `--profile upstream`. Replace the sample repository and tag with actual refs. Each profile lists one to three source names in display order.

| Option | Meaning |
| --- | --- |
| `repo` | Local repository path relative to the config, file URL, HTTPS URL or SSH URL. Defaults to the config directory. Use your Git credential helper. |
| `ref` | Local branch, tag, commit, HEAD or WORKTREE. The default WORKTREE reads local files, including untracked Markdown that Git does not ignore. It also works in a directory without Git. A remote needs an explicit Git ref. |
| `path` | Repository-relative directory, normally `skills`. Use `.` to review Markdown from the root. |
| `agents` | Optional extra directory mounted under `agents/` for files alongside a skill tree. |
| `target` | The source being reviewed. Defaults to the last column. Line comments, incoming references and commit links use this source. |
| `base` | Optional comparison baseline. Defaults to the other column for a pair or the middle column for three sources. Choose it explicitly when there is a common ancestor. No automatic merge or ancestry assumption is made. |

The viewer reads regular UTF-8 Markdown files up to 2 MiB each. It skips symlinks and node_modules. Resolve a remote using a temporary shallow Git fetch, or use `--repo upstream=../my-local-mirror` to read the same ref from a local clone. Repeat `--repo` for each mirror. Local paths stay out of shared profiles. Only the history present in a source is available for commit inspection. Use a local clone for deeper history.

## Share private discussions across worktrees

By default, the viewer stores `comments.json` under `~/.local/state/skill-ci/reviews/<repository-key>/`. Each profile has its own reviewed-file record. The key is a hash of the normalized Git origin, so SSH and HTTPS checkouts of the same remote share discussions. Without an origin, the viewer falls back to the common Git directory or the local folder. Configure a separate `--state-dir` to isolate an experiment. That flag replaces the private history selection unless you also supply `--comments`.

For existing history, create `~/.config/skill-ci/review.toml` once on your machine. The following example uses the same source and profile names as the shared configuration above. All fields are optional. The viewer honors `XDG_CONFIG_HOME` and `XDG_STATE_HOME`.

```toml
[repositories."github.com/team/project"]
default = "upstream"
comments = "~/reviews/project/comments.json"
advisories = "~/reviews/project/advisories.json"
fallback = "project-profiles.toml"

[repositories."github.com/team/project".mirrors]
upstream = "~/src/team-skills"
```

Use an existing comments file for the private mapping. A missing configured file raises an error to prevent a silent split in the history. Paths in the private mapping resolve relative to that file. The fallback is a local copy of the shared profile file for older branches where it does not exist. Relative repository paths **inside the fallback** resolve against the active checkout, so the target follows the current worktree. The current checkout's own profile file wins over the fallback. Explicit CLI options override the private settings.

## Read a change

- Search by path or text with `/`. Filter by file status, comments or review progress. Use `j` and `k` for files, and `n` and `p` for changed blocks.
- Choose **Preview** or press `v` for rendered Markdown. Use the expand control beside a source to read one column at full width. Local Markdown links can open other files in the same comparison. Remote images are suppressed.
- **References** lists incoming paths, links, skill calls and possible mentions in the target Markdown. A mention alone cannot establish execution.
- Click a target line number, or press `c` for a file comment. Keep reasoning in the reply. Enter space-separated commit hashes for actual implementation evidence. The viewer verifies ancestry against the loaded target revision. Open a hash to inspect its diff. A citation found in an old reply is labeled separately.
- Press `r` to mark a comparison reviewed. A change in any column invalidates that mark. Moved text can carry a comment to its new line. Ambiguous or removed text stays in **Discussions** with the original excerpt.
- Use **Export comments** for a local JSON copy. Discussion status alone has no effect on lint.

## Connect existing evidence

```sh
skill-ci review --profile upstream --comments /path/to/comments.json --advisories /path/to/advisories.json
```

An explicit comments file is a shared read/write store. The viewer accepts the Bench three-way comment array, preserves unrelated fields and checks for stale edits to the same discussion. Local viewer sessions coordinate updates. Avoid simultaneous writes from other programs. The legacy viewer's reviewed marks are initial hints only when the target text still matches. Profiles with the same target share the explicit comments and advisory files. Previously linked commits remain inspectable from sibling branches if the local repository has the objects. New links must be reachable from the selected target.

The advisory input is a read-only snapshot. The tool never runs a repository-provided scanner from the config. Each finding needs a stable unique ID, a rule ID and a path in the viewer. An optional `head` identifies the scanned commit. The viewer cannot infer whether uncommitted edits have changed since the scan. Regenerate after those edits.

```json
{
  "rules": {"G6": "Do required files still exist?"},
  "findings": [
    {"id": "missing-guide", "rule_id": "G6", "path": "demo/SKILL.md", "line": 8,
     "sr7_line": 8, "sr7_text": "Read the guide.", "message": "Check the guide path.",
     "recommendation": {"summary": "Link the guide.",
       "reason": "The caller needs the procedure at this step.",
       "before": "Read the guide.", "after": "Read [the guide](guide.md)."}}
  ]
}
```

Choose **With advisories** in Files or click an amber marker in Diff or Preview. The same thread appears in the Comments panel and in Advisories. **Show more lines** expands the surrounding source. Select the path to jump to the comparison. The viewer follows an exact line match or a unique move. It withholds the inline marker and decision buttons for changed or ambiguous text.

The scan producer can include a `recommendation` with a `summary` and optional `reason`, `before` and `after` text. Use `before` for the exact phrase being replaced. Omit the replacement for a suggested exception or validation step. For files outside the comparison, a snapshot can include `context` with a one-based `start` and an array of `lines`. The viewer does not open extra files from report paths.

**Accept** and **Decline** record the recommendation and choice in the private discussion. They leave the source, comment, reply, status and linked commits intact. **Undo decision** removes just that choice. A decision needs no typed comment. Use **Comment** for a different suggestion or an explanation. Without a recommendation, the warning remains open for discussion.

Choose **Edit proposal** beside proposed text to start with the suggested wording. **Accept with edits** saves your version alongside the original proposal and keeps your comment separate. Reopening the editor starts with your last accepted wording. **Restore original** resets the editor, and **Cancel** leaves the saved decision alone.

Keep the ID stable when lines move. A discussion whose ID disappears from the snapshot remains in **Past discussions**. Compare replies with committed changes before deriving a rule. Keep a valid alternative alongside a failing regression example. Behavior claims still require live evidence.

The server binds to 127.0.0.1 and serves the comparison to local clients. Keep it on a trusted machine. Do not publish the port or include private comments, snapshots or credentials in source control.

## Lint candidates

Run these commands in the target repository. Replace `ID` with a discussion ID from the list.

| Command | Effect |
| --- | --- |
| `skill-ci review --candidates` | List the current repository's discussions, rule IDs and evidence status. |
| `skill-ci review --candidates ID` | Inspect one decision and its file diffs. A rule ID groups cases for that criterion. |
| `skill-ci review --candidates ID --json` | Supply the evidence to a local reviewer. Output can contain private review text and source. |
| `skill-ci review --adopt ID` | Enable a local warning for an eligible discussion. |
| `skill-ci review --summary` | Show active warnings from adopted cases. Warnings leave the exit status successful. |
| `skill-ci review --withdraw ID` | Remove that warning and retain the discussion. |

**Lint candidate** on a discussion shows the original recommendation, accepted edits, comment, reply and evidence for that file. The analysis uses the target commit, even when the working tree contains an uncommitted fix. For an accepted edit without a link, it checks up to 30 later commits affecting the path since the recorded target revision. It also checks commit hashes in replies. **Review commit link** fills the Commits field for a matching change. Inspect the diff and save to confirm attribution. A status change or a hash in prose alone cannot enable a rule. Use **Rebuild / reload** after a commit or adoption.

**Eligible** means one explicitly linked commit in the target history replaced one line with another, the reviewed anchor matched, and the replacement survives at the target revision. An edited proposal takes precedence over its original wording. A changed proposal, ambiguous edit, missing commit or later conflicting change needs review. Declined proposals and historical exceptions stay separate. A scan may include a `lessons` object keyed by discussion ID with a `note`, `rules` array, `citations` array and `scope`. Scopes `keep`, `later`, `mixed`, `local` and `held` reserve the case for human interpretation.

Adoption writes a private record under the repository's review state in `adopted/`. Worktrees share it. Only the return of the removed line in the same Markdown file triggers the warning. Alternative wording is allowed. The warning remains active until withdrawn. No comments or private rules enter the repository, `skill-ci lint` or CI.

For a reusable check, compare supporting cases, exceptions and subsequent corrections with the committed changes. Identify the condition that mattered and add a failing example plus a valid alternative to the owning checker. Keep judgment calls in review and verify behavior with a live evaluation. Run `skill-ci lint` to exercise the configured lint checks and the repository's own test command for custom rules.
