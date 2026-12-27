"""Classify untrusted GitHub text locally. Draft only selected feedback and require approval."""
import hashlib
import json
import re

import reply_model


def classify(text, state=None):
    if "?" in text or re.search(r"\b(explain|clarify|trade-offs)\b", text, re.I):
        return "question"
    if state == "CHANGES_REQUESTED" or re.match(
            r"^(please\s+)?(change|replace|remove|add|move|update|fix|rename)\b", text, re.I):
        return "revision"
    if state == "APPROVED" or text.lower().strip(".!") in ("approved", "lgtm", "looks good"):
        return "approval"
    return "ambiguous"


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
            binding = [data["repo"], data["issue"], pr["number"], pr["headRefOid"],
                       anchor, item.get("root"), node["updatedAt"], state, text]
            item["binding"] = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
            item["_text"] = text
            items.append(item)
    return items, partial


def handle(w, path, data, result, approval, draft=None):
    if approval or draft:
        import default_profile
        default_profile.require_enabled(w, data["repo"])
    sent_path = path.with_name("replies.json")
    sent = json.loads(sent_path.read_text()) if sent_path.exists() else {}
    # sync.json is replaced even when closed PRs have no feedback.
    index = path.with_name("reply-bindings.json")
    bindings = json.loads(index.read_text()) if index.exists() else {}
    eligible = (result["state"] == result["issue_state"] == "OPEN" and data["stage"] == "review")
    items = result.get("feedback", []) if eligible else []
    previous = path.with_name("sync.json")
    prior = json.loads(previous.read_text()) if previous.exists() else {}
    cached = {i["binding"]: i for i in prior.get("feedback", []) if "binding" in i and "reply" in i
              and (i.get("version") == reply_model.DRAFT_VERSION or i.get("key") in sent)}
    if draft and (result.get("partial_feedback") or not any(
            i["anchor"] == draft and i["kind"] != "approval" for i in items)):
        raise w.Halt("Expected one current comment on an open, fully synced PR")
    for item in result.get("feedback", []):
        text = item.pop("_text")
        binding = item["binding"]
        if not eligible:
            continue
        if bindings.get(binding) in sent:
            item["key"] = bindings[binding]
            continue
        if binding in cached and cached[binding].get("key") in sent:
            item.update(cached[binding])
            continue
        if binding in cached:
            reply = reply_model.validate(w, cached[binding]["reply"])
        elif draft == item["anchor"]:
            reply = reply_model.generate(w, data, text)
        else:
            continue
        key = hashlib.sha256(json.dumps([binding, reply]).encode()).hexdigest()[:20]
        item.update(reply=reply, key=key, version=reply_model.DRAFT_VERSION)
    if approval:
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
        bindings[item["binding"]] = approval
        w.save(index, bindings)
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
        elif item["kind"] != "approval" and not result["partial_feedback"]:
            print(f"To draft: ./agent sync {data['repo']} {data['issue']} --draft-reply {item['anchor']}")
