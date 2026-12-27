"""Run a host-approved public stylesheet assignment with a retained worker."""
import base64
import difflib
import fcntl
import hashlib
import json
import re
import secrets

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


def stylesheet(w, repo, commit):
    # Read a single pinned Git blob without checking out or running repository code.
    encoded = w.require("gh", "api", "--hostname", "github.com",
                        f"repos/{repo}/contents/style.css?ref={commit}",
                        "--jq", ".content")
    return base64.b64decode("".join(encoded.split()), validate=True)


def source(w, approval):
    css = stylesheet(w, approval["repo"], approval["base"])
    if len(css) != approval["css_bytes"] or len(css) > 32768 or hashlib.sha256(css).hexdigest() != approval["css_sha256"]:
        raise w.Halt("Unexpected stylesheet")
    return css


def validate(w, original, candidate):
    if not candidate.startswith(original) or len(candidate) > len(original) + 4096:
        raise w.Halt("Expected a bounded append-only stylesheet change")
    extra = candidate[len(original):].decode()
    if not candidate.endswith(b"\n") or not extra.strip() or re.search(r'url|@import|[<>\\]|/\*', extra, re.I):
        raise w.Halt("Unexpected or empty CSS addition")
    return extra


def generate(w, name, css, brief, *, revise=False):
    scope = ("Replace only the previously appended gradient section starting at the second "
             "body rule. Preserve the original prefix byte for byte. " if revise else "Append CSS only. ")
    folder = "/tmp/assignment-" + secrets.token_hex(8)
    run = ("exec", "--no-progress")
    w.sbx(*run, name, "sh", "-ec",
          'umask 077; mkdir "$1"; printf %s "$2" | base64 -d > "$1/style.css"',
          "stage", folder, base64.b64encode(css).decode())
    args = (*run, "-w", folder, name)
    result = w.command("caffeinate", "-i", "sbx", "--no-input", *args, "codex", "exec",
                       "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write",
                       "Edit only style.css in this directory. " + scope + "No comments, "
                       "URLs or imports. No network or installs. " + brief)
    if result[0]:
        raise w.Halt("Worker execution failed")
    encoded = w.sbx(*args, "sh", "-ec",
                    'test -f style.css && test ! -L style.css; head -c 40000 style.css | base64')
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
    w.populate(folder, {"style.css": candidate})
    record = dict(peer=peer, worker=home.name, stage="checking",
                  candidate=hashlib.sha256(candidate).hexdigest())
    w.save(root / "result.json", record)
    w.create(peer, folder, limited=True)
    with w.active(peer):
        w.check_scope(peer, verifier=True)
        w.preflight(peer, folder)
        result = w.sbx("exec", "--no-progress", "-w", str(folder), peer,
                       "python3", "-c", GRADIENT_CHECK, approval["css_sha256"],
                       str(approval["css_bytes"]))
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


def revision_input(w, root, approval, original, revision, receipt):
    branch, head, feedback = revision
    if (not re.fullmatch(r"agent/[A-Za-z0-9_-]+", branch)
            or not branch.startswith(f"agent/{receipt['issue']}-")
            or not re.fullmatch("[a-f0-9]{40}", head)):
        raise w.Halt("Expected agent/ISSUE-description and a full reviewed commit SHA")
    if not feedback.strip() or len(feedback) > 4000 or "\0" in feedback:
        raise w.Halt("Expected 1 to 4000 characters of reviewed feedback")
    parent = json.loads((root / "result.json").read_text())
    if (parent["stage"] != "review" or parent["worker"] != approval["worker"]
            or any(parent[k] != approval[k] for k in FIELDS)
            or hashlib.sha256((root / "style.css").read_bytes()).hexdigest() != parent["candidate"]):
        raise w.Halt("Original review missing or changed")
    check_head(w, receipt["repo"], branch, head)
    css = stylesheet(w, receipt["repo"], head)
    validate(w, original, css)
    digest = hashlib.sha256(feedback.encode()).hexdigest()
    receipt.update(review_branch=branch, reviewed_head=head, feedback_sha256=digest,
                   reviewed_css=hashlib.sha256(css).hexdigest())
    dest = root / ("revision-" + head + "-" + digest)
    return css, dest


def run(w, receipt, dry_run, revision=None):
    path = w.ROOT / "approvals" / (receipt["content_sha256"] + ".json")
    if not path.is_file():
        if dry_run and not revision:
            return False
        raise w.Halt("Live assignment requires a reviewed host approval")
    approval = json.loads(path.read_text())
    home = matching(w, receipt, approval)
    if not isinstance(approval.get("brief"), str) or not approval["brief"].strip():
        raise w.Halt("Missing reviewed assignment brief")
    with (home / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
        original = css = source(w, approval)
        dest = w.ROOT / ("assignment-" + receipt["content_sha256"])
        brief = approval["brief"]
        if revision:
            css, dest = revision_input(w, dest, approval, original, revision, receipt)
            brief += "\nReviewed feedback supersedes conflicting design details:\n" + revision[2]
        if dest.exists():
            raise w.Halt("Assignment already reserved. Review the existing record.")
        if dry_run:
            print("Approved stylesheet and stopped worker checked")
            return False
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
                candidate = generate(w, name, css, brief, revise=bool(revision))
            if candidate == css:
                raise w.Halt("Worker returned an unchanged stylesheet")
            validate(w, original, candidate)
            record("verifying", candidate=hashlib.sha256(candidate).hexdigest())
            peer = verify(w, home, candidate, approval)
            recheck()
            patch = difflib.unified_diff(css.decode().splitlines(True), candidate.decode().splitlines(True),
                                         "a/style.css", "b/style.css")
            (dest / "candidate.patch").write_text("".join(patch))
            (dest / "style.css").write_bytes(candidate)
            record("review", verifier=peer)
            return True
        except BaseException:
            record("interrupted", last_stage=receipt["stage"])
            raise


def review(w, repo, number):
    """Show local review artifacts even if the issue or its branch changed."""
    rows = []
    for path in w.ROOT.glob("assignment-*/result.json"):
        parent = json.loads(path.read_text())
        if parent["repo"].lower() != repo.lower() or parent["issue"] != number:
            continue
        for record in [path, *path.parent.glob("revision-*/result.json")]:
            data = json.loads(record.read_text())
            entry = dict(time=data["time"], stage=data["stage"],
                         input_commit=data.get("reviewed_head", data["base"]),
                         candidate=data.get("candidate"), record=str(record))
            if data["stage"] == "review":
                entry["patch"] = str(record.with_name("candidate.patch"))
            rows.append(entry)
    if not rows:
        raise w.Halt("No local assignments for this issue")
    print(json.dumps(sorted(rows, key=lambda row: row["time"]), indent=2))
    return 0
