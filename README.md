# Agent Workflow

[![Controller tests](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml/badge.svg?branch=main)](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml)

A macOS CLI for taking a public GitHub issue to a draft PR. Trust a repository once, then assign issues to Codex in Docker Sandboxes. The host handles Git and GitHub. You review and merge.

## Try it offline

From the checkout root, run the CLI help and tests with Git and macOS system Python. No Docker daemon or API key is needed.

```sh
./agent --help
/usr/bin/python3 -B -m unittest
```

[GitHub Actions](.github/workflows/controller.yml) runs the same suite on pull requests targeting `main` and pushes to `main`.

## Run a supervised trial

Read the [security policy](SECURITY.md) first. Start Docker Sandboxes with the [pinned Codex kit](workflow.py#L20) cached, SSH agent forwarding disabled and no global GitHub or OpenAI credentials in Docker Sandboxes.

Run `./agent start --scoped-key` to try a disposable website repair. Enter a dedicated OpenAI project key at the hidden prompt. **Model calls are billed.** The worker retains its scoped key after stopping. When Codex finishes, enter `/exit` to start verification.

New workers get a persistent name such as `codex-maple-691`. Run `./agent list` to see each worker and its sandboxes, or `./agent review WORKER_ID` for the trial record. Add `--all` to the list command to include absent sandboxes.

Successful trial and issue verifiers are removed after verification evidence is saved. Failed verifiers remain available for troubleshooting. The controller keeps local records under `~/.agent-workflow`.

To replace a legacy `trial-*` worker, run `./agent start --scoped-key` and complete the trial. Once a new scoped worker passes, legacy workers stop accepting assignments. Reconfigure any profiles that reference the previous ID. Historical receipts stay readable. The previous sandbox and key remain until you explicitly close it.

## Work on a GitHub issue

Live assignments require a successful scoped trial and an authenticated GitHub CLI. Publication expects a trusted sibling checkout named after the repository, a GitHub noreply email configured in the controller and Vercel previews.

For `add`, `assign` and `remove`, you can use just `REPO` for the active GitHub CLI account on github.com. For example, `./agent assign my-site 7` uses that account as the owner. Use `OWNER/REPO` for organizations or another account.

**Trust the repository once.** Confirm the repository, branch and worker with `y`. Existing users can rerun setup to switch from a single-file profile.

```sh
./agent add OWNER/REPO
./agent assign OWNER/REPO ISSUE
```

Run `./agent remove OWNER/REPO` to revoke local trust immediately. The checkout, GitHub repository, PRs, worker and review history stay intact. Use `./agent add OWNER/REPO` to restore access.

Each explicit assignment can add, modify, rename or delete files across the repository. Codex receives the issue and a snapshot of the pinned commit without local edits or Git history. A fresh sandbox applies the patch and checks whitespace. Before pushing, the host compares the entire staged and committed Git tree with the verified result.

New repository-wide drafts follow [Matt Pocock’s PR guidance](https://github.com/mattpocock/skills/blob/main/skills/engineering/pr/SKILL.md). The editing run supplies a descriptive title, summary, before-and-after observations and a review step. The **Merge Danger** footer explains reversibility and who could be affected. Worker-reported tests appear separately from controller checks. If the worker output is unusable, the controller falls back to the issue title and changed files and marks unknown risks.

Review the full diff and CI results. Verification checks patch integrity and does not guarantee that project tests passed. Branch pushes may run CI and previews before review. See the [security policy](SECURITY.md) for details.

**By default, `assign` commits in a separate worktree, pushes a preview branch and opens a draft PR after Vercel succeeds.** Use this sequence to stop for local review. A dry run checks eligibility without granting approval.

```sh
./agent assign OWNER/REPO ISSUE --dry-run
./agent assign OWNER/REPO ISSUE --local-only
./agent review OWNER/REPO ISSUE
```

| Command | What it does |
| --- | --- |
| `./agent assign OWNER/REPO ISSUE --resume` | Publish a verified change or recheck a pending preview without another model call. |
| `./agent sync OWNER/REPO ISSUE` | Refresh PR feedback, checks and merge status on demand. |
| `./agent ci OWNER/REPO PR` | Check the current PR head. Missing, pending or unsuccessful GitHub check runs return a nonzero exit code. |

## Respond to feedback

Plain `sync` classifies comments locally. Check a comment for sensitive information before using the displayed `--draft-reply ANCHOR` command. The sandbox sends that comment and reviewed project context to the model with tools disabled. Unchanged drafts are reused.

Review the draft before using `--approve-reply KEY`. This rechecks GitHub and posts one reply as the signed-in account. If posting is interrupted, check GitHub before retrying.

[MIT license](LICENSE)
