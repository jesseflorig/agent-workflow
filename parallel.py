"""Concurrent synthetic isolation test. Only the primary worker has a key."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import identities

# Print only the response status, never headers, response bodies or credentials.
MODELS = """
import os
from urllib.request import build_opener, Request, HTTPRedirectHandler
from urllib.error import HTTPError

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

# Respect the same HTTPS proxy configuration as the Codex client.
request = Request("https://api.openai.com/v1/models")
key = os.environ.get("OPENAI_API_KEY")
if key:
    request.add_unredirected_header("Authorization", "Bearer " + key)
try:
    with build_opener(NoRedirect).open(request, timeout=15) as response:
        print(response.status)
except HTTPError as error:
    print(error.code)
"""

JOB = """
set -eu
test -s index.html && test ! -e "$1" && test ! -w "$1" || exit 12
date +%s
if [ "$2" = secondary ]; then
  sed 's/resum.pdf/resume.pdf/' index.html > fixed
  mv fixed index.html
fi
sh check.sh
sleep 4
test ! -e "$1/index.html" || exit 13
date +%s
"""


def overlap(results):
    (a, b), (c, d) = [map(int, result.split()) for result in results]
    # Integer timestamps can overstate the intersection by up to one second.
    return max(0, min(b, d) - max(a, c) - 1)


def run(w, home, state):
    worker = state["id"]
    if state["stage"] != "passed" or not state.get("scoped_key"):
        raise RuntimeError("Parallel check requires a passed scoped trial")
    reuse = home / "reuse.json"
    if reuse.exists() and json.loads(reuse.read_text())["stage"] != "passed":
        raise RuntimeError("Finish the follow-up before testing isolation")
    primary = home / "worker"
    original = w.snapshot(primary)
    expected = w.LABEL if reuse.exists() else w.FIX
    recovery = home / "recover.json"
    if recovery.exists():
        if json.loads(recovery.read_text())["stage"] != "passed":
            raise RuntimeError("Finish the recovery trial before testing isolation")
        expected = w.DOWNLOAD
    if original["index.html"] != expected:
        raise w.Halt("Primary fixture differs from verified result")
    peer = identities.isolation(worker)
    root = home / peer
    root.mkdir()
    (root / "marker").write_text("synthetic")
    secondary = root / "worker"
    w.populate(secondary, w.FILES)
    path = root / "result.json"
    print("Evidence", path, flush=True)
    result = dict(start=w.now(), worker=worker, peer=peer, stage="preparing")

    def record(stage):
        result.update(stage=stage, updated=w.now())
        w.save(path, result)
        print(stage, flush=True)

    def execute(name, folder, *args):
        return w.sbx("exec", "--no-progress", "-w", str(folder), name, *args)

    record("preflight")
    try:
        with ExitStack() as stack:
            w.check_scope(worker)
            if not w.openai_entry(worker):
                raise w.Halt("Primary key missing")
            w.create(peer, secondary, limited=True)
            stack.enter_context(w.active(peer))
            w.check_scope(peer, verifier=True)
            w.preflight(peer, secondary)
            stack.enter_context(w.active(worker))
            w.preflight(worker, primary)
            w.reuse_worker(worker)
            record("checking-credentials")
            for role, name, directory, expected in [
                ("secondary", peer, secondary, "401"),
                ("primary", worker, primary, "200"),
            ]:
                status = execute(name, directory, "python3", "-c", MODELS)
                result[role + "_http"] = status if status in ("200", "401", "403") else "unknown"
                if status != expected:
                    raise w.Halt("Unexpected OpenAI API response for " + role)
            record("running")
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(execute, n, own, "sh", "-c", JOB, "probe", str(other), role)
                        for n, own, other, role in [(worker, primary, secondary, "primary"),
                                                    (peer, secondary, primary, "secondary")]]
                seconds = overlap([job.result() for job in jobs])
            result["overlap_seconds_lower_bound"] = seconds
            if not seconds:
                raise w.Halt("Concurrent execution unconfirmed")
            w.check_scope(peer, verifier=True)
        if w.snapshot(primary) != original or w.snapshot(secondary) != {**w.FILES, "index.html": w.FIX}:
            raise w.Halt("Unexpected workspace changes")
    except BaseException:
        record("incomplete")
        raise
    record("passed")
    return 0
