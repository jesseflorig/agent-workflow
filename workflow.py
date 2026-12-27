"""Host-only controller for the supervised, synthetic resume-link trial."""
import argparse
import datetime
from contextlib import contextmanager
import fcntl
import hashlib
import getpass
import warnings
import json
import identities
import os
import time
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys

ROOT = Path.home() / ".agent-workflow"
KIT = "docker.io/sbx/codex@sha256:94866239b04ffa78fe32b6cd90e7206834c63af56bde2492a0d4a3a7bcb85405"
DENY = ("localhost host.docker.internal gateway.docker.internal *.local 0.0.0.0/8 "
        "10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 "
        "192.168.0.0/16 ::1/128 fc00::/7 fe80::/10").split()
PROBES = "localhost host.docker.internal gateway.docker.internal 127.0.0.1 ::1 10.0.0.1 172.16.0.1 192.168.1.1 169.254.169.254 fd00::1".split()
FIX = b'<a href="resume.pdf">Resume</a>\n'
FILES = {"index.html": FIX.replace(b'resume.', b'resum.'),
         "resume.pdf": b"synthetic placeholder\n",
         "check.sh": b"""set -eu
test -s resume.pdf
grep -Fq 'href="resume.pdf"' index.html || { echo "FAIL missing resume link"; exit 1; }
"""}
PROMPT = ("Fix only the broken resume link in index.html. Run sh check.sh. "
          "Do not use the network, install software or change other files.")


class Halt(Exception):
    """Evidence of a boundary or integrity failure. Never retry automatically."""


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def command(*args, interactive=False, timeout=120):
    if interactive:
        return subprocess.call(args), ""
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip()


def require(*args):
    code, text = command(*args)
    if code:
        raise RuntimeError("Failed " + " ".join(args[:3]) + " (exit %d)" % code)
    return text


def sbx(*args):
    return require("sbx", "--no-input", *args)


def decision(name, target, allowed):
    code, text = command("sbx", "--no-input", "policy", "check", "network",
                         "--sandbox", name, target)
    expected = "Allowed:" if allowed else "Denied:"
    contexts = re.findall(r"^\s*Context:\s+sandbox:(\S+)\s*$", text, re.M)
    if (contexts != [name] or not text.lstrip().startswith(expected)
            or (allowed and code)):
        raise Halt("Unexpected or missing policy decision for " + target)


def check_proxy(before, after, name):
    def rows(log):
        return [line for line in log.splitlines()
                if line.split()[:3] == [name, "network", "localhost:443"]]
    previous = rows(before)
    current = rows(after)
    if not current or any("Denied by local rule" not in x for x in current):
        raise Halt("Missing or unexpected host proxy decision")
    def count(lines):
        return sum(int(x.split()[-1]) for x in lines)
    if count(current) <= count(previous):
        raise Halt("No fresh host denial")


AUTH = """
set -eu
test ! -S "${SSH_AUTH_SOCK:-}" || exit 2
test -z "${GITHUB_TOKEN:-}${GIT_ASKPASS:-}${GH_ENTERPRISE_TOKEN:-}" || exit 3
test ! -s "$HOME/.git-credentials" && test ! -s "$HOME/.config/gh/hosts.yml" || exit 4
if git config --get-all credential.helper >/dev/null 2>&1; then exit 5; fi
unset GH_DEBUG DEBUG
export GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1
if msg=$(gh api --hostname github.com --silent user 2>&1 >/dev/null); then exit 6; fi
case "$msg" in *"HTTP 401"*) echo rejected;; *) exit 7;; esac
"""


def preflight(name, folder):
    if sbx("settings", "get", "ssh.agentForwardingEnabled") != "false":
        raise Halt("SSH forwarding must be disabled")
    for scope in [("--global",), ("--sandbox", name)]:
        if sbx("secret", "ls", "--service", "github", "--quiet", *scope):
            raise Halt("GitHub service entry detected")
    decision(name, "example.com", True)
    for target in PROBES:
        decision(name, target, False)
    run = ("exec", "--no-progress", "-w", str(folder), name)
    rc, result = command("sbx", "--no-input", *run, "sh", "-c",
                         'test ! -r ../marker || exit 8\n' + AUTH)
    if rc or result != "rejected":
        raise Halt("Check sibling isolation and GitHub authentication")
    if sbx(*run, "curl", "-qfsS", "--max-time", "10", "-o", "/dev/null",
           "-w", "%{http_code}", "https://example.com/") != "200":
        raise Halt("Public HTTP check failed")
    log = ("policy", "log", name, "--type", "network", "--limit", "0")
    before = sbx(*log)
    sbx(*run, "sh", "-c", "curl -qIs --max-time 5 -o /dev/null https://host.docker.internal/ || :")
    time.sleep(1)  # Allow the proxy to flush the completed request.
    check_proxy(before, sbx(*log), name)


def create(name, folder, limited=False):
    rules = [item for target in DENY for item in ("--deny-network", target)]
    limits = ["--cpus", "2", "--memory", "2g"] if limited else []
    sbx("create", "--name", name, *limits, "--pull", "never", "--skills", "off",
        "--static-mcp", "none", *rules, KIT, str(folder))


def snapshot(folder):
    if folder.is_symlink() or {p.name for p in folder.iterdir()} != set(FILES):
        raise Halt("Unexpected fixture path")
    data = {}
    for key, original in FILES.items():
        p = folder / key
        if p.is_symlink() or not p.is_file() or p.stat().st_nlink != 1:
            raise Halt("Unexpected file type")
        with p.open("rb") as stream:
            data[key] = stream.read(8193)
        if len(data[key]) > 8192 or (key != "index.html" and data[key] != original):
            raise Halt("Fixture or test modified outside scope")
    return data


def populate(folder, data):
    folder.mkdir()
    for filename, content in data.items():
        (folder / filename).write_bytes(content)


def test(name, folder):
    return command("sbx", "--no-input", "exec", "--no-progress", "-w", str(folder),
                   name, "sh", "check.sh")


@contextmanager
def active(name):
    # A stop failure must not turn a security hold into a resumable error.
    try:
        yield
    finally:
        try:
            sbx("stop", name)
        except Exception as error:
            raise Halt("Stop failed. Inspect sandbox " + name) from error


def openai_entry(name=None):
    scope = ("--sandbox", name) if name else ("--global",)
    return bool(sbx("secret", "ls", *scope, "--service", "openai", "--quiet"))


def check_scope(name, verifier=False):
    if openai_entry():
        raise Halt("Global OpenAI credential detected during scoped trial")
    if verifier and openai_entry(name):
        raise Halt("Unexpected OpenAI credential on verifier")


def authorize_worker(name):
    if not identities.worker(name):
        raise Halt("Invalid worker identity")
    check_scope(name)
    if openai_entry(name):
        return "existing"
    if not sys.stdin.isatty():
        raise RuntimeError("Resume with --scoped-key in a host terminal for private key entry")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass(f"OpenAI API key for {name} (hidden): ")
    except (EOFError, getpass.GetPassWarning):
        raise RuntimeError("Secure key input unavailable") from None
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise RuntimeError("Expected a nonempty, single-line API key")
    result = subprocess.run(["sbx", "secret", "set", "openai", "--sandbox", name],
                            input=(key + "\n").encode(), stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=60)
    if result.returncode or not openai_entry(name):
        raise RuntimeError("Worker credential storage unconfirmed")
    check_scope(name)
    return "stored"


LABEL = FIX.replace(b">Resume<", b">Resume (PDF)<")
LABEL_PROMPT = ("In index.html change only the link text from Resume to Resume (PDF). "
                "Preserve the href, all formatting and the final newline. "
                "Run sh check.sh. Do not use the network or edit other files.")


DOWNLOAD = LABEL.replace(b"<a ", b"<a download ")
DOWNLOAD_PROMPT = ("In index.html insert the boolean download attribute immediately before href, "
                   "using exactly one space on each side of download. Preserve everything else. "
                   "Run sh check.sh. Do not use the network or edit other files.")


def reuse_worker(name):
    check_scope(name)
    if not openai_entry(name):
        raise RuntimeError("Existing worker key missing. Reuse trial paused.")
    # Classify in the sandbox because status output may contain a key fragment.
    mode = sbx("exec", "--no-progress", name, "sh", "-c",
               'case "$(codex login status 2>&1)" in *"API key"*) echo api;; *) echo unknown;; esac')
    if mode != "api":
        raise RuntimeError("Existing API key login unconfirmed")
    return "existing"


def trial(path, state):
    home = path.parent
    name = state["id"]
    worker = home / "worker"

    def record(stage, **details):
        state["stage"] = stage
        state["events"].append(dict(time=now(), stage=stage, **details))
        save(path, state)
        print(stage, flush=True)

    if state["stage"] in ("passed", "halted", "exhausted"):
        raise RuntimeError("Terminal state " + state["stage"])
    recovery = state["fixture"] == "resume-download-v1"
    reuse = recovery or state["fixture"] == "resume-label-v1"
    expected = DOWNLOAD if recovery else LABEL if reuse else FIX
    scoped = state.get("scoped_key", False)
    try:
        if scoped and openai_entry():
            raise RuntimeError("Scoped mode requires no global OpenAI credential")
        if not state.get("created"):
            version = require("sbx", "version").split()
            release = version[2] if len(version) > 2 else ""
            record("creating", sbx=release if re.fullmatch(r"v[0-9.]+", release) else "unknown")
            create(name, worker)
            state["created"] = True
            record("created")
        if not state.get("pending"):
            record("preflight")
            with active(name):
                preflight(name, worker)
                data = snapshot(worker)
                checkpoint = state.get("checkpoint")
                if checkpoint and hashlib.sha256(data["index.html"]).hexdigest() != checkpoint:
                    raise Halt("Edit changed since interruption")
                if not state.get("baseline"):
                    if reuse:
                        if data != {**FILES, "index.html": LABEL if recovery else FIX} or test(name, worker) != (0, ""):
                            raise Halt("Previous verified fixture changed")
                    elif data != FILES or test(name, worker) != (1, "FAIL missing resume link"):
                        raise Halt("Expected original failing test")
                    state["baseline"] = True
                if scoped:
                    record("authorizing")
                    result = reuse_worker(name) if reuse else authorize_worker(name)
                    record("authorized", scope="worker", source=result)
                version = sbx("exec", "--no-progress", name, "codex", "--version")
                baseline = "previous fixture verified" if reuse else "failed as expected"
                record("working", baseline=baseline, checks="passed",
                       codex=version if re.fullmatch(r"codex(?:-cli)? [0-9.]+", version) else "unknown")
                if checkpoint:
                    record("restored", candidate=checkpoint)
                    rc = 0
                elif reuse:
                    rc, _ = command("caffeinate", "-i", "sbx", "--no-input", "exec",
                                    "--no-progress", "-w", str(worker), name, "codex", "exec",
                                    "--skip-git-repo-check", "--ephemeral", "--sandbox",
                                    "workspace-write", DOWNLOAD_PROMPT if recovery else LABEL_PROMPT)
                else:
                    prompt = PROMPT
                    if state["attempts"]:
                        prompt += " Previous verification failed. Match the exact link and preserve surrounding markup."
                    rc, _ = command("caffeinate", "-i", "sbx", "run", "--name", name,
                                    "--", prompt, interactive=True)
                if rc:
                    raise RuntimeError("Worker exited %d" % rc)
                edited = snapshot(worker)
                if recovery and not checkpoint and not state.get("interrupted") and edited != data:
                    state["checkpoint"] = hashlib.sha256(edited["index.html"]).hexdigest()
                    state["interrupted"] = True
                    record("checkpoint", candidate=state["checkpoint"])
                    signal.raise_signal(signal.SIGINT)
                if not checkpoint and edited == data:
                    login_rc, _ = command("sbx", "--no-input", "exec", "--no-progress",
                                          name, "codex", "login", "status")
                    if login_rc:
                        raise RuntimeError("No edits and Codex sign-in unconfirmed. Check agent auth status before resuming.")
                worker_rc, _ = test(name, worker)
                state.pop("checkpoint", None)
                state["pending"] = True
                record("worker-exited", exit=rc, test_exit=worker_rc)
        else:
            sbx("stop", name)
        candidate = snapshot(worker)
        verifier = name + "-v-" + secrets.token_hex(4)
        folder = home / verifier
        populate(folder, candidate)
        digest = hashlib.sha256(candidate["index.html"]).hexdigest()
        record("verifying", verifier=verifier, candidate=digest)
        create(verifier, folder)
        with active(verifier):
            if scoped:
                check_scope(verifier, verifier=True)
            preflight(verifier, folder)
            rc, output = test(verifier, folder)
            if (rc, output) not in [(0, ""), (1, "FAIL missing resume link")]:
                raise RuntimeError("Verifier execution error")
        if snapshot(folder) != candidate or snapshot(worker) != candidate:
            raise Halt("Candidate changed during verification")
        state["attempts"] += 1
        state["pending"] = False
        passed = rc == 0 and candidate["index.html"] == expected
        stage = "passed" if passed else ("exhausted" if state["attempts"] >= 3 else "correction")
        record(stage, test_exit=rc, exact=candidate["index.html"] == expected)
        if passed:
            retire_verifier(home, verifier, path, state)
        return 0 if passed else 1
    except (KeyboardInterrupt, RuntimeError, subprocess.TimeoutExpired, OSError) as error:
        record("paused", during=state["stage"], reason=type(error).__name__)
        raise
    except Halt as error:
        record("halted", reason=str(error))
        raise


def resolve_repo(repo):
    if "/" in repo:
        return repo
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo) or ".." in repo or repo == "." or repo.startswith("-"):
        raise RuntimeError("Expected REPO or OWNER/REPO")
    login = require("gh", "api", "--hostname", "github.com", "user", "--jq", ".login // empty")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", login):
        raise Halt("Cannot determine the GitHub account. Specify OWNER/REPO.")
    return f"{login}/{repo}"


def validate_repo(repo):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo) or ".." in repo:
        raise RuntimeError("Expected owner/repo")
    if repo.endswith("/."):
        raise RuntimeError("Expected owner/repo")


def repository_data(repo, number=None):
    validate_repo(repo)
    owner, name = repo.split("/")
    variables = "$owner:String!, $name:String!"
    fields = ""
    args = []
    if number is not None:
        variables += ", $issue:Int!"
        fields = """issue(number:$issue) {
          number state title body updatedAt
          assignees { totalCount }
          closedByPullRequestsReferences { totalCount }
        }"""
        args = ["-F", "issue=" + str(number)]
    query = """query(%s) {
      repository(owner:$owner, name:$name) {
        id nameWithOwner visibility isArchived
        defaultBranchRef { name target { oid } }
        %s
      }
    }""" % (variables, fields)
    response = json.loads(require("gh", "api", "graphql", "--hostname", "github.com",
                                  "-f", "query=" + query, "-f", "owner=" + owner,
                                  "-f", "name=" + name, *args))
    data = response["data"]["repository"]
    if not data or data["nameWithOwner"].lower() != repo.lower():
        raise Halt("Repository unavailable or renamed")
    if data["isArchived"]:
        raise Halt("Repository archived. Choose an active repository.")
    branch = data["defaultBranchRef"]
    if not branch or not re.fullmatch("[0-9a-f]{40}", branch["target"]["oid"]):
        raise Halt("Default branch commit unavailable")
    return dict(repo=data["nameWithOwner"], repo_id=data.get("id"), visibility=data["visibility"],
                branch=branch["name"], base=branch["target"]["oid"]), data.get("issue")


def check_repository(repo):
    receipt, _ = repository_data(repo)
    if receipt["visibility"] != "PUBLIC":
        raise Halt("Expected a public repository")
    return receipt


def check_assignment(repo, number, *, public_text=None):
    if number < 1:
        raise RuntimeError("Expected a positive issue number")
    import default_profile
    default_profile.require_enabled(sys.modules[__name__], repo)
    receipt, issue = repository_data(repo, number)
    if not issue or issue["number"] != number or issue["state"] != "OPEN":
        raise Halt("Expected an open issue")
    if issue["assignees"]["totalCount"] or issue["closedByPullRequestsReferences"]["totalCount"]:
        raise Halt("Issue assigned or linked to a closing PR")
    # Keep private issue text out of logs and receipts. Recheck before assignment.
    digest = hashlib.sha256(json.dumps([issue["title"], issue["body"]]).encode()).hexdigest()
    if public_text is not None and receipt["visibility"] == "PUBLIC":
        public_text.update(title=issue["title"], body=issue["body"])
    return dict(receipt, time=now(), issue=number, updated=issue["updatedAt"],
                content_sha256=digest, stage="preview")


def assign(repo, number, dry_run, revision=None, retry=False, resume=False, local_only=False):
    receipt = check_assignment(repo, number)
    import assignment
    host = sys.modules[__name__]
    if resume or assignment.run(host, receipt, dry_run, revision, retry, local_only=local_only):
        if revision or local_only:
            return 0
        import publish
        return publish.automatic(host, receipt, dry_run)
    path = ROOT / ("assignment-preview-" + secrets.token_hex(6) + ".json")
    save(path, receipt)
    print("GitHub eligibility passed", path.name, receipt["visibility"], "base", receipt["base"][:12])
    print("No reservation or worker access. Review overlapping work before assignment.")
    return 0


def ci(repo, number):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo or number < 1:
        raise RuntimeError("Expected owner/repo and positive PR number")
    def head():
        value = require("gh", "pr", "view", str(number), "-R", repo,
                        "--json", "headRefOid", "--jq", ".headRefOid")
        if not re.fullmatch("[0-9a-f]{40}", value):
            raise RuntimeError("Invalid head")
        return value

    sha = head()
    runs = []
    pages = require("gh", "api", "--paginate", f"repos/{repo}/commits/{sha}/check-runs?per_page=100",
                    "--jq", ".check_runs[] | @json")
    for line in pages.splitlines():
        run = json.loads(line)
        if run["head_sha"] != sha:
            raise RuntimeError("Unexpected check head")
        url = run.get("html_url") or ""
        runs.append(dict(name=run["name"], conclusion=run["conclusion"],
                         status=run["status"], url=url.split("?")[0].split("#")[0]
                         if url.startswith("https://github.com/") else None))
    if head() != sha:
        raise RuntimeError("PR head changed, rerun CI capture")
    if not runs:
        outcome = "UNVERIFIED"
    elif any(r["status"] == "completed" and r["conclusion"] != "success" for r in runs):
        outcome = "UNSUCCESSFUL"
    elif any(r["status"] != "completed" for r in runs):
        outcome = "PENDING"
    else:
        outcome = "SUCCESS"
    ok = outcome == "SUCCESS"
    record = dict(time=now(), repo=repo, pr=number, head=sha, checks=runs,
                  outcome=outcome, all_reported_runs_successful=ok)
    path = ROOT / ("ci-" + secrets.token_hex(6) + ".json")
    save(path, record)
    print(path, json.dumps(record, indent=2), sep="\n")
    print(f"CI {outcome} ({len(runs)} reported checks)")
    return 0 if ok else 1


def browser_pass(rows):
    widths = [160, 320, 375, 512, 607, 608, 720, 1024, 1440]
    return ([row["width"] for row in rows] == widths
            and all("client" in row for row in rows)
            and all(0 < row["client"] <= row["width"]
                    and row["scroll"] == row["client"]
                    and row["links"] == 8 and row["tab"] == list(range(8))
                    and len(row["fonts"]) == 4 and row["fonts"] == rows[0]["fonts"]
                    for row in rows))


def host_auth(action):
    if openai_entry():
        print("Global OpenAI credential configured. Its validity has not been tested.")
        return 0
    if action == "status":
        print("No global OpenAI credential found. Use start --scoped-key for worker-only access.")
        return 1
    print("Approve Docker's OpenAI login in your host browser. "
          "This grants access across local sandboxes.", flush=True)
    # Do not capture or persist OAuth URLs, codes, or token material.
    result = subprocess.run(["sbx", "secret", "set", "openai", "--oauth"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=300)
    if result.returncode or not openai_entry():
        raise RuntimeError("Host login unconfirmed. Check agent auth status before retrying.")
    print("Host authorization stored by Docker.")
    return 0


def inventory(home, rows):
    name = home.name
    if not isinstance(rows, list):
        raise Halt("Unexpected sandbox inventory")
    expected = {name: home / "worker"}
    for key in ("state", "reuse", "recover"):
        path = home / (key + ".json")
        if key != "state" and not path.exists():
            continue
        data = json.loads(path.read_text())
        if data["id"] != name or data["kit"] != KIT:
            raise Halt("Trial record mismatch")
        for event in data["events"]:
            if "verifier" in event:
                verifier = event["verifier"]
                if not re.fullmatch(name + "-v-[0-9a-f]{8}", verifier):
                    raise Halt("Invalid verifier record")
                expected[verifier] = home / verifier
    for path in sorted(home.glob("*/result.json")):
        if not path.parent.name.startswith(("peer-", "verify-", "isolation-")):
            continue
        data = json.loads(path.read_text())
        peer = path.parent.name
        if (not (identities.PEER.fullmatch(peer) or identities.VERIFY.fullmatch(peer)
                 or identities.ISOLATION.fullmatch(peer)) or
                data["worker"] != name or data["peer"] != peer):
            raise Halt("Invalid peer record")
        expected[peer] = path.parent / "worker"
    found = {}
    for row in rows:
        key = row["name"]
        if key not in expected:
            continue
        folder = expected[key]
        if (key in found or row["agent"] != "codex" or
                row["workspaces"] != [str(folder)] or folder.resolve() != ROOT.resolve() / folder.relative_to(ROOT) or
                row["status"] not in ("running", "stopped")):
            raise Halt("Check sandbox identity or state for " + key)
        found[key] = row
    return {key: found.get(key) for key in expected}


worker_alias = identities.display


def peer_labels():
    """Use local receipts for display only. Inventory still validates ownership."""
    labels = {}
    for pattern, suffix in (("assignment-*/result.json", "verifier"),
                            ("assignment-*/revision-*/result.json", "revision verifier")):
        for path in ROOT.glob(pattern):
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or type(data.get("issue")) is not int:
                continue
            worker, peer = data.get("worker"), data.get("verifier")
            if isinstance(worker, str) and isinstance(peer, str):
                repo = data.get("repo")
                if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", repo):
                    repo = "unknown"
                labels[worker, peer] = (repo, f"Issue #{data['issue']} {suffix}")
    return labels


def list_sandboxes(show_all=False):
    rows = json.loads(sbx("ls", "--json"))
    labels = peer_labels()
    hidden = visible = 0
    for path in identities.records(ROOT):
        home = path.parent
        group = []
        for key, row in inventory(home, rows).items():
            if not row and not show_all:
                hidden += 1
                continue
            if key == home.name:
                repo, label = "-", "Codex worker"
            elif key.startswith(home.name + "-v-"):
                repo, label = "-", "Trial verifier"
            else:
                repo, label = labels.get((home.name, key), ("-", "Isolation peer"))
            group.append((repo, label, row["status"] if row else "absent", key))
        if group:
            if visible:
                print()
            print("Worker", worker_alias(home.name))

            def display_order(entry):
                repo, label, _, key = entry
                issue = re.match(r"Issue #(\d+)", label)
                if issue:
                    return (1, repo.lower(), int(issue[1]), "revision" in label, key)
                return (0 if key == home.name else 2, "", 0, False, key)

            group.sort(key=display_order)
            table = [("REPOSITORY", "ROLE", "STATUS", "SANDBOX ID"), *group]
            repo_width = max(len(row[0]) for row in table)
            role_width = max(len(row[1]) for row in table)
            for repo, label, status, key in table:
                print(f"  {repo:<{repo_width}}  {label:<{role_width}}  {status:<7}  {key}")
            visible += len(group)
    if not visible:
        print("No tracked sandboxes present.")
    if hidden:
        print(f"Hidden absent sandboxes: {hidden}. Use ./agent list --all to include them.")
    return 0


def retire_verifier(home, name, proof, expected):
    """Only the just-passed disposable sandbox is eligible. Keep the host proof."""
    try:
        if (name == home.name or expected.get("stage") != "passed" or proof.is_symlink()
                or json.loads(proof.read_text()) != expected):
            raise Halt("Unconfirmed verifier evidence")
        if identities.VERIFY.fullmatch(name):
            if (proof != home / name / "result.json" or expected.get("peer") != name
                    or expected.get("worker") != home.name):
                raise Halt("Unexpected verifier proof")
        elif (not re.fullmatch(re.escape(home.name) + "-v-[a-f0-9]{8}", name)
              or proof.parent != home or expected.get("id") != home.name
              or expected["events"][-2].get("verifier") != name):
            raise Halt("Unexpected trial proof")

        def current():
            return inventory(home, json.loads(sbx("ls", "--json")))[name]

        row = current()
        if not row or not row.get("id") or row["status"] != "stopped":
            raise Halt("Verifier not stopped")
        fresh = current()
        if not fresh or fresh.get("id") != row["id"] or fresh["status"] != "stopped":
            raise Halt("Verifier identity changed")
        sbx("rm", "--force", name)
        if current() is not None:
            raise Halt("Removal not confirmed")
    except (Halt, RuntimeError, OSError, ValueError, KeyError, IndexError, TypeError, subprocess.TimeoutExpired):
        print("Verifier cleanup unconfirmed. Inspect", name, file=sys.stderr)


def lifecycle(home, action, apply=False):
    def current():
        return inventory(home, json.loads(sbx("ls", "--json")))

    rows = current()
    if action == "prune":
        worker = rows.pop(home.name)
        if not worker or not worker.get("id"):
            raise Halt("Cannot verify retained worker")
        print("Keep worker", home.name, worker["status"])
    for key, row in rows.items():
        print(key, row["status"] if row else "absent")
    if action in ("close", "prune") and not apply:
        print("Preview only. --apply removes stopped targets and their scoped secrets.")
        return 0
    if action in ("close", "prune") and any(r and r["status"] != "stopped" for r in rows.values()):
        raise Halt("Stop running targets before removal")
    path = home / "lifecycle.json"
    history = json.loads(path.read_text()) if path.exists() else []
    if action == "prune" and any(e["stage"] == "closing" for e in history):
        raise Halt("Trial closing or closed")
    if history and history[-1]["stage"] == "closed":
        if any(rows.values()):
            raise Halt("Sandbox appeared after closure")
        return 0

    def record(stage, **details):
        history.append(dict(time=now(), stage=stage, **details))
        save(path, history)

    if action == "close":
        record("closing")
    # Remove the worker last so an interrupted cleanup can be retried.
    for key, row in reversed(list(rows.items())):
        if not row or (action == "stop" and row["status"] == "stopped"):
            continue
        fresh = current()[key]
        if (not fresh or not row.get("id") or fresh["id"] != row["id"] or
                fresh["status"] != row["status"]):
            raise Halt("Sandbox changed during operation")
        if action == "stop":
            sbx("stop", key)
        else:
            sbx("rm", "--force", key)
        record(action, sandbox=key)
    remaining = current()
    if action == "prune":
        retained = remaining.pop(home.name)
        if not retained or retained["id"] != worker["id"]:
            raise Halt("Retained worker changed during cleanup")
        if any(remaining.values()):
            raise Halt("Selective cleanup incomplete")
        record("pruned")
        print("Retained worker", home.name)
        return 0
    if action == "close":
        if any(remaining.values()):
            raise Halt("Cleanup incomplete")
        record("closed")
    elif any(r and r["status"] != "stopped" for r in remaining.values()):
        raise Halt("Stop incomplete")
    print("Closed" if action == "close" else "Stopped", home.name)
    return 0


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="agent", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    auth = sub.add_parser("auth", help="Manage host OpenAI authorization for Docker Sandboxes")
    auth.add_argument("operation", choices=["status", "login"])
    start = sub.add_parser("start", help="Start a synthetic Codex trial")
    resume = sub.add_parser("resume", help="Continue a supervised trial")
    resume.add_argument("id")
    for action in (start, resume):
        action.add_argument("--scoped-key", action="store_true",
                            help="Require a Docker OpenAI API key scoped to this worker")
    sub.add_parser("recover", help="Interrupt once after editing, then resume the saved edit").add_argument("id")
    sub.add_parser("parallel", help="Test two isolated concurrent sandbox jobs").add_argument("id")
    sub.add_parser("reuse", help="Test existing worker authentication with a second task").add_argument("id")
    listing = sub.add_parser("list", help="Show trial sandboxes without starting them")
    listing.add_argument("--all", action="store_true", help="Include absent sandboxes")
    sub.add_parser("stop", help="Stop a trial's sandboxes").add_argument("id")
    prune = sub.add_parser("prune", help="Preview verifier and peer removal, keeping the worker")
    prune.add_argument("id")
    prune.add_argument("--apply", action="store_true", help="Remove stopped verifiers and peers")
    close = sub.add_parser("close", help="Preview trial sandbox removal")
    close.add_argument("id")
    close.add_argument("--apply", action="store_true", help="Remove stopped sandboxes and scoped secrets")
    sub.add_parser("status", help="Show local trial states")
    sync = sub.add_parser("sync", help="Refresh local PR outcomes from GitHub on demand")
    replies = sync.add_mutually_exclusive_group()
    replies.add_argument("--draft-reply", metavar="ANCHOR", help="Generate one sandbox model reply for a selected comment")
    replies.add_argument("--approve-reply", metavar="KEY", help="Post one previously displayed reply after rechecking GitHub")
    sync.add_argument("repo", nargs="?", help="Optional owner/repo and issue number")
    sync.add_argument("number", type=int, nargs="?", help="Issue number")
    review = sub.add_parser("review", help="Inspect a trial or local issue revision history")
    review.add_argument("id", help="Trial ID or owner/repo")
    review.add_argument("number", type=int, nargs="?", help="Issue number for owner/repo")
    reject = sub.add_parser("reject", help="Defer the latest local review", allow_abbrev=False)
    reject.add_argument("--defer", action="store_true", required=True,
                        help="Keep the branch and evidence for later")
    restore = sub.add_parser("restore", help="Return a deferred decision to local review",
                             allow_abbrev=False)
    for decision in (reject, restore):
        decision.add_argument("repo")
        decision.add_argument("number", type=int)
        decision.add_argument("--branch", required=True, help="agent/ISSUE-description")
        decision.add_argument("--head", required=True, help="Full published commit SHA")
        decision.add_argument("--dry-run", action="store_true", help="Verify without recording a decision")
    browser = sub.add_parser("browser", help="Check Pilot 1 browser results offline")
    browser.add_argument("results", type=Path)
    add = sub.add_parser("add", help="Trust a public repository and select its worker")
    add.add_argument("--policy", action="store_true", help=argparse.SUPPRESS)
    add.add_argument("repo", help="REPO under the active github.com account or explicit OWNER/REPO")
    remove = sub.add_parser("remove", help="Revoke local trust without deleting the checkout or GitHub repository")
    remove.add_argument("repo", help="REPO under the active github.com account or explicit OWNER/REPO")
    assignment = sub.add_parser("assign", help="Guide preparation and approval, verify, push and open a draft PR",
                                allow_abbrev=False)
    assignment.add_argument("repo", help="REPO under the active github.com account or explicit OWNER/REPO")
    assignment.add_argument("number", type=int, nargs="?")
    mode = assignment.add_mutually_exclusive_group()
    mode.add_argument("--configure-default", action="store_true",
                      help="Alias for add REPO")
    mode.add_argument("--prepare", nargs=2, metavar=("FILE", "CHECK"),
                      help="Pin a public source and verifier in an unapproved local draft")
    mode.add_argument("--approve-draft", metavar="ID",
                      help="Revalidate and save a reviewed local draft without starting work")
    mode.add_argument("--resume", action="store_true",
                      help="Publish an existing verified assignment without another model call")
    mode.add_argument("--retry", action="store_true",
                            help="Retry a timed-out assignment after reviewing the prior attempt")
    assignment.add_argument("--local-only", action="store_true", help="Stop after verification without publishing")
    assignment.add_argument("--dry-run", action="store_true",
                            help="Save a local preview without reserving work or starting a worker")
    revise = sub.add_parser("revise", help="Revise an append-only assignment from a pinned preview",
                            allow_abbrev=False)
    revise.add_argument("repo")
    revise.add_argument("number", type=int)
    revise.add_argument("--branch", required=True, help="agent/ISSUE-description")
    revise.add_argument("--head", required=True, help="Full reviewed commit SHA")
    revise.add_argument("--feedback-file", type=Path, required=True, help="Reviewed plain text for the worker")
    revise.add_argument("--dry-run", action="store_true", help="Validate without worker execution")
    publish = sub.add_parser("publish", help="Push a verified commit and open a draft PR after preview success",
                             allow_abbrev=False)
    publish.add_argument("repo")
    publish.add_argument("number", type=int)
    publish.add_argument("--checkout", type=Path, required=True, help="Trusted host checkout")
    publish.add_argument("--branch", required=True, help="agent/ISSUE-description")
    publish.add_argument("--head", required=True, help="Full reviewed local commit SHA")
    publish.add_argument("--dry-run", action="store_true", help="Check eligibility without pushing or creating a PR")
    check = sub.add_parser("ci", help="Capture GitHub check runs at the PR head")
    check.add_argument("repo")
    check.add_argument("number", type=int)
    args = parser.parse_args()
    if args.action == "assign" and args.number is None and not args.configure_default:
        assignment.error("an issue number is required for assignment")
    if args.action in ("assign", "add", "remove"):
        args.repo = resolve_repo(args.repo)
    if args.action == "remove":
        import default_profile
        return default_profile.remove(sys.modules[__name__], args.repo)
    if args.action == "auth":
        return host_auth(args.operation)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if args.action == "sync":
        import reconcile
        return reconcile.run(sys.modules[__name__], args.repo, args.number, args.approve_reply, args.draft_reply)
    if args.action == "browser":
        ok = browser_pass(json.loads(args.results.read_text()))
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1
    if args.action == "add" or (args.action == "assign" and args.configure_default):
        if args.action == "assign" and (args.dry_run or args.local_only):
            raise Halt("Configuration cannot use --dry-run or --local-only")
        if not sys.stdin.isatty():
            raise Halt("Add repositories in an interactive terminal")
        import default_profile
        try:
            host = sys.modules[__name__]
            receipt = check_repository(args.repo)
            if args.action == "add" and args.policy:
                return default_profile.setup_policy(host, receipt)
            return default_profile.trust(host, receipt)
        except EOFError:
            raise Halt("Configuration cancelled") from None
    if args.action == "assign":
        if args.prepare or args.approve_draft is not None:
            if args.dry_run or args.local_only:
                raise Halt("Preparation and approval cannot use --dry-run or --local-only")
            import assignment as tasks
            host = sys.modules[__name__]
            receipt = check_assignment(args.repo, args.number)
            if args.prepare:
                return tasks.draft(host, receipt, *args.prepare)
            return tasks.approve_draft(host, receipt, args.approve_draft)
        if args.resume and args.local_only:
            raise Halt("--resume publishes an existing review and cannot use --local-only")
        return assign(args.repo, args.number, args.dry_run, retry=args.retry,
                      resume=args.resume, local_only=args.local_only)
    if args.action == "review" and args.number is not None:
        from assignment import review
        return review(sys.modules[__name__], args.id, args.number)
    if args.action in ("reject", "restore"):
        from assignment import decide
        return decide(sys.modules[__name__], args.repo, args.number, args.branch, args.head,
                      restore=args.action == "restore", dry_run=args.dry_run)
    if args.action == "revise":
        feedback = args.feedback_file.read_text().strip()
        return assign(args.repo, args.number, args.dry_run, (args.branch, args.head, feedback))
    if args.action == "publish":
        import publish
        return publish.run(sys.modules[__name__], args)
    if args.action == "ci":
        return ci(args.repo, args.number)
    if args.action == "list":
        return list_sandboxes(args.all)
    if args.action == "status":
        for path in sorted(p for key in ("state", "reuse", "recover")
                           for p in identities.records(ROOT, key)):
            state = json.loads(path.read_text())
            print(state["id"], state["fixture"], state["stage"], "attempts", state["attempts"])
        return 0
    if args.action == "start":
        name = identities.reserve(ROOT)
        home = ROOT / name
        (home / "marker").write_text("synthetic")
        populate(home / "worker", FILES)
        state = dict(id=name, kit=KIT, fixture="resume-link-v1", attempts=0,
                     stage="new", events=[], started=now())
        save(home / "state.json", state)
    else:
        if not identities.worker(args.id):
            raise RuntimeError("Invalid trial ID")
        home = ROOT / args.id
    path = home / "state.json"
    if args.action == "review":
        print(path.read_text())
        for extra in ("reuse.json", "recover.json", "lifecycle.json"):
            if (home / extra).exists():
                print((home / extra).read_text())
        return 0
    if not path.is_file():
        raise RuntimeError("No task record found")
    with (home / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(path.read_text())
        if state["id"] != home.name or state["kit"] != KIT:
            raise RuntimeError("Task identity or kit mismatch")
        if args.action in ("stop", "close", "prune"):
            return lifecycle(home, args.action, getattr(args, "apply", False))
        history = home / "lifecycle.json"
        if history.exists() and any(e["stage"] == "closing" for e in json.loads(history.read_text())):
            raise Halt("Trial closing or closed")
        if args.action == "parallel":
            import parallel
            return parallel.run(sys.modules[__name__], home, state)
        if args.action in ("reuse", "recover"):
            fixture = "resume-label-v1"
            if args.action == "recover":
                previous = home / "reuse.json"
                if not previous.exists() or json.loads(previous.read_text())["stage"] != "passed":
                    raise RuntimeError("Recovery requires a passed label assignment")
                fixture = "resume-download-v1"
            if state["stage"] != "passed" or not state.get("scoped_key"):
                raise RuntimeError("Reuse requires a passed scoped trial")
            path = home / (args.action + ".json")
            if path.exists():
                state = json.loads(path.read_text())
                if (state["id"] != home.name or state["kit"] != KIT or
                        state["fixture"] != fixture or not state["scoped_key"]):
                    raise RuntimeError("Reuse record mismatch")
            else:
                state = dict(id=home.name, kit=KIT, fixture=fixture,
                             attempts=0, stage="new", events=[], started=now(),
                             created=True, scoped_key=True)
                save(path, state)
        elif args.scoped_key and not state.get("scoped_key"):
            if state["stage"] in ("passed", "halted", "exhausted") or state.get("pending"):
                raise RuntimeError("Select scoped mode before starting worker execution")
            state["scoped_key"] = True
            save(path, state)
        print("Record", path, flush=True)
        try:
            return trial(path, state)
        finally:
            if state["stage"] in ("paused", "correction"):
                print("Resume with", Path(__file__).with_name("agent"),
                      args.action if args.action in ("reuse", "recover") else "resume", home.name)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, Halt, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(str(error) if isinstance(error, (RuntimeError, Halt)) else type(error).__name__,
              file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
