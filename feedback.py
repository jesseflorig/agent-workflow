"""Classify untrusted GitHub text locally. Only fixed, reviewed prose may be posted."""
import hashlib
import json
import re


def classify(text, state=None):
    if "?" in text or re.search(r"\b(explain|clarify|trade-offs)\b", text, re.I):
        return "question"
    if state == "CHANGES_REQUESTED" or re.match(
            r"^(please\s+)?(change|replace|remove|add|move|update|fix|rename)\b", text, re.I):
        return "revision"
    if state == "APPROVED" or text.lower().strip(".!") in ("approved", "lgtm", "looks good"):
        return "approval"
    return "ambiguous"


def response(data, kind, text):
    if kind == "question" and data.get("profile") == "resume-label" and all(
            re.search(r"\b" + word + r"\b", text, re.I) for word in ("pdf", "title", "resume")):
        return (f"I recommend keeping **Resume (PDF)** visible. Moving PDF to `title` would shorten "
                f"the label, but it would miss issue #{data['issue']}’s visible-label requirement. "
                "The link text would still give the link the accessible name “Resume”. A tooltip "
                "can be hard to access by keyboard or touch, and screen readers may omit it. "
                "Changing the title would also break the current `a[title=\"Resume\"]:hover` selector. "
                "See [W3C guidance on link titles](https://www.w3.org/WAI/WCAG22/Techniques/html/H33).")
    if kind == "ambiguous":
        return "Could you clarify the outcome you want and whether you’re asking for a code change?"
    return None


def collect(data, pr):
    groups = [(pr["comments"], "issuecomment-"), (pr["reviews"], "pullrequestreview-")]
    for thread in pr["reviewThreads"]["nodes"]:
        if not thread["isResolved"] and not thread.get("isOutdated") and "comments" in thread:
            groups.append((thread["comments"], "discussion_r"))
    partial = pr["reviewThreads"]["pageInfo"]["hasNextPage"]
    items = []
    for group, source in groups:
        partial |= group.get("pageInfo", {}).get("hasPreviousPage", False)
        for node in group.get("nodes", []):
            text = node["body"].strip()
            state = node.get("state")
            if ((node["author"] or {}).get("__typename") != "User"
                    or state in ("DISMISSED", "PENDING") or not node["databaseId"]
                    or (not text and state not in ("APPROVED", "CHANGES_REQUESTED"))
                    or "<!-- agent-workflow:" in text):
                continue
            kind = classify(text, state)
            anchor = source + str(int(node["databaseId"]))
            item = dict(kind=kind, anchor=anchor)
            if source == "discussion_r":
                root = group["nodes"][0]["databaseId"]
                if not root:
                    partial = True
                    continue
                item["root"] = int(root)
            reply = response(data, kind, text)
            if reply:
                binding = [data["repo"], data["issue"], pr["number"], pr["headRefOid"],
                           anchor, item.get("root"), node["updatedAt"], text, reply]
                key = hashlib.sha256(json.dumps(binding).encode()).hexdigest()[:20]
                item.update(key=key, reply=reply)
            items.append(item)
    return items, partial


def handle(w, path, data, result, approval):
    sent_path = path.with_name("replies.json")
    sent = json.loads(sent_path.read_text()) if sent_path.exists() else {}
    eligible = (result["state"] == result["issue_state"] == "OPEN" and data["stage"] == "review")
    items = result.get("feedback", []) if eligible else []
    previous = path.with_name("sync.json")
    if approval:
        prior = json.loads(previous.read_text()) if previous.exists() else {}
        matches = [i for i in items if i.get("key") == approval]
        if (len(matches) != 1 or matches[0] not in prior.get("feedback", [])
                or approval in sent or result.get("partial_feedback")):
            raise w.Halt("Reply unavailable, stale, already attempted or incomplete. Sync again.")
        item = matches[0]
        repo, number = data["repo"], result["pr"]
        anchor = item["anchor"]
        body = item["reply"] + f"\n\n<!-- agent-workflow:{approval} -->"
        if anchor.startswith("discussion_r"):
            endpoint = f"repos/{repo}/pulls/{number}/comments/{item['root']}/replies"
        else:
            endpoint = f"repos/{repo}/issues/{number}/comments"
            body = f"[In reply to this comment](https://github.com/{repo}/pull/{number}#{anchor})\n\n" + body
        # Reserve before POST so a lost response cannot cause a duplicate.
        sent[approval] = "pending"
        w.save(sent_path, sent)
        w.require("gh", "api", "--hostname", "github.com", "--method", "POST", endpoint,
                  "-f", "body=" + body, "--silent")
        sent[approval] = "posted"
        w.save(sent_path, sent)
        print("Posted approved reply", approval)
    if result.get("partial_feedback"):
        print("Feedback incomplete. Review remaining comments on GitHub.")
    for item in items:
        key = item.get("key")
        print(item["kind"], f"https://github.com/{data['repo']}/pull/{result['pr']}#{item['anchor']}")
        if key in sent:
            print("Reply", sent[key])
        elif key:
            print("Draft:", item["reply"])
            if not result["partial_feedback"]:
                print(f"To post: ./agent sync {data['repo']} {data['issue']} --approve-reply {key}")
        elif item["kind"] == "question":
            print("Needs a human answer")
        elif item["kind"] == "revision":
            print("Review requested changes before revising")
