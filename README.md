# Agent Workflow

[![Controller tests](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml/badge.svg?branch=main)](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml)

Agent Workflow is an experimental macOS CLI that takes a public GitHub issue to a draft pull request. Codex edits a snapshot in Docker Sandboxes. The host handles Git and GitHub. You review the diff and decide whether to merge.

## The workflow

After [setting up a worker](#set-up-a-worker), trust a repository once and assign issues by number.

```sh
./agent add OWNER/REPO
./agent assign OWNER/REPO 7
./agent sync OWNER/REPO 7
```

For `add`, `assign` and `remove`, omit `OWNER/` to use the active GitHub CLI account on github.com. For example, `./agent assign my-site 7` assigns issue #7 in your own repository.

**Trust covers the entire repository.** Each explicit assignment can add, change, rename or delete files, including CI and deployment configuration. Pushing a branch can trigger builds before you review the PR. Use `--local-only` to inspect changes before pushing. Read the [security policy](SECURITY.md) before granting access.

## Set up a worker

1. Start Docker Sandboxes with the [pinned Codex kit](workflow.py) cached. Disable SSH agent forwarding and remove global GitHub and OpenAI credentials from Docker Sandboxes.
2. Run `./agent start --scoped-key`. Enter a dedicated OpenAI project key at the hidden prompt. **Model calls are billed.** The stopped worker retains its scoped key.
3. Let Codex finish the sample repair, then enter `/exit` for verification. Once the trial passes, run `./agent list` to see the worker. Setup selects it automatically if it is the only eligible worker.

For live assignments, authenticate `gh` and keep a trusted checkout beside `agent-workflow` with the same directory name as the GitHub repository. Configure a GitHub noreply email in the controller checkout. Automatic draft creation expects a successful Vercel preview.

## From assignment to review

`assign` checks the issue and pins the default branch commit. It sends the issue and tracked files to the worker, excluding Git history and uncommitted edits. A fresh sandbox applies the patch and checks whitespace. The host compares the staged and committed Git trees with that result before pushing from a separate worktree.

Once Vercel succeeds, the controller opens a draft PR. The description follows [Matt Pocock’s PR guidance](https://github.com/mattpocock/skills/blob/main/skills/engineering/pr/SKILL.md) with a change summary, before-and-after evidence, a review step and a **Merge Danger** footer covering rollback and impact. Worker-reported tests are separate from controller checks. Review the full diff and CI results yourself.

| Goal | Command |
| --- | --- |
| Check eligibility without starting work | `./agent assign OWNER/REPO ISSUE --dry-run` |
| Stop after local verification | `./agent assign OWNER/REPO ISSUE --local-only` |
| Find the saved patch and review history | `./agent review OWNER/REPO ISSUE` |
| Publish a verified change or recheck a pending preview without another model call | `./agent assign OWNER/REPO ISSUE --resume` |
| Check CI using the **PR number** | `./agent ci OWNER/REPO PR` |
| Refresh feedback and merge status using the **issue number** | `./agent sync OWNER/REPO ISSUE` |

### Respond to feedback

Plain `sync` classifies comments locally. Check a comment for sensitive information before using the displayed `--draft-reply ANCHOR` command. The sandbox sends that comment and project context to a model with tools disabled. Unchanged drafts are reused.

Review the draft before using `--approve-reply KEY`. This rechecks GitHub and posts one reply as the signed-in account. If posting is interrupted, check GitHub before retrying.

## Manage access and sandboxes

- `./agent remove OWNER/REPO` revokes local trust. It preserves the checkout, GitHub repository, PRs, worker and review history. It does not cancel running jobs. Use `add` to restore access or upgrade a legacy single-file setup.
- `./agent list --all` includes absent sandboxes. Successful verifiers are removed after evidence is saved. Failed verifiers remain available for troubleshooting. Local records live under `~/.agent-workflow`.
- `./agent review WORKER_ID` shows a worker’s trial record. New workers have names such as `codex-maple-691`. Once a new scoped worker passes, legacy `trial-*` workers stop accepting assignments.

## Try it offline

Run the same test suite as [GitHub Actions](.github/workflows/controller.yml) from the checkout root with Git and macOS system Python. No Docker daemon or API key is required.

```sh
./agent --help
/usr/bin/python3 -B -m unittest
```

[MIT license](LICENSE)
