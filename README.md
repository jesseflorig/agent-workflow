# Agent Workflow

Run a supervised Codex trial on macOS. Codex fixes a broken résumé link in a disposable website, then a fresh Docker Sandbox checks the edit. The host keeps the results so you can review the run or resume after an interruption.

The demo uses a synthetic site. An experimental assignment mode also checks GitHub issues and can produce a local patch for an approved gradient, footer Source link, or résumé label change. Only the explicit `publish` command pushes a verified local commit to a GitHub preview branch and opens a draft PR after Vercel reports success. Use `publish --dry-run` to check it first.

## Try it offline

From the checkout root, use the system Python 3 to explore the CLI and run the tests. These commands need no Docker daemon or API key.

```sh
./agent --help
/usr/bin/python3 -B -m unittest
```

## Run a live trial

Read the [security policy](SECURITY.md) first. You’ll need Docker Sandboxes running with the [pinned Codex kit](workflow.py#L20) cached, SSH agent forwarding disabled, and no global GitHub or OpenAI credentials in Docker Sandboxes.

```sh
./agent start --scoped-key
```

Enter a dedicated OpenAI project key at the hidden prompt. **API usage is billed.** Docker retains the key for that worker after it stops.

When Codex finishes, enter `/exit` to start verification. Use `./agent status` to find the trial ID and `./agent review TRIAL_ID` to inspect the result.

[MIT license](LICENSE)
