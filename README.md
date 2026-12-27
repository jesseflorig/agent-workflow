# Agent Workflow

[![Controller tests](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml/badge.svg?branch=main)](https://github.com/jesseflorig/agent-workflow/actions/workflows/controller.yml)

A macOS CLI for taking a public GitHub issue from a supervised Codex assignment to a verified draft PR. Codex edits one approved file in Docker Sandboxes. A fresh sandbox runs the project's check. The host handles Git and GitHub. You review and merge.

The pilot supports one top-level text file per assignment, with either an exact replacement or a bounded append. A host approval pins the issue, base commit, edit scope and [project-owned Python check](task_spec.py).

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

Use `./agent list` to see repository, role, status and sandbox ID grouped by trial. Add `--all` to include absent sandboxes. Use `./agent review TRIAL_ID` to inspect a trial.

## Work on a GitHub issue

Live assignments require a successful scoped trial, an authenticated GitHub CLI and a host approval in `~/.agent-workflow/approvals/<content_sha256>.json` matching the [assignment checks](assignment.py). Publication expects a trusted sibling checkout named after the repository, a GitHub noreply email configured in the controller and Vercel previews.

Start in an interactive terminal with the target file and project check already on the default branch.

```sh
./agent assign OWNER/REPO ISSUE
```

For a new assignment, choose a worker, file, Python check and edit mode. Enter the task instructions and PR details. Review the displayed scope, source and check at the pinned commit. Type `approve` to save approval and start work in the same command. Any other answer cancels. Existing matching approvals run without a new prompt.

For multiline replacements, additional assets or a separate review, use `--prepare FILE CHECK`, edit the printed JSON draft and run `--approve-draft ID` before assigning. These two options never start a worker.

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
