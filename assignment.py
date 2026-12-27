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


def source(w, approval):
    # Read a single pinned Git blob without checking out or running repository code.
    encoded = w.require("gh", "api", "--hostname", "github.com",
                        "repos/{repo}/contents/style.css?ref={base}".format(**approval),
                        "--jq", ".content")
    css = base64.b64decode("".join(encoded.split()), validate=True)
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


def generate(w, name, css, brief):
    folder = "/tmp/assignment-" + secrets.token_hex(8)
    run = ("exec", "--no-progress")
    w.sbx(*run, name, "sh", "-ec",
          'umask 077; mkdir "$1"; printf %s "$2" | base64 -d > "$1/style.css"',
          "stage", folder, base64.b64encode(css).decode())
    args = (*run, "-w", folder, name)
    result = w.command("caffeinate", "-i", "sbx", "--no-input", *args, "codex", "exec",
                       "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write",
                       "Edit only style.css in this directory. Append CSS only, without comments, "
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


def run(w, receipt, dry_run):
    path = w.ROOT / "approvals" / (receipt["content_sha256"] + ".json")
    if not path.is_file():
        if dry_run:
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
        css = source(w, approval)
        dest = w.ROOT / ("assignment-" + receipt["content_sha256"])
        if dest.exists():
            raise w.Halt("Assignment already reserved. Review the existing record.")
        if dry_run:
            print("Approved stylesheet and stopped worker checked")
            return False
        dest.mkdir()

        def record(stage, **details):
            receipt.update(stage=stage, **details)
            w.save(dest / "result.json", receipt)
            print(stage, dest.name, flush=True)

        record("reserved", worker=name)
        try:
            with w.active(name):
                w.preflight(name, home / "worker")
                w.reuse_worker(name)
                matching(w, w.check_assignment(receipt["repo"], receipt["issue"]), approval)
                record("working")
                candidate = generate(w, name, css, approval["brief"])
            validate(w, css, candidate)
            record("verifying", candidate=hashlib.sha256(candidate).hexdigest())
            peer = verify(w, home, candidate, approval)
            matching(w, w.check_assignment(receipt["repo"], receipt["issue"]), approval)
            patch = difflib.unified_diff(css.decode().splitlines(True), candidate.decode().splitlines(True),
                                         "a/style.css", "b/style.css")
            (dest / "candidate.patch").write_text("".join(patch))
            (dest / "style.css").write_bytes(candidate)
            record("review", verifier=peer)
            return True
        except BaseException:
            record("interrupted", last_stage=receipt["stage"])
            raise
