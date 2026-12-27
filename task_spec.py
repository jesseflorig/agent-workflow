"""Host-approved data only. Project verifier source never runs in the controller."""
import base64
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import quote

import readme_check


def digest(data):
    return hashlib.sha256(data).hexdigest()


def filename(data):
    name = data.get("file", "")
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\.[a-zA-Z0-9]{1,12}", name)
            or name.lower() in {"candidate.patch", "result.json", "publication.json", "sync.json",
                                "report.json", "browser.json", "draft.json", "replies.json", "reply-bindings.json"}):
        raise ValueError("Expected a safe top-level target file")
    return name


def historical(path, data):
    # Pre-contract records only stored the digest. Recover the name from local
    # evidence, without assuming a particular project or modifying the receipt.
    if "file" not in data and data.get("candidate") and data["stage"] in ("review", "deferred"):
        matches = [p.name for p in path.parent.iterdir()
                   if not p.is_symlink() and p.is_file() and p.stat().st_size <= 40000
                   and digest(p.read_bytes()) == data["candidate"]]
        if len(matches) == 1:
            data["file"] = matches[0]
    return data


README_CHECK = "builtin:readme-prose"


def readme_verifier():
    return Path(__file__).with_name("readme_check.py").read_bytes()


def verifier_path(w, approval, file):
    script = approval.get("check", "")
    if script == README_CHECK and file == "README.md":
        return script
    if (not isinstance(script, str) or not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.py", script)
            or script.lower() == file.lower()):
        raise w.Halt("Invalid project verifier path")
    return script


def prepare(w, approval, read_file):
    if approval.get("mode") not in ("append", "replace", "prose"):
        raise w.Halt("A reviewed file scope and pinned project verifier are required")
    try:
        file = filename(approval)
    except ValueError as error:
        raise w.Halt(str(error)) from None
    if not all(isinstance(approval.get(k), str) for k in ("source_sha256", "check", "profile")):
        raise w.Halt("Missing source, check or profile")
    if (type(approval.get("source_bytes")) is not int or not 0 < approval["source_bytes"] <= 32768
            or not re.fullmatch("[0-9a-f]{64}", approval.get("source_sha256", ""))):
        raise w.Halt("Invalid approved source identity")
    report = approval.get("report")
    if report is not None and (not isinstance(report, dict) or not isinstance(report.get("expected"), dict)
                               or not report["expected"] or not isinstance(report.get("summary"), str)
                               or not report["summary"].isprintable() or len(report["summary"]) > 1000):
        raise w.Halt("Invalid reviewed report")
    script = verifier_path(w, approval, file)
    args = approval.get("check_args", [])
    if not isinstance(args, list) or len(args) > 12 or not all(
            isinstance(v, str) and v.isprintable() and len(v) <= 512 for v in args):
        raise w.Halt("Invalid verifier arguments")
    for key, limit in (("title", 100), ("summary", 1000), ("context", 2000)):
        value = approval.get(key, "")
        if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
            raise w.Halt("Invalid reviewed project metadata")
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,48}", approval.get("profile", "")):
        raise w.Halt("Expected a reviewed task slug")
    if not isinstance(approval.get("assets", {}), dict):
        raise w.Halt("Invalid project assets")
    for name, oid in approval.get("assets", {}).items():
        if (not re.fullmatch(r"[\w -]+\.[A-Za-z0-9]+", name) or not isinstance(oid, str)
                or not re.fullmatch("[a-f0-9]{40}", oid)):
            raise w.Halt("Invalid pinned asset")
        endpoint = f"repos/{approval['repo']}/contents/{quote(name)}?ref={approval['base']}"
        if w.require("gh", "api", "--hostname", "github.com", endpoint,
                     "--jq", 'select(.type == "file" and .size > 0) | .sha') != oid:
            raise w.Halt("Pinned project asset changed")
    if approval["mode"] == "prose" or script == README_CHECK:
        if (approval["mode"] != "prose" or script != README_CHECK or args
                or not approval.get("default_profile")):
            raise w.Halt("Expected a trusted README policy")
        code = readme_verifier()
        original = read_file(w, approval["repo"], approval["base"], file)
        if digest(original) != approval["source_sha256"] or len(original) != approval["source_bytes"]:
            raise w.Halt("README source changed")
        args = [base64.b64encode(original).decode()]
    else:
        code = read_file(w, approval["repo"], approval["base"], script)
    if not 0 < len(code) <= 32768 or digest(code) != approval.get("check_sha256") or b"\0" in code:
        raise w.Halt("Unexpected project verifier")
    return (code.decode(), approval["source_sha256"], str(approval["source_bytes"]), *args)


def fragment(w, original, approval):
    if approval["mode"] in ("append", "prose"):
        return original
    if not all(isinstance(approval.get(k), str) and "\0" not in approval[k] for k in ("before", "after")):
        raise w.Halt("Expected text replacement boundaries")
    before = approval.get("before", "").encode()
    after = approval.get("after", "").encode()
    if (not before or not after or before == after or original.count(before) != 1
            or max(len(before), len(after)) > 4096):
        raise w.Halt("Expected one approved replacement")
    return before


def assemble(w, original, approval, snippet, edited):
    if approval["mode"] == "prose":
        if not readme_check.allowed(original, edited):
            raise w.Halt("Expected one README wording correction with markup preserved")
        return edited
    if approval["mode"] == "replace":
        if edited != approval["after"].encode():
            raise w.Halt("Expected only the approved replacement")
        return original.replace(snippet, edited, 1)
    if (not edited.startswith(original) or len(edited) > len(original) + 4096
            or not edited[len(original):].strip() or not edited.endswith(b"\n") or b"\0" in edited):
        raise w.Halt("Expected a bounded append-only change")
    edited.decode()
    return edited


def fingerprint(approval):
    return digest(json.dumps(approval, sort_keys=True).encode())
