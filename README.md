# Agent workflow

An experimental macOS controller for supervised Codex exercises in Docker Sandboxes. The worker repairs a broken link in a synthetic website. A fresh sandbox verifies the result.

Use disposable data only. Read the [security policy](SECURITY.md) before granting API access. Start with the [offline tests](#local-tests) to try the controller without credentials.

Run the executable directly. It uses the system Python 3 standard library, Docker Sandboxes CLI and caffeinate. GitHub check capture uses the host GitHub CLI.

## Use an API key for one worker

Run `./agent start --scoped-key` or `./agent resume TRIAL_ID --scoped-key` from a Mac terminal. Use a dedicated OpenAI project key with appropriate permissions. API usage is billed to its project. Enter the key only at the hidden terminal prompt. Do not put it in chat, a command argument or the fixture.

Scoped mode persists for this trial. After preflight, the controller checks Docker's named credential store, reuses an existing entry or passes the new key through stdin to `sbx secret set openai --sandbox WORKER`. It checks that the entry exists. Successful API authentication is only demonstrated by a live Codex task. A different worker needs separate enrollment.

The controller refuses scoped trials with a global OpenAI entry. It checks the fresh verifier for an unexpected OpenAI entry before running its checks. Docker retains the worker credential across stops. Only assign a key to a worker you trust to use its API permissions. Stopping the trial does not revoke the key. Review `sbx secret rm --help` for removing the named entry when retiring a worker.

## Optional global OAuth

Run `./agent auth status` to check for a global OpenAI credential. This checks presence only. Exit 1 means none was found. Exit 2 indicates a command error.

To opt into shared OpenAI authorization, run `./agent auth login` on your Mac and complete the browser approval once. Docker Sandboxes v0.57 stores OAuth in the host keychain at global scope. Other local sandboxes can potentially use this authorization. The controller does not copy your Codex profile or save authentication output. It will leave any existing global OpenAI entry in place. Login times out after five minutes.

Use the normal start or resume command after authorization. Docker supplies the credential through its proxy. Confirm the worker can actually run a task before relying on credential reuse. If onboarding appears again, exit and check the host status. A cancelled sign-in with no edits does not consume a correction when Codex reports that it is signed out.

See [Docker Codex authentication](https://docs.docker.com/sandboxes-cli/agents/codex/).

## Run the synthetic trial

Use a host terminal with the approved Codex kit already cached, Docker Sandboxes running, host SSH forwarding disabled and no global GitHub service secret. Starting and resuming trials do not change global settings. The version tested in the earlier manual pilot was sbx v0.57.0.

```sh
./agent start --scoped-key
```

The controller creates a private directory under ~/.agent-workflow and prints its record path. Only a disposable fixture is mounted in the worker. Exit Codex with /exit after the task. The controller stops the worker and checks the exact HTML and original test in a fresh sandbox. It retains the stopped sandboxes and evidence. No repository, vault, publishing or cleanup actions are part of this command.

```sh
./agent status
./agent review TRIAL_ID
./agent resume TRIAL_ID
```

Replace TRIAL_ID with the ID from status. A paused run can resume after inspection. An interrupted worker reopens the same workspace, without a guarantee of conversation continuity. An interrupted verifier uses a fresh sandbox. After an interruption during creation, inspect the sandbox name before retrying. A duplicate name can block creation. For a correction, review the record and resume explicitly. Three completed attempts exhaust the trial. Security holds are terminal. Investigate before starting another trial.

The preflight checks policy decisions, host proxy denial evidence, public connectivity, a sibling marker, GitHub credential indicators and a rejected GitHub API request. It does not test every credential or destination. Do not put private inputs in the exercise. The CLI suppresses raw noninteractive output and records stage transitions outside the worker mount.

## Check evidence

```sh
./agent ci OWNER/REPO 123
./agent browser ./browser-results.json
```

CI reads GitHub check runs for the PR head and verifies that the head stayed fixed. It stores a separate JSON receipt. Empty, pending or unsuccessful results return a nonzero status. This does not certify branch protection, legacy commit statuses or eligibility to merge. The browser command validates an existing Pilot 1 capture. It does not start Chrome.

## Local tests

```sh
/usr/bin/python3 -B -m unittest -v
```

The suite runs the fixture shell test in temporary directories. It simulates Docker, interactive agents and GitHub. A live controller run remains necessary to verify CLI integration. Claude Code, real-repository assignments and automatic publication are outside this version.

## Verify key persistence after a stop

After a scoped trial passes, run `./agent reuse TRIAL_ID`. This runs one additional billed Codex assignment in the same synthetic workspace. It changes the link label to “Resume (PDF)” and retains the original href and test. It requires an existing worker credential and API-key login. It never prompts for or enrolls another key.

The follow-up uses noninteractive Codex execution, a new verifier and a separate reuse.json record. The first result remains in state.json and its verifier retains the first candidate. Use the same reuse command to continue a paused follow-up. Review shows both records. A completed follow-up cannot run again. This exercise does not approve reuse across unrelated repositories or trust boundaries.

## Check concurrent isolation

Run `./agent parallel TRIAL_ID` after a scoped trial passes. This starts the existing worker and a fresh peer using the cached kit with two CPUs and 2 GiB for the peer. It adds no credentials. Both run security preflight. The OpenAI models endpoint must return 401 for the peer and 200 for the primary through the configured HTTPS proxy. A key without model-list permission cannot establish this positive control.

The jobs check for visibility of the other workspace, run the shell test, and hold a four-second window to measure overlap using sandbox clocks. Only the peer fixes its own synthetic link. This measures concurrent shell execution, not simultaneous model inference or capacity. Both workers stop after the check. Each invocation retains a peer and its own result.json under the trial directory. Review incomplete results before running again.

## Rehearse recovery after a saved edit

Run `./agent recover TRIAL_ID` after the scoped label follow-up passes. The worker adds a download attribute to the synthetic link using a billed Codex call. The controller records the edit digest in recover.json and sends itself SIGINT once, after the model exits and before the worker test. An exit of 130 at this checkpoint is expected. The worker stops and the verification budget stays intact.

Run the same command again. The controller repeats preflight and checks the saved digest and API login. It skips generation for an intact checkpoint, runs the worker test, then verifies the exact edit with a fresh sandbox. A changed checkpoint halts recovery. This exercise covers a handled interruption between generation and testing. It does not establish recovery during generation or after a hard kill.

## Retire a trial

Run `./agent list` to compare host records with Docker without starting a sandbox.
Use `./agent stop TRIAL_ID` to stop running trial sandboxes and retain credentials.
The controller takes the trial lock for stop and close. Interrupt an active controller
first and wait for it to exit.

Run `./agent close TRIAL_ID` to preview the worker, verifiers and peers.
Before removal, save anything needed from inside the sandboxes and ensure nobody
else is operating them. Docker removes by name, so the final identity check and
removal are separate operations.

Only after approving permanent removal, run `./agent close TRIAL_ID --apply`.
This requires stopped sandboxes and removes their Docker state and scoped secrets.
It leaves host workspaces, evidence and any retained Docker volumes in place.
Revoke the provider key separately if retiring it. Once cleanup begins, the
trial cannot resume. Retry an interrupted close with the same command.
Use `./agent review TRIAL_ID` to inspect the retained lifecycle history.

## Keep the worker for another assignment

Run `./agent prune TRIAL_ID` to preview verifier and peer cleanup. The worker
is marked separately and keeps its scoped credential. Check the target list
and save any sandbox-only files before approving permanent removal.
Run `./agent prune TRIAL_ID --apply` to remove those stopped targets and
their scoped secrets. Avoid other Docker operations during cleanup because
Docker removes by name. Host evidence and workspaces remain. Retry the same
command after interruption. Pruning leaves the trial open for follow-up work.

## License

[MIT](LICENSE)
