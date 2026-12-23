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
| `base` | Comparison baseline. Defaults to the other column for a pair or the middle column for three sources. If the middle column is the target, set `base = true` on one of the other two sources. Choose it explicitly when there is a common ancestor. No automatic merge or ancestry assumption is made. |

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

## Open comments on changed files

Run `skill-ci check` to see which changed files still have open comments. The installed launcher reads the same private history as the viewer, even when the repository pins an older version for checks. If the history is missing or unreadable, the launcher stays silent.

For example, editing a file with two open comments writes one warning to standard error.

```text
skill-ci: warning: skills/demo/SKILL.md: 2 open review comments
```

The count includes comments with text and no recorded status. An edit anywhere in the file counts. A reply alone leaves a comment open. To close it, open `skill-ci review` and choose **Resolve** on the discussion. Resolved threads and proposal decisions without a comment do not count.

A full local check compares the working tree with HEAD and includes untracked files that Git does not ignore. `skill-ci check --fast` uses staged changes only.

On GitHub Actions, a full check uses the merge base with the pull request's base commit or the push event's `before` commit. If the checkout lacks the required history, the launcher checks local changes only. It never fetches commits for this warning.

The warning leaves the check count and exit status unchanged. The launcher keeps comment text and replies out of logs. Keep private history off shared runners. A runner without that history skips the warning.

## Read a change

- Read the dots beside each file in pane order, skipping the base. In a three-way comparison with a center base, the first dot compares the left pane to the center and the second compares the right pane to the center. Gold means changed, green means new, gray means identical and a dashed ring means missing. Hover for the source names. **All files** includes files absent from the target.
- Search by path or text with `/`. Filter by file status, comments or review progress. Use `j` and `k` for files, and `n` and `p` for changed blocks.
- In **Files** or **Discussions**, set **Comments** to **Open** (blue), **Resolved** (green) or **All** (the default). Pair **With comments** and **Open** to find files with outstanding discussions. The selection follows you between tabs and stays in the URL on reload.
- A blue file count or line marker means at least one visible comment is open. Green means all visible comments there are resolved. **Needs review** appears under **Open** when a watched file changes. Active advisories remain available in every view.
- Choose **Resolve** or **Reopen** on a discussion or a preview comment. The viewer saves immediately. If the new status falls outside the filter, the discussion disappears from the list.
- Choose **Next open** or press `]` to visit each open comment. Press `[` to go back. Navigation wraps within the filtered list. **Files** starts in the current file and opens the discussion panel. **Discussions** follows the result order and includes notes on missing files.
- Choose **Preview** or press `v` for rendered Markdown. Use the expand control beside a source to read one column at full width. Local Markdown links can open other files in the same comparison. Remote images are suppressed.
- In the target preview, use **+** beside a block to add a comment. For a block with multiple lines, select the source line. Comments and replies appear beside their text. Choose **Edit** to revise them. **File and unplaced comments** holds file-wide notes and comments that no longer map to a rendered block.
- **References** lists incoming paths, links, skill calls and possible mentions in the target Markdown. A mention alone cannot establish execution.
- Click a target line number, or press `c` for a file comment. Keep reasoning in the reply. Enter space-separated commit hashes for actual implementation evidence. The viewer verifies ancestry against the loaded target revision. Open a hash to inspect its diff. A citation found in an old reply is labeled separately.
- Press `r` to mark a comparison reviewed. A change in any column invalidates that mark. Moved text can carry a comment to its new line. Ambiguous or removed text stays in **Discussions** with the original excerpt.
- Expand **Resolution history** on a discussion or preview note to see when someone resolved or reopened it. The viewer shows changes in order, in your local time. It starts recording with the first status change you save in this version. Older discussions keep their current status without an estimated date.
- **Export comments** saves every discussion to a local JSON file, including those hidden by filters. Discussion status alone has no effect on lint.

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

For a reviewed Markdown warning, choose **Resolve as exception** in the discussion status menu. **Resolved** alone closes the discussion. An exception also removes the warning from the active count, amber markers and review summary. Find it in **Advisories → Resolved exceptions**. Expand **Watched files** to see its scope. Choose **Reopen** to remove the exception and restore the warning.

The private discussion stores content hashes for the target file and direct callers identified by Markdown links, file paths or skill tokens in the target comparison. Prose mentions are excluded. **Rebuild / reload** checks those files and the set of callers. A changed file or an added or removed caller brings the warning back for review and lists the affected paths. Unrelated commits and changes in comparison columns leave the exception intact. Editing a reply preserves the previous hashes. For **Needs review**, use the editor. Choose **Renew exception** to accept a changed context or **Open** to remove the exception. The scanner and CI are unchanged.

Keep the ID stable when lines move. If an ID disappears from the snapshot, its discussion stays in **Past discussions** or **Resolved exceptions**. Compare replies with committed changes before deriving a rule. Keep a valid alternative alongside a failing regression example. Behavior claims still require live evidence.

The server binds to 127.0.0.1 and serves the comparison to local clients. Keep it on a trusted machine. Do not publish the port or include private comments, snapshots or credentials in source control.

## Lint candidates

The viewer requires a text discussion ID for lint candidates. You can still edit, resolve and reopen imported discussions with numeric IDs.

The **Lint candidates** tab counts reusable proposals ready for review. **Advisories** counts current findings. A committed edit supplies evidence for a proposal. The reviewer decides which behavior should generalize, where the check belongs and how to distinguish a violation from a valid alternative.

Use **Needs design** to draft a rule from a verified change. **Edit proposal** starts with all the current fields filled in. Saving a revision returns it to draft, including after approval. **Approve for implementation** records the plan privately. **Reject** sets it aside and **Reopen** restores the draft. If the source proposal, discussion or evidence changes, **Needs review** retains the saved decision for comparison.

Run these commands in the target repository. Replace `ID` with a discussion ID from the list.

| Command | Effect |
| --- | --- |
| `skill-ci review --candidates` | List the current repository's discussions, rule IDs and evidence status. |
| `skill-ci review --candidates ID` | Inspect one decision and its file diffs. A rule ID groups cases for that criterion. |
| `skill-ci review --candidates ID --json` | Supply the evidence to a local reviewer. Output can contain private review text and source. |
| `skill-ci review --approve ID` | Record approval for implementation. The old `--adopt` spelling is an alias. |
| `skill-ci review --summary` | Show current findings including any legacy warnings. Warnings leave the exit status successful. |
| `skill-ci review --withdraw ID` | Clear a saved decision and edits or a legacy warning. Retain the discussion. |

**Lint candidate** on a discussion shows the original recommendation, accepted edits, comment, reply and evidence for that file. The analysis uses the target commit, even when the working tree contains an uncommitted fix. For an accepted edit without a link, it checks up to 30 later commits affecting the path since the recorded target revision. It also checks commit hashes in replies. **Review commit link** fills the Commits field for a matching change. Inspect the diff and save to confirm attribution. A status change or a hash in prose alone cannot enable a rule. Use **Rebuild / reload** after a commit or adoption.

**Eligible** requires a complete proposal and a verified change in the target history. Normally one explicitly linked commit replaces a single reviewed line and the change survives at the target revision. An edited suggestion takes precedence over its original wording. Curated proposals may also identify a multi-line replacement by full linked commit and matching review anchor. Ambiguous edits, missing commits and later conflicting changes need separate evidence review. Declined proposals and historical exceptions stay separate.

A scan may include a `lessons` object keyed by discussion ID with a `note`, `rules` array, `citations` array and `scope`. Scopes `keep`, `later`, `mixed`, `local` and `held` reserve the case for human interpretation. To seed a proposal, add the full `commit` and a `rule` object to its lesson. Each field is plain text up to 2,000 characters.

| Fields | What to supply |
| --- | --- |
| `title`, `principle` | A short name and the reusable condition to flag. |
| `level`, `applies`, `exceptions` | The owning layer, affected callers and legitimate alternatives. |
| `method`, `owner` | Choose static lint, review or behavioral evaluation and name the responsible implementation files. |
| `coverage`, `implementation` | Existing checks and the smallest testable change. |
| `fail`, `pass` | One violation and one valid example using independent wording. |

Saved decisions live under the repository's private review state in `adopted/`. Worktrees share this state. Existing line warnings continue until withdrawn. Approving a proposal never creates a line warning, edits a repository, executes snapshot instructions or changes CI. Inspect the approved plan with `skill-ci review --candidates ID --json`. Implement and test the check separately in the owning project. Keep judgment calls in review and verify behavior with a live evaluation.
