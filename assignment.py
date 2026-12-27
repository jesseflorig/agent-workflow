"""Run a host-approved public single-file assignment with a retained worker."""
import base64
import difflib
import fcntl
import hashlib
import json
import re
import secrets
import subprocess

import source_link
import resume_label

# Only a reviewed host brief reaches Codex. GitHub text is fingerprinted, never executed.
FIELDS = ("repo", "issue", "base", "branch", "content_sha256", "visibility")


def matching(w, receipt, approval):
    if receipt["visibility"] != "PUBLIC" or any(
            receipt[k] != approval.get(k) for k in FIELDS):
        raise w.Halt("Live assignment requires a matching public issue and base approval")
    name = approval["worker"]
    if not re.fullmatch("trial-[0-9a-f]{12}", name):
        raise w.Halt("Invalid worker")
    return w.ROOT / name


def filename(data):
    return {"gradient": "style.css", "source-link": "index.html",
            "resume-label": "index.html"}[data.get("profile", "gradient")]


def read_file(w, repo, commit, file):
    # Read a single pinned Git blob without checking out or running repository code.
    encoded = w.require("gh", "api", "--hostname", "github.com",
                        f"repos/{repo}/contents/{file}?ref={commit}",
                        "--jq", ".content")
    return base64.b64decode("".join(encoded.split()), validate=True)


def source(w, approval):
    file = filename(approval)
    key = "html" if file == "index.html" else "css"
    data = read_file(w, approval["repo"], approval["base"], file)
    if (len(data) != approval[key + "_bytes"] or len(data) > 32768
            or hashlib.sha256(data).hexdigest() != approval[key + "_sha256"]):
        raise w.Halt("Unexpected source file")
    return data


def validate(w, original, candidate):
    if not candidate.startswith(original) or len(candidate) > len(original) + 4096:
        raise w.Halt("Expected a bounded append-only stylesheet change")
    extra = candidate[len(original):].decode()
    if not candidate.endswith(b"\n") or not extra.strip() or re.search(r'url|@import|[<>\\]|/\*', extra, re.I):
        raise w.Halt("Unexpected or empty CSS addition")
    return extra


def generate(w, name, content, brief, *, revise=False, file="style.css"):
    scope = ("Replace only the previously appended gradient section starting at the second "
             "body rule. Preserve the original prefix byte for byte. " if revise else "Append CSS only. ")
    if file == "index.html":
        scope = "Only one anchor is provided. Make the requested edit and preserve every other byte. "
    else:
        scope += "No comments, URLs or imports. "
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


GRADIENT_CHECK = r"""
import hashlib, re, sys
data = open("style.css", "rb").read()
start = int(sys.argv[2])
if hashlib.sha256(data[:start]).hexdigest() != sys.argv[1]:
    sys.exit(1)
extra = data[start:].decode()
required = [r"gradient\(", r"@keyframes\s", r"prefers-reduced-motion:\s*no-preference",
            r"animation\s*:", r"background"]
if any(not re.search(pattern, extra) for pattern in required) or "infinite" in extra:
    sys.exit(2)
print(hashlib.sha256(data).hexdigest())
"""


def verify(w, home, candidate, approval):
    # Use the existing peer lifecycle so list, stop and prune cover this verifier.
    peer = "peer-" + secrets.token_hex(6)
    root = home / peer
    root.mkdir()
    (root / "marker").write_text("verification")
    folder = root / "worker"
    file = filename(approval)
    w.populate(folder, {file: candidate})
    if approval.get("profile") == "resume-label":
        check = (resume_label.CHECK, approval["pdf"], approval["html_sha256"])
    elif file == "index.html":
        check = (source_link.CHECK, approval["old_url"], "https://github.com/" + approval["repo"],
                 approval["html_sha256"])
    else:
        check = (GRADIENT_CHECK, approval["css_sha256"], str(approval["css_bytes"]))
    record = dict(peer=peer, worker=home.name, stage="checking", profile=approval.get("profile", "gradient"),
                  candidate=hashlib.sha256(candidate).hexdigest())
    w.save(root / "result.json", record)
    w.create(peer, folder, limited=True)
    with w.active(peer):
        w.check_scope(peer, verifier=True)
        w.preflight(peer, folder)
        result = w.sbx("exec", "--no-progress", "-w", str(folder), peer,
                       "python3", "-c", *check)
        if result != record["candidate"]:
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
            or hashlib.sha256((root / "style.css").read_bytes()).hexdigest() != parent["candidate"]):
        raise w.Halt("Original review missing or changed")
    check_head(w, receipt["repo"], branch, head)
    css = read_file(w, receipt["repo"], head, "style.css")
    validate(w, original, css)
    digest = hashlib.sha256(feedback.encode()).hexdigest()
    receipt.update(review_branch=branch, reviewed_head=head, feedback_sha256=digest,
                   reviewed_css=hashlib.sha256(css).hexdigest())
    dest = root / ("revision-" + head + "-" + digest)
    return css, dest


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
            or previous.get("profile") != receipt.get("profile")
            or previous.get("candidate") or (dest / "candidate.patch").exists()
            or (dest / "publication.json").exists()):
        raise w.Halt("Only an interrupted generation timeout can be retried")
    history = previous.pop("prior_attempts", [])
    return [*history, previous]


def run(w, receipt, dry_run, revision=None, retry=False):
    path = w.ROOT / "approvals" / (receipt["content_sha256"] + ".json")
    if not path.is_file():
        if dry_run and not revision and not retry:
            return False
        raise w.Halt("Live assignment requires a reviewed host approval")
    approval = json.loads(path.read_text())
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
        state = json.loads((home / "state.json").read_text())
        if state["stage"] != "passed" or not state.get("scoped_key"):
            raise w.Halt("Expected a passed scoped trial")
        history = home / "lifecycle.json"
        if history.exists() and any(e["stage"] == "closing" for e in json.loads(history.read_text())):
            raise w.Halt("Worker retired")
        name = home.name
        worker = w.inventory(home, json.loads(w.sbx("ls", "--json")))[name]
        if not worker or worker["status"] != "stopped":
            raise w.Halt("Expected a stopped worker")
        w.check_scope(name)
        if not w.openai_entry(name):
            raise w.Halt("Worker credential missing")
        file = filename(approval)
        original = baseline = source(w, approval)
        if file == "index.html":
            if revision:
                raise w.Halt("HTML assignments permit only the approved single change")
            profile = approval["profile"]
            handler = {"source-link": source_link, "resume-label": resume_label}[profile]
            snippet = handler.fragment(w, original, approval)
            receipt["profile"] = profile
            if profile == "resume-label":
                resume_label.check_pdf(w, approval)
            else:
                receipt["old_url"] = approval["old_url"]
        dest = w.ROOT / ("assignment-" + receipt["content_sha256"])
        brief = approval["brief"]
        if revision:
            baseline, dest = revision_input(w, dest, approval, original, revision, receipt)
            brief += "\nReviewed feedback supersedes conflicting design details:\n" + revision[2]
        if retry:
            receipt["prior_attempts"] = retry_history(w, dest, receipt, approval)
        elif dest.exists():
            raise w.Halt("Assignment already reserved. Review the existing record.")
        if dry_run:
            print("Approved", file, "and stopped worker checked")
            return False
        if not retry:
            dest.mkdir()

        def recheck():
            matching(w, w.check_assignment(receipt["repo"], receipt["issue"]), approval)
            if revision:
                check_head(w, receipt["repo"], *revision[:2])

        def record(stage, **details):
            receipt.update(stage=stage, **details)
            w.save(dest / "result.json", receipt)
            print(stage, dest.name, flush=True)

        record("reserved", worker=name)
        try:
            with w.active(name):
                w.preflight(name, home / "worker")
                w.reuse_worker(name)
                recheck()
                record("working")
                if file == "index.html":
                    edited = generate(w, name, snippet, brief, file=file)
                    candidate = handler.assemble(w, original, approval, snippet, edited)
                else:
                    candidate = generate(w, name, baseline, brief, revise=bool(revision))
            if candidate == baseline:
                raise w.Halt("Worker returned an unchanged file")
            if file == "style.css":
                validate(w, original, candidate)
            record("verifying", candidate=hashlib.sha256(candidate).hexdigest())
            peer = verify(w, home, candidate, approval)
            recheck()
            patch = difflib.unified_diff(baseline.decode().splitlines(True), candidate.decode().splitlines(True),
                                         "a/" + file, "b/" + file)
            (dest / "candidate.patch").write_text("".join(patch))
            (dest / file).write_bytes(candidate)
            record("review", verifier=peer)
            return True
        except BaseException as error:
            record("interrupted", last_stage=receipt["stage"], error=type(error).__name__)
            raise


def records(w, repo, number):
    for path in w.ROOT.glob("assignment-*/result.json"):
        parent = json.loads(path.read_text())
        if parent["repo"].lower() != repo.lower() or parent["issue"] != number:
            continue
        yield path, parent
        for record in path.parent.glob("revision-*/result.json"):
            data = json.loads(record.read_text())
            if (data["repo"], data["issue"]) != (parent["repo"], parent["issue"]):
                raise w.Halt("Revision identity mismatch")
            yield record, data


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
    """Record a local decision for the latest verified, published CSS candidate."""
    validate_preview(w, number, branch, head)
    path, previous = latest_review(w, repo, number)
    worker = previous["worker"]
    if not re.fullmatch("trial-[0-9a-f]{12}", worker):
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
