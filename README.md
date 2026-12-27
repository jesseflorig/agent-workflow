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

New workers get a persistent name such as `codex-maple-691`. Run `./agent list` to see each worker and its sandboxes, or `./agent review WORKER_ID` for the trial record. Add `--all` to the list command to include absent sandboxes.

Successful trial and issue verifiers are removed after verification evidence is saved. Failed verifiers remain available for troubleshooting. The controller keeps local records under `~/.agent-workflow`.

To replace a legacy `trial-*` worker, run `./agent start --scoped-key` and complete the trial. Once a new scoped worker passes, legacy workers stop accepting assignments. Reconfigure any profiles that reference the previous ID. Historical receipts stay readable. The previous sandbox and key remain until you explicitly close it.

## Work on a GitHub issue

Live assignments require a successful scoped trial and an authenticated GitHub CLI. Publication expects a trusted sibling checkout named after the repository, a GitHub noreply email configured in the controller and Vercel previews.

For `assign` and `configure`, you can use just `REPO` for the active GitHub CLI account on github.com. For example, `./agent assign my-site 7` uses that account as the owner. Use `OWNER/REPO` for organizations or another account.

**Trust a repository.** Confirm the public repository, default branch and worker with `y`. Press Enter to cancel. This step saves a local preference without granting edit permissions or starting a worker.

```sh
./agent configure OWNER/REPO
```

**Assign an issue.** The first assignment guides you through a reusable edit policy. Choose a file in the repository and a project check already on the default branch. Review the scope and verifier at the displayed commit. Type `approve` to save the policy and run the assignment. To approve the policy separately, use `./agent configure OWNER/REPO --policy`.

For later issues in scope, run one command and review the resulting draft PR.

```sh
./agent assign OWNER/REPO ISSUE
```

The default authorizes one worker, file, edit mode and pinned Python check across commits on that branch. The controller sends the public issue title, body and scoped source to a paid sandboxed model with tools disabled. It enforces a bounded append or the configured exact replacement and runs the project check before publication. A changed verifier stops the run.

An existing manual approval takes precedence. Without an approval or default, an interactive terminal prompts for a one-off assignment. See the [security policy](SECURITY.md) for scope and revocation.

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
