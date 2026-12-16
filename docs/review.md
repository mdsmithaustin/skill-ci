# Review skills locally

Run `skill-ci review --open` from the root of a repository with a `skills/` directory. Without `--open`, the command prints a loopback URL. Use `--summary` to check the selection and exit. Stop a running viewer with Ctrl+C.

The viewer compares Markdown files at matching relative paths. Reading Git objects leaves your current checkout, branches and index alone. Use **Refresh** after editing a file, committing or regenerating an advisory snapshot. A browser reload reads the active snapshot. Switching profiles changes the comparison without restarting the server.

## Choose up to three sources

Place a separate `.skill-review.toml` next to `.skill-ci.toml` or in the current directory. An explicit `--config PATH` also works when the viewer runs from another directory. Use a skill-ci build containing the review command. Older pinned releases do not have it.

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

An explicit comments file is a shared read/write store. Use a copy for experiments. The viewer accepts the Bench three-way comment array, preserves unrelated fields and checks for stale edits to the same discussion. Avoid simultaneous writes from other programs. The legacy viewer's reviewed marks are used as initial hints only when the target text still matches. New marks and default comments live under `~/.local/state/skill-ci/reviews/`, scoped by config and profile. Override the root with `--state-dir`. Profiles with the same target share the explicit comments and advisory files.

The advisory input is a read-only snapshot. The tool never runs a repository-provided scanner from the config. Each finding needs a stable unique ID, a rule ID and a path in the viewer. An optional `head` identifies the scanned commit. The viewer cannot infer whether uncommitted edits have changed since the scan. Regenerate after those edits.

```json
{
  "rules": {"G6": "Do required files still exist?"},
  "findings": [
    {"id": "missing-guide", "rule_id": "G6", "path": "demo/SKILL.md", "line": 8,
     "sr7_line": 8, "sr7_text": "Read the guide.", "message": "Check the guide path."}
  ]
}
```

Keep the ID stable when lines move. A discussion whose ID disappears from the snapshot remains in **Past discussions**. Compare replies with committed changes before deriving a rule. Keep a valid alternative alongside a failing regression example. Behavior claims still require live evidence.

The server binds to 127.0.0.1 and serves the comparison to local clients. Keep it on a trusted machine. Do not publish the port or include private comments, snapshots or credentials in source control.
