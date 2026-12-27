"""Read GitHub on demand. Posting requires explicit approval of a fresh draft."""
import fcntl
import hashlib
import json
import identities
import re
import subprocess

import assignment
import feedback


QUERY = """query($owner:String!, $repo:String!, $issue:Int!, $pr:Int!) {
  repository(owner:$owner, name:$repo) {
    nameWithOwner
    issue(number:$issue) { state }
    pullRequest(number:$pr) {
      number state isDraft headRefName headRefOid baseRefName reviewDecision
      headRepository { nameWithOwner }
      mergeCommit { oid }
      comments(last:50) { totalCount pageInfo { hasPreviousPage } nodes { databaseId updatedAt body author { __typename } } }
      reviews(last:50) { totalCount pageInfo { hasPreviousPage } nodes { state databaseId updatedAt body author { __typename } } }
      reviewThreads(first:100) { nodes { isResolved isOutdated comments(last:10) { totalCount pageInfo { hasPreviousPage } nodes { databaseId updatedAt body author { __typename } } } } pageInfo { hasNextPage } }
      commits(last:1) { nodes { commit { oid statusCheckRollup { state } } } }
    }
  }
}"""


def fetch(w, data, number):
    owner, repo = data["repo"].split("/")
    result = json.loads(w.require("gh", "api", "graphql", "--hostname", "github.com",
                                 "-f", "query=" + QUERY, "-f", "owner=" + owner,
                                 "-f", "repo=" + repo, "-F", "issue=" + str(data["issue"]),
                                 "-F", "pr=" + str(number)))
    repository = result["data"]["repository"]
    if result.get("errors") or not repository or repository["nameWithOwner"] != data["repo"]:
        raise w.Halt("Repository unavailable or changed")
    return repository


def snapshot(w, data, publication, number):
    repository = fetch(w, data, number)
    pr = repository["pullRequest"]
    if (not pr or pr["number"] != number or not repository["issue"]
            or (pr["headRepository"] or {}).get("nameWithOwner") != data["repo"]
            or pr["headRefName"] != publication["branch"] or pr["baseRefName"] != data["branch"]
            or pr["headRefOid"] != publication["head"]):
        raise w.Halt("PR identity, base branch or published head changed")
    threads = pr["reviewThreads"]
    commits = pr["commits"]["nodes"]
    if len(commits) != 1 or commits[0]["commit"]["oid"] != publication["head"]:
        raise w.Halt("Cannot bind checks to published head")
    checks = commits[0]["commit"]["statusCheckRollup"]
    result = dict(pr=number, checked=w.now(), head=publication["head"], state=pr["state"],
                  issue_state=repository["issue"]["state"], draft=pr["isDraft"],
                  review=pr["reviewDecision"], checks=checks["state"] if checks else "UNVERIFIED",
                  comments=pr["comments"]["totalCount"], reviews=pr["reviews"]["totalCount"],
                  unresolved=sum(not t["isResolved"] for t in threads["nodes"]),
                  partial_threads=threads["pageInfo"]["hasNextPage"])
    if pr["state"] == "MERGED":
        sha = (pr["mergeCommit"] or {}).get("oid", "")
        if not re.fullmatch("[a-f0-9]{40}", sha):
            raise w.Halt("Missing merge commit")
        import repository as edits
        if edits.wide(data):
            edits.check_remote_tree(w, data, sha)
        else:
            content = assignment.read_file(w, data["repo"], sha, assignment.filename(data))
            if hashlib.sha256(content).hexdigest() != data["candidate"]:
                raise w.Halt("Merged file differs from verified candidate")
        result.update(merge=sha, outcome="merged")
    elif pr["state"] == "CLOSED":
        result["outcome"] = "deferred"
    elif pr["state"] == "OPEN":
        result["feedback"], result["partial_feedback"] = feedback.collect(data, pr)
        result["outcome"] = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested"}.get(
            pr["reviewDecision"], "draft" if pr["isDraft"] else "review")
    else:
        raise w.Halt("Unknown PR state")
    return result


def tracked_review(w, repo, number):
    # A local revision can be awaiting publication while the earlier PR is still active.
    published = [(path, data) for path, data in assignment.records(w, repo, number)
                 if data["stage"] in ("review", "deferred") and path.with_name("publication.json").exists()]
    if not published:
        return assignment.latest_review(w, repo, number)
    return max(published, key=lambda item: item[1]["time"])


def sync_one(w, path, data, approval=None, draft=None):
    if not identities.worker(data["worker"]):
        raise w.Halt("Invalid worker identity")
    with (w.ROOT / data["worker"] / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if tracked_review(w, data["repo"], data["issue"]) != (path, data):
            raise w.Halt("Review changed during sync")
        receipt = path.with_name("publication.json")
        if not receipt.exists():
            return "deferred locally" if data["stage"] == "deferred" else "no publication"
        publication = json.loads(receipt.read_text())
        if publication["candidate"] != data["candidate"]:
            raise w.Halt("Publication digest mismatch")
        assignment.validate_preview(w, data["issue"], publication["branch"], publication["head"])
        pr = publication.get("pr")
        legacy = path.with_name("draft.json")
        if not pr and legacy.exists():
            pr = json.loads(legacy.read_text())
            if pr["headRefOid"] != publication["head"] or pr["baseRefName"] != data["branch"]:
                raise w.Halt("Legacy draft mismatch")
        if not pr:
            return "published without a tracked PR"
        result = snapshot(w, data, publication, pr["number"])
        feedback.handle(w, path, data, result, approval, draft)
        w.save(path.with_name("sync.json"), result)
        unresolved = str(result["unresolved"]) + ("+" if result["partial_threads"] else "")
        local = " (locally deferred)" if data["stage"] == "deferred" else ""
        return (f"PR #{result['pr']} {result['outcome']}{local}, issue {result['issue_state']}, "
                f"checks {result['checks']}, comments {result['comments']}, "
                f"reviews {result['reviews']}, unresolved threads {unresolved}")


def run(w, repo=None, number=None, approval=None, draft=None):
    if draft is not None and (not repo or not re.fullmatch(r"(?:issuecomment-|pullrequestreview-|discussion_r)[0-9]+", draft)):
        raise w.Halt("Specify one repository, issue and comment anchor")
    if approval is not None and (not repo or not re.fullmatch("[0-9a-f]{20}", approval)):
        raise w.Halt("Specify one repository, issue and reply key")
    if (repo is None) != (number is None):
        raise w.Halt("Use sync alone or sync OWNER/REPO ISSUE")
    if repo is not None:
        targets = [(repo, number)]
    else:
        targets = set()
        for path in w.ROOT.glob("assignment-*/result.json"):
            data = json.loads(path.read_text())
            if data["stage"] in ("review", "deferred"):
                targets.add((data["repo"], data["issue"]))
        if not targets:
            print("No tracked reviews")
    failed = False
    for name, issue in sorted(targets):
        try:
            path, data = tracked_review(w, name, issue)
            status = sync_one(w, path, data, approval, draft)
        except (w.Halt, RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
            status = "sync failed: " + (str(error) if isinstance(error, w.Halt) else type(error).__name__)
            failed = True
        print(name, "#" + str(issue), status)
    return int(failed)
