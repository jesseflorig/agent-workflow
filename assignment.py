"""Run an explicit public issue assignment with a retained worker."""
import base64
import difflib
import fcntl
import hashlib
import json
import identities
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile

import repository
import task_spec
from task_spec import filename

# Bind stored approvals to the exact issue contents and base commit.
FIELDS = ("repo", "issue", "base", "branch", "content_sha256", "visibility")


def matching(w, receipt, approval):
    if repository.wide(approval) and (not approval.get("repo_id") or receipt.get("repo_id") != approval["repo_id"]):
        raise w.Halt("Repository identity changed")
    if receipt["visibility"] != "PUBLIC" or any(
            receipt[k] != approval.get(k) for k in FIELDS):
        raise w.Halt("Live assignment requires a matching public issue and base approval")
    return worker_home(w, approval)


def worker_home(w, approval):
    name = approval["worker"]
    if not identities.worker(name):
        raise w.Halt("Invalid worker")
    return w.ROOT / name


def read_file(w, repo, commit, file):
    # Read a single pinned Git blob without checking out or running repository code.
    encoded = w.require("gh", "api", "--hostname", "github.com",
                        f"repos/{repo}/contents/{file}?ref={commit}",
                        "--jq", ".content")
    return base64.b64decode("".join(encoded.split()), validate=True)


def source(w, approval):
    file = filename(approval)
    data = read_file(w, approval["repo"], approval["base"], file)
    if (len(data) != approval["source_bytes"] or len(data) > 32768 or b"\0" in data
            or task_spec.digest(data) != approval["source_sha256"]):
        raise w.Halt("Unexpected source file")
    data.decode()
    return data


def generate(w, name, content, brief, *, revise=False, file="input.txt", mode="append"):
    scope = "Replace only the previously appended section. " if revise else "Append only. "
    if mode == "replace":
        scope = "Only an approved fragment is provided. Preserve every unrelated byte. "
    folder = "/tmp/assignment-" + secrets.token_hex(8)
    run = ("exec", "--no-progress")
    w.sbx(*run, name, "sh", "-ec",
          'umask 077; mkdir "$1"; printf %s "$2" | base64 -d > "$1/$3"',
          "stage", folder, base64.b64encode(content).decode(), file)
    args = (*run, "-w", folder, name)
    limit = 600
    try:
        result = w.command(
            # sbx can forward an open terminal even with --no-input. Codex
            # waits for EOF before using its positional prompt.
            "caffeinate", "-i", "sbx", "--no-input", *args,
            "sh", "-c", 'exec "$@" </dev/null', "generate", "codex", "exec",
            "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write",
            f"Edit only {file} in this directory. " + scope + "No network or installs. " + brief,
            timeout=limit)
    except subprocess.TimeoutExpired as exc:
        # Partial streams can contain prompts, credentials and model output.
        # Report only fixed indicators, never the matching text.
        streams = [x.decode(errors="ignore") if isinstance(x, bytes) else x or ""
                   for x in (exc.stdout, exc.stderr)]
        output = "\n".join(streams).lower()
        markers = ("reading prompt from stdin", "reconnecting", "unauthorized",
                   "insufficient_quota", "rate limit", "stream disconnected",
                   "permission denied", "certificate", "turn.started", "turn.completed")
        signals = [marker for marker in markers if marker in output]
        detail = ", ".join(signals) or ("unclassified output" if output else "no output")
        raise GenerationTimeout(
            f"Codex exceeded {limit}s ({detail}). Inspect the worker before retrying.") from None
    if result[0]:
        raise w.Halt("Worker execution failed")
    encoded = w.sbx(*args, "sh", "-ec",
                    'test -f "$1" && test ! -L "$1"; head -c 40000 "$1" | base64', "read", file)
    return base64.b64decode("".join(encoded.split()), validate=True)


def verify(w, home, candidate, approval, check, revision=0):
    # Use the existing peer lifecycle so list, stop and prune cover this verifier.
    peer = identities.verifier(approval["repo"], approval["issue"], revision)
    root = home / peer
    root.mkdir()
    (root / "marker").write_text("verification")
    folder = root / "worker"
    file = filename(approval)
    w.populate(folder, {file: candidate})
    record = dict(peer=peer, worker=home.name, stage="checking", profile=approval["profile"],
                  file=file, contract=task_spec.fingerprint(approval),
                  candidate=hashlib.sha256(candidate).hexdigest())
    w.save(root / "result.json", record)
    w.create(peer, folder, limited=True)
    with w.active(peer):
        w.check_scope(peer, verifier=True)
        w.preflight(peer, folder)
        result = w.sbx("exec", "--no-progress", "-w", str(folder), peer,
                       "python3", "-I", "-c", *check)
        target = folder / file
        if (result != record["candidate"] or target.is_symlink() or not target.is_file()
                or target.stat().st_size != len(candidate) or target.read_bytes() != candidate):
            raise w.Halt("Verifier digest mismatch")
    record["stage"] = "passed"
    w.save(root / "result.json", record)
    return peer


def check_head(w, repo, branch, head):
    from urllib.parse import quote
    current = w.require("gh", "api", "--hostname", "github.com",
                        f"repos/{repo}/branches/{quote(branch, safe='')}", "--jq", ".commit.sha")
    if current != head:
        raise w.Halt("Review branch moved. Inspect the new preview before revising.")


def validate_preview(w, number, branch, head):
    if not re.fullmatch(rf"agent/{number}-[A-Za-z0-9_-]+", branch) or not re.fullmatch("[a-f0-9]{40}", head):
        raise w.Halt("Expected agent/ISSUE-description and a full reviewed commit SHA")


def revision_input(w, root, approval, original, revision, receipt):
    branch, head, feedback = revision
    validate_preview(w, receipt["issue"], branch, head)
    if not feedback.strip() or len(feedback) > 4000 or "\0" in feedback:
        raise w.Halt("Expected 1 to 4000 characters of reviewed feedback")
    parent = json.loads((root / "result.json").read_text())
    if (parent["stage"] != "review" or parent["worker"] != approval["worker"]
            or any(parent[k] != approval[k] for k in FIELDS)
            or hashlib.sha256((root / filename(approval)).read_bytes()).hexdigest() != parent["candidate"]):
        raise w.Halt("Original review missing or changed")
    check_head(w, receipt["repo"], branch, head)
    if parent.get("contract") != task_spec.fingerprint(approval):
        raise w.Halt("Revision approval changed")
    deployed = read_file(w, receipt["repo"], head, filename(approval))
    task_spec.assemble(w, original, approval, original, deployed)
    digest = hashlib.sha256(feedback.encode()).hexdigest()
    receipt.update(review_branch=branch, reviewed_head=head, feedback_sha256=digest,
                   reviewed_file=hashlib.sha256(deployed).hexdigest())
    dest = root / ("revision-" + head + "-" + digest)
    return deployed, dest


def check_synced_state(w, record):
    snapshot = record.with_name("sync.json")
    if snapshot.exists():
        state = json.loads(snapshot.read_text())["state"]
        if state == "CLOSED":
            raise w.Halt("PR closed without merge. Reopen on GitHub and sync before continuing.")
        if state == "MERGED":
            raise w.Halt("PR already merged")


class GenerationTimeout(RuntimeError):
    """Only model execution timeouts qualify for an explicit retry."""


def retry_history(w, dest, receipt, approval):
    path = dest / "result.json"
    if not path.is_file():
        raise w.Halt("No prior assignment to retry")
    previous = json.loads(path.read_text())
    matching(w, previous, approval)
    if (previous["stage"] != "interrupted" or previous.get("last_stage") != "working"
            or previous.get("error") != "GenerationTimeout"
            or previous["worker"] != approval["worker"]
            or previous.get("contract") != receipt.get("contract")
            or previous.get("candidate") or (dest / "candidate.patch").exists()
            or (dest / "publication.json").exists()):
        raise w.Halt("Only an interrupted generation timeout can be retried")
    history = previous.pop("prior_attempts", [])
    return [*history, previous]


def check_trial(w, home):
    if identities.LEGACY.fullmatch(home.name):
        for path in identities.records(w.ROOT):
            if identities.WORKER.fullmatch(path.parent.name):
                replacement = json.loads(path.read_text())
                if replacement.get("stage") == "passed" and replacement.get("scoped_key"):
                    raise w.Halt("Legacy worker retired for assignments. Select a new worker and refresh the profile.")
    state = json.loads((home / "state.json").read_text())
    if state["stage"] != "passed" or not state.get("scoped_key"):
        raise w.Halt("Expected a passed scoped trial")
    history = home / "lifecycle.json"
    if history.exists() and any(e["stage"] == "closing" for e in json.loads(history.read_text())):
        raise w.Halt("Worker retired")


def run(w, receipt, dry_run, revision=None, retry=False, *, local_only=False):
    path = w.ROOT / "approvals" / (receipt["content_sha256"] + ".json")
    import default_profile
    default_profile.require_enabled(w, receipt["repo"])
    save_default = False
    if path.is_file():
        approval = json.loads(path.read_text())
        if ("default_profile" in approval or repository.wide(approval)) and default_profile.resolve(w, receipt) != approval:
            raise w.Halt("Default profile changed or removed. Review the saved assignment.")
    elif revision or retry:
        raise w.Halt("Live assignment requires a reviewed host approval")
    else:
        approval = default_profile.resolve(w, receipt)
        if approval is not None:
            save_default = True
        elif dry_run:
            return False
        elif not sys.stdin.isatty():
            raise w.Halt("Live assignment requires a reviewed host approval or interactive assignment")
        else:
            try:
                if default_profile.trusted_worker(w, receipt):
                    print("Approve a reusable policy for this repository before the first run.")
                    default_profile.setup_policy(w, receipt, run_after=True, local_only=local_only)
                    approval = default_profile.resolve(w, receipt)
                    if approval is None:
                        raise w.Halt("Missing repository policy")
                    save_default = True
                else:
                    approval = guided(w, receipt, local_only)
            except EOFError:
                raise w.Halt("Assignment cancelled") from None
    home = matching(w, receipt, approval)
    if not isinstance(approval.get("brief"), str) or not approval["brief"].strip():
        raise w.Halt("Missing reviewed assignment brief")
    with (home / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for record_path, previous in records(w, receipt["repo"], receipt["issue"]):
            if previous["content_sha256"] == receipt["content_sha256"]:
                check_synced_state(w, record_path)
            if previous["stage"] == "deferred":
                raise w.Halt("Review deferred. Use agent restore before continuing.")
        check_trial(w, home)
        name = home.name
        worker = w.inventory(home, json.loads(w.sbx("ls", "--json")))[name]
        if not worker or worker["status"] != "stopped":
            raise w.Halt("Expected a stopped worker")
        w.check_scope(name)
        if not w.openai_entry(name):
            raise w.Halt("Worker credential missing")
        wide = repository.wide(approval)
        if wide:
            if revision:
                raise w.Halt("The revise command currently supports append-only assignments")
            root = repository.source(w, receipt)
            file = approval["file"]
            receipt.update(mode="repository")
        else:
            check = task_spec.prepare(w, approval, read_file)
            file = filename(approval)
            original = baseline = source(w, approval)
            snippet = task_spec.fragment(w, original, approval)
            if revision and approval["mode"] != "append":
                raise w.Halt("Only append tasks can be revised")
        receipt.update(file=file, profile=approval["profile"], contract=task_spec.fingerprint(approval),
                       title=approval["title"], summary=approval["summary"], report=approval.get("report"))
        dest = w.ROOT / ("assignment-" + receipt["content_sha256"])
        brief = approval["brief"]
        if revision:
            baseline, dest = revision_input(w, dest, approval, original, revision, receipt)
            brief += "\nReviewed feedback supersedes conflicting design details:\n" + revision[2]
        if retry:
            receipt["prior_attempts"] = retry_history(w, dest, receipt, approval)
        elif dest.exists():
            raise w.Halt("Assignment already reserved. Review the existing record.")
        if wide or "default_profile" in approval:
            issue_text = default_profile.issue_input(w, approval)
            if wide:
                print("Repository-wide assignment", receipt["repo"], receipt["issue"])
            else:
                print("Repository default", approval["profile"], file, approval["check"])
            if save_default and not dry_run:
                store_approval(w, receipt, approval)
        if dry_run:
            print("Approved", receipt["repo"] if wide else file, "and stopped worker checked")
            return False
        if not retry:
            dest.mkdir()

        def recheck():
            current = w.check_assignment(receipt["repo"], receipt["issue"])
            matching(w, current, approval)
            if wide and default_profile.repository_worker(w, current) != name:
                raise w.Halt("Repository trust changed")
            if revision:
                check_head(w, receipt["repo"], *revision[:2])

        def record(stage, **details):
            receipt.update(stage=stage, **details)
            w.save(dest / "result.json", receipt)
            print(stage, dest.name, flush=True)

        record("reserved", worker=name)
        try:
            if wide:
                bundle = repository.snapshot(w, root, receipt["base"])
            with w.active(name):
                w.preflight(name, home / "worker")
                w.reuse_worker(name)
                recheck()
                record("working")
                if wide:
                    candidate, receipt["pr_details"] = repository.generate(w, name, bundle, issue_text)
                else:
                    content = baseline if revision else snippet
                    if "default_profile" in approval:
                        edited = default_profile.generate(w, approval, issue_text, content, brief, revision)
                    else:
                        edited = generate(w, name, content, brief, revise=bool(revision), file=file, mode=approval["mode"])
                    candidate = task_spec.assemble(w, original, approval, snippet, edited)
                    if candidate == baseline:
                        raise w.Halt("Worker returned an unchanged file")
            record("verifying", candidate=hashlib.sha256(candidate).hexdigest())
            if wide:
                peer, receipt["tree"] = repository.verify(w, home, bundle, candidate, approval, receipt["pr_details"])
            else:
                sequence = len(list(dest.parent.glob("revision-*/result.json"))) if revision else 0
                peer = verify(w, home, candidate, approval, check, sequence)
            recheck()
            if not wide:
                patch = difflib.unified_diff(baseline.decode().splitlines(True), candidate.decode().splitlines(True),
                                             "a/" + file, "b/" + file)
                (dest / "candidate.patch").write_text("".join(patch))
            (dest / file).write_bytes(candidate)
            record("review", verifier=peer)
            proof = home / peer / "result.json"
            if proof.is_file():
                evidence = json.loads(proof.read_text())
                if (evidence["candidate"] == receipt["candidate"] and evidence["contract"] == receipt["contract"]
                        and task_spec.digest((dest / file).read_bytes()) == receipt["candidate"]):
                    w.retire_verifier(home, peer, proof, evidence)
            return True
        except BaseException as error:
            record("interrupted", last_stage=receipt["stage"], error=type(error).__name__)
            raise


def records(w, repo, number):
    for path in w.ROOT.glob("assignment-*/result.json"):
        parent = json.loads(path.read_text())
        if parent["repo"].lower() != repo.lower() or parent["issue"] != number:
            continue
        yield path, task_spec.historical(path, parent)
        for record in path.parent.glob("revision-*/result.json"):
            data = json.loads(record.read_text())
            if (data["repo"], data["issue"]) != (parent["repo"], parent["issue"]):
                raise w.Halt("Revision identity mismatch")
            yield record, task_spec.historical(record, data)


def latest_review(w, repo, number):
    candidates = [(p, d) for p, d in records(w, repo, number)
                  if d["stage"] in ("review", "deferred")]
    if not candidates:
        raise w.Halt("No completed review for this issue")
    latest = max(data["time"] for _, data in candidates)
    matches = [(p, d) for p, d in candidates if d["time"] == latest]
    if len(matches) != 1:
        raise w.Halt("Ambiguous latest review")
    return matches[0]


def decide(w, repo, number, branch, head, restore=False, dry_run=False):
    """Record a local decision for the latest verified, published candidate."""
    validate_preview(w, number, branch, head)
    path, previous = latest_review(w, repo, number)
    worker = previous["worker"]
    if not identities.worker(worker):
        raise w.Halt("Invalid review worker")
    with (w.ROOT / worker / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if latest_review(w, repo, number) != (path, previous):
            raise w.Halt("Review changed while acquiring lock")
        if previous.get("review_branch", branch) != branch:
            raise w.Halt("Review branch mismatch")
        if previous["stage"] == "deferred" and previous.get("saved_head") != head:
            raise w.Halt("Deferred commit mismatch")
        if restore and previous["stage"] != "deferred":
            raise w.Halt("Only deferred reviews can be restored")
        if repository.wide(previous):
            import publish
            publish.evidence(w, path, previous)
            repository.check_remote_tree(w, previous, head)
        else:
            if not previous.get("file"):
                raise w.Halt("Local candidate changed or missing")
            content = path.with_name(filename(previous)).read_bytes()
            if hashlib.sha256(content).hexdigest() != previous["candidate"]:
                raise w.Halt("Local candidate changed")
            if read_file(w, repo, head, filename(previous)) != content:
                raise w.Halt("Published file differs from latest candidate")
        check_head(w, repo, branch, head)
        if previous["stage"] == "deferred" and not restore:
            print("Already deferred", head)
            return 0
        stage = "review" if restore else "deferred"
        if dry_run:
            print("Preview only. Target stage", stage, head)
            return 0
        history = previous.setdefault("decisions", [])
        # Preserve decisions recorded manually before the controller kept history.
        if not history and previous.get("decision"):
            history.append(dict(decision=previous["decision"], time=previous["decision_time"],
                                head=previous["saved_head"]))
        decision = "restored" if restore else "declined"
        timestamp = w.now()
        history.append(dict(decision=decision, time=timestamp, head=head))
        previous.update(stage=stage, decision=decision, decision_time=timestamp,
                        saved_head=head, review_branch=branch)
        w.save(path, previous)
        print("Local review", stage, head)
        return 0


def review(w, repo, number):
    """Show local review artifacts even if the issue or its branch changed."""
    rows = []
    for record, data in records(w, repo, number):
        entry = dict(time=data["time"], stage=data["stage"],
                     input_commit=data.get("reviewed_head", data["base"]),
                     candidate=data.get("candidate"), record=str(record))
        if data.get("prior_attempts"):
            entry["prior_attempts"] = len(data["prior_attempts"])
        for field in ("last_stage", "error", "review_branch", "saved_head", "decision", "decision_time", "decisions"):
            if field in data:
                entry[field] = data[field]
        if data["stage"] in ("review", "deferred"):
            entry["patch"] = str(record.with_name("candidate.patch"))
        publication = record.with_name("publication.json")
        if publication.exists():
            entry["publication"] = json.loads(publication.read_text())
        snapshot = record.with_name("sync.json")
        if snapshot.exists():
            entry["sync"] = json.loads(snapshot.read_text())
        rows.append(entry)
    if not rows:
        raise w.Halt("No local assignments for this issue")
    print(json.dumps(sorted(rows, key=lambda row: row["time"]), indent=2))
    return 0


def pinned(w, receipt, file, check):
    if receipt["visibility"] != "PUBLIC":
        raise w.Halt("Expected a public repository")
    data = {key: receipt[key] for key in FIELDS if key in receipt}
    data.update(file=file, check=check)
    try:
        filename(data)
    except ValueError:
        raise w.Halt("Enter a top-level repository file such as README.md, without a directory.") from None
    task_spec.verifier_path(w, data, file)
    for path, key in ((file, "source"), (check, "check")):
        blob = (task_spec.readme_verifier() if path == task_spec.README_CHECK
                else read_file(w, receipt["repo"], receipt["base"], path))
        if not 0 < len(blob) <= 32768 or b"\0" in blob:
            raise w.Halt("Expected nonempty text files up to 32 KiB")
        blob.decode()
        data[key + "_sha256"] = task_spec.digest(blob)
        if key == "source":
            data["source_bytes"] = len(blob)
    data.update(worker="", profile="", mode="", brief="", title="", summary="", context="", check_args=[])
    return data


def draft(w, receipt, file, check):
    data = pinned(w, receipt, file, check)
    key = secrets.token_hex(6)
    path = w.ROOT / f"assignment-draft-{key}.json"
    w.save(path, data)
    print("Review and complete", path)
    print("Choose append or replace. For replace add before and after strings.")
    print("After review run ./agent assign", receipt["repo"], receipt["issue"], "--approve-draft", key)


def approve_draft(w, receipt, key):
    if not re.fullmatch("[0-9a-f]{12}", key):
        raise w.Halt("Invalid draft ID")
    path = w.ROOT / f"assignment-draft-{key}.json"
    if path.is_symlink() or not path.is_file():
        raise w.Halt("Expected a local assignment draft")
    data = json.loads(path.read_text())
    validate_draft(w, receipt, data)
    store_approval(w, receipt, data)
    print("Approved locally. No worker started.")


def validate_draft(w, receipt, data, *, configure=False):
    if not isinstance(data, dict) or not isinstance(data.get("worker"), str):
        raise w.Halt("Invalid assignment draft")
    home = worker_home(w, data) if configure else matching(w, receipt, data)
    if not isinstance(data.get("brief"), str) or not data["brief"].strip():
        raise w.Halt("Missing reviewed assignment brief")
    check_trial(w, home)
    task_spec.prepare(w, data, read_file)
    task_spec.fragment(w, source(w, data), data)


def store_approval(w, receipt, data):
    directory = w.ROOT / "approvals"
    directory.mkdir(mode=0o700, exist_ok=True)
    target = directory / (receipt["content_sha256"] + ".json")
    # Publish the validated snapshot atomically without replacing prior approval.
    with tempfile.NamedTemporaryFile(dir=directory, mode="w") as tmp:
        json.dump(data, tmp, indent=2)
        tmp.flush()
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            raise w.Halt("Approval already exists. Review it before proceeding.") from None


def choose_worker(w):
    workers = []
    for path in identities.records(w.ROOT):
        home = path.parent
        try:
            check_trial(w, home)
        except w.Halt:
            continue
        workers.append(home.name)
    if not workers:
        raise w.Halt("Complete a scoped trial first")
    worker = workers[0]
    if len(workers) > 1:
        for name in workers:
            print(w.worker_alias(name), f"({name})" if identities.LEGACY.fullmatch(name) else "")
        default = w.worker_alias(worker)
        if sum(w.worker_alias(name) == default for name in workers) > 1:
            default = worker
        choice = input(f"Worker ID or alias [{default}]: ").strip()
        if choice:
            matches = [name for name in workers if choice in (name, w.worker_alias(name))]
            if len(matches) != 1:
                raise w.Halt("Choose a listed worker by unique alias or full ID")
            worker = matches[0]
    return worker


def guided(w, receipt, local_only, *, configure=False, worker=None, run_after=False):
    if receipt["visibility"] != "PUBLIC":
        raise w.Halt("Expected a public repository")
    worker = worker or choose_worker(w)
    print("Preparing", receipt["repo"], "at", receipt["base"])
    print("Selected worker:", w.worker_alias(worker))
    target = input("Repository file (e.g. README.md): ").strip()
    try:
        filename({"file": target})
    except ValueError:
        raise w.Halt("Enter a top-level repository file such as README.md, without a directory.") from None
    data = pinned(w, receipt, target, input("Project check (e.g. checks/readme.py): ").strip())
    data["worker"] = worker
    data["check_args"] = shlex.split(input("Check arguments (shell quoting, optional): "))
    data["mode"] = input("Edit mode (append/replace): ").strip()
    if data["mode"] == "replace":
        data["before"] = input("Exact original line or fragment: ")
        data["after"] = input("Replacement: ")
    elif data["mode"] != "append":
        raise w.Halt("Choose append or replace")
    data["profile"] = input("Task slug: ").strip()
    data["brief"] = input("Worker instructions: ").strip()
    if configure:
        data.update(title="Repository default", summary="Scoped issue change")
    else:
        data["title"] = input("PR title: ").strip()
        data["summary"] = input("PR summary: ").strip()
    data["context"] = input("Reviewed project context: ").strip()
    validate_draft(w, receipt, data, configure=configure)
    if configure:
        import default_profile
        return default_profile.configure(w, receipt, data, run_after=run_after, local_only=local_only)
    print(json.dumps(dict(data, worker=w.worker_alias(worker)), indent=2))
    print("Review the pinned source and verifier before approving. Model calls are billed.")
    print("Stop after local verification." if local_only else
          "Push the verified branch, wait for Vercel and open a draft PR.")
    if input("Type approve to save approval and run: ") != "approve":
        raise w.Halt("Assignment cancelled")
    matching(w, w.check_assignment(receipt["repo"], receipt["issue"]), data)
    store_approval(w, receipt, data)
    return data
