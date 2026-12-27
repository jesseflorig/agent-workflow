# Agent Workflow

Run a supervised Codex trial on macOS. Codex fixes a broken résumé link in a disposable website, then a fresh Docker Sandbox checks the edit. The host keeps the results so you can review the run or resume after an interruption.

The demo uses a synthetic site. Live assignments require a host-approved single-file edit and a project-owned Python check pinned to the base commit. For approved GitHub issues, `./agent assign OWNER/REPO NUMBER` verifies the change, commits it in a separate worktree, pushes a preview branch and opens a draft PR after Vercel succeeds. It expects a trusted sibling checkout named after the repository and a GitHub noreply email configured in the controller.

Use `--dry-run` to check eligibility or `--local-only` to stop at review. Use `--resume` to publish an existing verified assignment or recheck a pending preview without another model call. The standalone `publish` command supports manually prepared commits.

## Try it offline

From the checkout root, use the system Python 3 to explore the CLI and run the tests. These commands need no Docker daemon or API key.

```sh
./agent --help
/usr/bin/python3 -B -m unittest
```

The Controller workflow runs the same offline suite on pull requests targeting `main` and pushes to `main`. Use `./agent ci OWNER/REPO PR` to check the current PR head. Missing, pending or unsuccessful check runs return a nonzero exit code. This reports GitHub check runs only.

## Run a live trial

Read the [security policy](SECURITY.md) first. You’ll need Docker Sandboxes running with the [pinned Codex kit](workflow.py#L20) cached, SSH agent forwarding disabled, and no global GitHub or OpenAI credentials in Docker Sandboxes.

```sh
./agent start --scoped-key
```

Enter a dedicated OpenAI project key at the hidden prompt. **API usage is billed.** Docker retains the key for that worker after it stops.

Use `./agent list` to see the repository, role, status and stable sandbox ID for each trial. Shared workers and synthetic checks show `-` in the repository column. Add `--all` to include absent sandboxes.

When Codex finishes, enter `/exit` to start verification. Use `./agent status` to find the trial ID and `./agent review TRIAL_ID` to inspect the result.

[MIT license](LICENSE)

## Review feedback

Run `./agent sync OWNER/REPO ISSUE` to classify PR comments, submitted reviews and active inline discussions locally. Routine sync uses local rules. Select a comment with the displayed `--draft-reply ANCHOR` command to request a paid GPT-5.4 mini draft inside the assignment sandbox. Check the comment for sensitive information first. The model receives the selected public text and a short profile summary with tools disabled. It cannot inspect the repository or earlier discussion. Unchanged drafts are reused locally.

Review the linked comment and draft before using the displayed `--approve-reply KEY` command. It rechecks GitHub and posts one reply as the signed-in account. If posting is interrupted, check GitHub before taking further action. A pending receipt blocks duplicate attempts.
