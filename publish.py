"""Host-only publication of a reviewed single-file commit to a preview branch."""
import fcntl
import hashlib
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import assignment


def evidence(w, path, data):
    verifier = data["verifier"]
    if not re.fullmatch("peer-[0-9a-f]{12}", verifier):
        raise w.Halt("Invalid verifier identity")
    proof = json.loads((w.ROOT / data["worker"] / verifier / "result.json").read_text())
    content = path.with_name(assignment.filename(data)).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if (proof["stage"] != "passed" or proof["peer"] != verifier
            or proof["worker"] != data["worker"] or proof["candidate"] != digest
            or proof.get("profile", "gradient") != data.get("profile", "gradient")
            or digest != data["candidate"]):
        raise w.Halt("Candidate and verifier evidence disagree")
    return content


def check_checkout(w, git, data, branch, head, content):
    repo = data["repo"]
    file = assignment.filename(data)
    urls = {f"git@github.com:{repo}", f"https://github.com/{repo}"}
    destination = git("remote", "get-url", "--push", "--all", "origin")
    if destination.removesuffix(".git") not in urls:
        raise w.Halt("Expected a single GitHub push destination for the approved repository")
    if (git("symbolic-ref", "--short", "HEAD") != branch or git("rev-parse", "HEAD") != head
            or git("status", "--porcelain", "--untracked-files=all")):
        raise w.Halt("Expected a clean checkout of the exact preview branch and commit")
    parent = data.get("reviewed_head", data["base"])
    if git("show", "-s", "--format=%P", head) != parent:
        raise w.Halt("Expected one commit on the reviewed input")
    # Check both the revision delta and the complete change from the approved base.
    git("merge-base", "--is-ancestor", data["base"], head)
    for start in {parent, data["base"]}:
        delta = git("diff-tree", "--no-commit-id", "--raw", "-r", "--no-renames", start, head)
        if not re.fullmatch(r":100644 100644 [a-f0-9]+ [a-f0-9]+ M\t" + re.escape(file), delta):
            raise w.Halt(f"Only a regular {file} modification can be published")
    git("diff", "--check", data["base"], head)
    # Compare raw blob identities without decoding or stripping trailing whitespace.
    blob = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
    if git("rev-parse", head + ":" + file) != blob:
        raise w.Halt("Commit does not contain the verified file")
    return destination


def preview(w, repo, head):
    def api(endpoint):
        return json.loads(w.require("gh", "api", "--hostname", "github.com",
                                    f"repos/{repo}/deployments{endpoint}"))

    for item in api(f"?sha={head}&environment=Preview&per_page=100"):
        if (item["sha"] != head or item["environment"] != "Preview"
                or (item.get("creator") or {}).get("login") != "vercel[bot]"):
            continue
        statuses = api(f"/{int(item['id'])}/statuses?per_page=1")
        if not statuses:
            break
        status = statuses[0]
        if (status.get("creator") or {}).get("login") != "vercel[bot]":
            break
        if status["state"] in ("failure", "error", "inactive"):
            return {"state": "failed"}
        url = status.get("environment_url") or ""
        if status["state"] == "success" and re.fullmatch(r"https://[a-zA-Z0-9-]+\.vercel\.app/?", url):
            return {"state": "success", "url": url}
        break
    return {"state": "unverified"}


def find_draft(w, data, branch, head, expected=None):
    """Never revive a closed PR or push into a branch under unrelated review."""
    from urllib.parse import quote
    repo = data["repo"]
    owner = repo.split("/")[0]
    query = quote(owner + ":" + branch, safe="")
    pulls = json.loads(w.require("gh", "api", "--hostname", "github.com",
                                 f"repos/{repo}/pulls?state=all&head={query}&per_page=2"))
    if not pulls and expected is None:
        return None
    if len(pulls) != 1:
        raise w.Halt("Missing or ambiguous branch PR. Reconcile before publishing.")
    pr = pulls[0]
    source, target = pr["head"], pr["base"]
    if (pr["state"] != "open" or pr["draft"] is not True
            or source["ref"] != branch or source["sha"] != head
            or target["ref"] != data["branch"] or target["sha"] != data["base"]
            or any((side.get("repo") or {}).get("full_name") != repo for side in (source, target))
            or (expected is not None and pr["number"] != expected)):
        raise w.Halt("Branch PR is closed, ready, or mismatched. Review it before publishing.")
    return dict(number=pr["number"], url=f"https://github.com/{repo}/pull/{pr['number']}")


def browser_passed(path, data):
    receipt = path.with_name("browser.json")
    if not receipt.is_file():
        return False
    return json.loads(receipt.read_text()) == {
        "base": data["base"], "candidate": data["candidate"],
        "widths": [320, 607, 608, 1024], "name": "Resume (PDF)", "overflow": 0,
    }


def draft_text(data, head, url):
    if data.get("profile") == "resume-label":
        title = "Identify the résumé as a PDF in the navigation"
        details = ("The verifier confirmed the label is now Resume (PDF) and reversing that change "
                   "reproduces the original HTML exactly. The local PDF resolved at the pinned commit. ")
        if data.get("browser_passed"):
            details += ("Chrome reported the accessible name “Resume (PDF)” and zero horizontal "
                        "overflow at 320, 607, 608 and 1024 CSS pixels.")
        else:
            details += "Check the accessible name and horizontal overflow at 320, 607, 608 and 1024 CSS pixels."
    elif data.get("profile") == "source-link":
        title = "Point the footer Source link directly to the canonical repository"
        details = "The verifier checked all eight links and confirmed only the Source destination changed."
        old = data.get("old_url")
        if old and re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", old):
            details += f"\n\n- Before — {old}\n- After — https://github.com/{data['repo']}"
    else:
        title = "Add a monochrome gradient with reduced-motion support"
        details = ("The verifier checked the original stylesheet prefix and gradient and motion markers. "
                   "Review appearance, contrast, keyboard focus and reduced motion in the preview.")
    body = (f"Refs #{data['issue']}\n\n{details}\n\n"
            f"Only `{assignment.filename(data)}` changed. The committed file matches the independent "
            f"verifier digest and passed `git diff --check`.\n\n[Vercel preview for `{head[:12]}`]({url})")
    return title, body


def ensure_draft(w, data, branch, head, url, expected):
    existing = find_draft(w, data, branch, head, expected)
    if existing:
        return existing
    title, body = draft_text(data, head, url)
    created = json.loads(w.require("gh", "api", "--hostname", "github.com", "--method", "POST",
                                  f"repos/{data['repo']}/pulls", "-f", "head=" + branch,
                                  "-f", "base=" + data["branch"], "-F", "draft=true",
                                  "-f", "title=" + title, "-f", "body=" + body))
    return find_draft(w, data, branch, head, created["number"])


def automatic(w, receipt, dry_run):
    repo, number = receipt["repo"], receipt["issue"]
    path, data = assignment.latest_review(w, repo, number)
    if path != w.ROOT / ("assignment-" + receipt["content_sha256"]) / "result.json":
        raise w.Halt("Expected the original verified assignment for this issue")
    assignment.matching(w, receipt, data)
    branch = f"agent/{number}-{data.get('profile', 'gradient')}"
    args = SimpleNamespace(repo=repo, number=number, branch=branch, head=data["base"],
                           checkout=path.parent / "site", dry_run=dry_run)
    return run(w, args, expected_review=(path, data))


def prepare(w, args, data, content):
    controller = Path(__file__).resolve().parent
    source = controller.parent / data["repo"].split("/")[1]
    def git(folder, *cmd):
        return w.require("git", "-C", str(folder), *cmd)

    if args.checkout.is_symlink():
        raise w.Halt("Unexpected checkout symlink")
    repo = data["repo"]
    if not args.checkout.exists():
        if args.dry_run:
            raise w.Halt("No prepared checkout. Resume without --dry-run to create one.")
        url = git(source, "remote", "get-url", "--push", "--all", "origin")
        if url.removesuffix(".git") not in {f"git@github.com:{repo}", f"https://github.com/{repo}"}:
            raise w.Halt("Expected a sibling checkout of the approved GitHub repository")
        if git(source, "rev-parse", "--show-toplevel") != str(source):
            raise w.Halt("Unexpected source checkout")
        if w.command("git", "-C", str(source), "cat-file", "-e", data["base"] + "^{commit}")[0]:
            git(source, "fetch", "--no-tags", url, data["base"])
        git(source, "worktree", "add", "-b", args.branch, str(args.checkout), data["base"])
    if git(args.checkout, "rev-parse", "--show-toplevel") != str(args.checkout.resolve()):
        raise w.Halt("Expected an isolated assignment checkout")
    url = git(args.checkout, "remote", "get-url", "--push", "--all", "origin")
    if url.removesuffix(".git") not in {f"git@github.com:{repo}", f"https://github.com/{repo}"}:
        raise w.Halt("Unexpected assignment remote")
    head = git(args.checkout, "rev-parse", "HEAD")
    if head != data["base"] or args.dry_run:
        return head
    if (git(args.checkout, "symbolic-ref", "--short", "HEAD") != args.branch
            or git(args.checkout, "status", "--porcelain", "--untracked-files=all")):
        raise w.Halt("Expected a clean assignment worktree")
    file = assignment.filename(data)
    target = args.checkout / file
    if target.is_symlink() or not target.is_file():
        raise w.Halt("Expected a regular assignment file")
    name = git(controller, "config", "user.name")
    email = git(controller, "config", "user.email")
    if not email.endswith("@users.noreply.github.com"):
        raise w.Halt("Configure a GitHub noreply email in the controller checkout")
    target.write_bytes(content)
    title, _ = draft_text(data, head, "")
    git(args.checkout, "-c", "user.name=" + name, "-c", "user.email=" + email,
        "commit", "-m", title, "--", file)
    return git(args.checkout, "rev-parse", "HEAD")


def run(w, args, expected_review=None):
    repo, number, branch, head = args.repo, args.number, args.branch, args.head
    assignment.validate_preview(w, number, branch, head)
    path, data = assignment.latest_review(w, repo, number)
    if expected_review and expected_review != (path, data):
        raise w.Halt("Assignment changed before publication")
    worker = data["worker"]
    if not re.fullmatch("trial-[0-9a-f]{12}", worker):
        raise w.Halt("Invalid review worker")
    with (w.ROOT / worker / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if assignment.latest_review(w, repo, number) != (path, data):
            raise w.Halt("Review changed while acquiring lock")
        if data["stage"] != "review" or data.get("decision") == "declined":
            raise w.Halt("Deferred reviews cannot be published")
        if branch == data["branch"] or data.get("review_branch", branch) != branch:
            raise w.Halt("Preview branch mismatch")
        for record_path, prior in assignment.records(w, repo, number):
            if prior["content_sha256"] == data["content_sha256"]:
                assignment.check_synced_state(w, record_path)
        content = evidence(w, path, data)
        if data.get("profile") == "resume-label":
            data = dict(data, browser_passed=browser_passed(path, data))
        current = w.check_assignment(repo, number)
        assignment.matching(w, current, data)

        def git(*cmd):
            return w.require("git", "-C", str(args.checkout.resolve()), *cmd)

        if expected_review:
            head = prepare(w, args, data, content)
            assignment.validate_preview(w, number, branch, head)
        destination = check_checkout(w, git, data, branch, head, content)
        ref = "refs/heads/" + branch
        receipt = path.with_name("publication.json")
        previous = {}
        if receipt.exists():
            previous = json.loads(receipt.read_text())
            if previous["head"] != head or previous["branch"] != branch:
                raise w.Halt("Existing publication targets another commit or branch")

        def remote():
            line = git("ls-remote", "--heads", "--refs", destination, ref)
            if not line:
                return None
            sha, remote_ref = line.split()
            if remote_ref != ref:
                raise w.Halt("Unexpected remote ref")
            return sha

        tip = remote()
        if tip != head and (tip != data.get("reviewed_head") or receipt.exists()):
            raise w.Halt("Unexpected remote branch state. Reconcile before publishing.")
        expected = previous.get("pr", {}).get("number")
        existing = find_draft(w, data, branch, tip, expected)
        if existing:
            expected = existing["number"]
        if args.dry_run:
            print("Already published" if tip == head else "Would push", head, branch)
            print("Would reuse " + existing["url"] if existing else "Would create draft after preview success")
            return 0
        if tip != head:
            git("push", "--no-follow-tags", "--recurse-submodules=no", destination, head + ":" + ref)
            if remote() != head:
                raise w.Halt("Remote commit unconfirmed after push")
        record = dict(head=head, branch=branch, candidate=data["candidate"], checked=w.now())
        if existing:
            record["pr"] = existing
        if not receipt.exists():
            w.save(receipt, dict(record, preview={"state": "unverified"}))
        print("Published", head, branch, flush=True)
        record["preview"] = preview(w, repo, head)
        if expected_review:
            for _ in range(12):
                if record["preview"]["state"] != "unverified":
                    break
                print("Waiting for Vercel preview", flush=True)
                time.sleep(5)
                record["preview"] = preview(w, repo, head)
        w.save(receipt, record)
        print("Vercel preview", record["preview"].get("url", record["preview"]["state"]))
        if record["preview"]["state"] == "unverified":
            if expected_review:
                print(f"Resume with ./agent assign {repo} {number} --resume")
            else:
                print("Repeat this command to check again. An unchanged remote head skips the push.")
        if record["preview"]["state"] != "success":
            return 1
        assignment.matching(w, w.check_assignment(repo, number), data)
        if remote() != head:
            raise w.Halt("Remote head changed before draft creation")
        record["pr"] = ensure_draft(w, data, branch, head, record["preview"]["url"], expected)
        w.save(receipt, record)
        print("Draft PR", record["pr"]["url"])
        return 0
