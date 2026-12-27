# Security policy

This experimental controller supports supervised synthetic trials and assigned
repository-wide changes in public repositories. Keep production data and untrusted repositories out of the trial.

## Trust boundaries

- The host runs the controller, Docker Sandboxes CLI and GitHub CLI. Review
  the code before running it. Protect the host account and its local state.
- The worker can make outbound requests and use any API permissions granted
  to it. Use a dedicated, restricted project key and monitor usage. Global
  OAuth can grant access to other local sandboxes.
- A fresh verifier checks a bounded fixture. Preflight samples network and
  credential restrictions. Passing these checks cannot establish complete isolation.
- Host evidence under `~/.agent-workflow` can contain local paths and repository
  metadata. Keep it private. Inspect and redact any excerpts before sharing.
- Successful trial and assignment verifiers are disposable. After saving
  evidence the controller rechecks the stopped sandbox's workspace and
  Docker ID before removing it. Keep other operators from changing
  sandboxes during removal. Docker removes by name after a separate
  identity check. Preview manual cleanup before applying it.

## Repository trust

`./agent add REPO` saves the GitHub repository ID, name, default branch
and worker in `~/.agent-workflow/trusted/owner/repo.json`. Each explicit
assignment can edit any files, including CI workflows, deployment settings
and executable code. Older single-file approvals remain bound to their
original task. Rerun configuration to replace a legacy default for new work.

Review public issue text and tracked content for sensitive data before
assignment. Codex receives the issue and pinned tree with workspace tools
enabled. Treat issue text, project instructions and generated patches as
untrusted. The worker can run commands and use its scoped API access.
Its temporary checkouts may persist inside the retained sandbox.

A separate sandbox applies the patch to the pinned tree and checks whitespace.
The host checks the resulting tree before and after committing. These checks
do not establish correctness, test coverage or safety. Review the full PR.
Normal Git operations can run local hooks and filters. Use a trusted checkout.
Branch pushes can trigger CI and preview builds with access to secrets before
you review the PR. Use `--local-only` when you need to inspect changes first.

`./agent remove OWNER/REPO` replaces the local trust record with a revocation
marker. This blocks new assignments, saved approvals, publication and agent
replies until you run `./agent add OWNER/REPO` again. Read-only review and
sync remain available. Removal does not interrupt a running process, revoke
the worker key or undo remote changes. Use the full name to remove trust
offline.

## Reporting a problem

Use GitHub's private vulnerability reporting option in the Security tab when
available. Otherwise open an issue requesting a private contact channel without
disclosing the vulnerability. Share affected versions, impact and a minimal
synthetic reproduction privately. Omit credentials and raw trial records.

If a credential may have leaked, revoke it with its provider promptly and
review usage. Stopping a sandbox leaves its scoped credential in place.
