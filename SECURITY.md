# Security policy

This experimental controller supports supervised synthetic trials and approved
single-file changes in public repositories. Keep production data and untrusted repositories out of the trial.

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

## Project checks

Review the verifier and its SHA-256 before approving a task. The controller reads
the script from the pinned base and runs it in a fresh verifier without an OpenAI
or GitHub credential. The verifier can reach public networks. A malicious or
incorrect check can falsely claim success. Keep the check separate from the
editable file. Never use a candidate-supplied check or copy issue text into an
approval without review.

Only approve a trusted local checkout for publication. Normal Git operations
can run local hooks and filters. By default a successful assignment pushes a
preview branch. Use `--local-only` when manual review is needed first.

## Repository trust and defaults

`./agent configure REPO` saves the GitHub repository ID, name, default branch
and worker in `~/.agent-workflow/trusted/owner/repo.json`. Trust alone never
authorizes an edit. New policies require the matching trust record. Older
profiles retain their original scope until replaced.

Choosing `readme` explicitly grants permission for one limited wording edit
per README assignment. The controller pins its own `readme_check.py` by
SHA-256, checks the candidate locally and runs the pinned verifier in a
fresh sandbox. It compares the original and candidate using conservative
text rules. It cannot establish factual accuracy or test site behavior.

A default in `~/.agent-workflow/profiles/owner/repo.json` (lowercase) grants
standing approval for future explicit assignments on the named branch. Only
configure a check that independently rejects unsafe or unrelated changes.
Source contents can change across commits. Each run pins the current base,
source and issue. The verifier hash must still match the reviewed profile.

Review the public issue for sensitive information before invoking `assign`.
The default sends the title and body as untrusted data to a tool-free model.
Automated screening can miss sensitive content. The controller keeps issue
text out of approval records. A passing check does not prove the edit solves
the issue. Review the preview and patch before merging.

Move the profile outside the profiles directory to disable it for new work.
This does not cancel running jobs or revoke separate manual approvals.
Review any pending publication separately. To change the default, move the
old profile aside and rerun setup for the desired policy.

## Reporting a problem

Use GitHub's private vulnerability reporting option in the Security tab when
available. Otherwise open an issue requesting a private contact channel without
disclosing the vulnerability. Share affected versions, impact and a minimal
synthetic reproduction privately. Omit credentials and raw trial records.

If a credential may have leaked, revoke it with its provider promptly and
review usage. Stopping a sandbox leaves its scoped credential in place.
