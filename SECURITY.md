# Security policy

This experimental controller supports supervised synthetic trials on the latest
default branch. Keep production data and untrusted repositories out of the trial.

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
- Preview cleanup first. Keep other operators from changing sandboxes during
  removal. Docker removes by name after a separate identity check.

## Reporting a problem

Use GitHub's private vulnerability reporting option in the Security tab when
available. Otherwise open an issue requesting a private contact channel without
disclosing the vulnerability. Share affected versions, impact and a minimal
synthetic reproduction privately. Omit credentials and raw trial records.

If a credential may have leaked, revoke it with its provider promptly and
review usage. Stopping a sandbox leaves its scoped credential in place.
