"""Restrict a résumé assignment to the visible label of one local PDF link."""
import re


def fragment(w, original, approval):
    matches = list(re.finditer(
        rb'<a\s+href="([A-Za-z0-9][A-Za-z0-9 _.-]*\.pdf)"\s+target="[_a-zA-Z0-9]+"'
        rb'\s+title="Resume"\s*>\s*Resume\s*</a>', original))
    if len(matches) != 1 or b"Resume (PDF)" in original:
        raise w.Halt("Expected one unchanged local Resume anchor")
    match = matches[0]
    if match[1].decode() != approval["pdf"]:
        raise w.Halt("Unexpected PDF destination")
    return match[0] + b"\n"


def check_pdf(w, approval):
    from urllib.parse import quote
    endpoint = "repos/{repo}/contents/".format(**approval) + quote(approval["pdf"])
    oid = w.require("gh", "api", "--hostname", "github.com", endpoint + "?ref=" + approval["base"],
                    "--jq", 'select(.type == "file" and .size > 0) | .sha')
    if not re.fullmatch("[0-9a-f]{40}", oid) or oid != approval["pdf_blob"]:
        raise w.Halt("Expected the approved PDF at the pinned commit")


def assemble(w, original, approval, snippet, edited):
    expected = re.sub(rb'(?<=>)(\s*)Resume(?=\s*</a>)', rb'\1Resume (PDF)', snippet)
    if edited != expected or expected == snippet:
        raise w.Halt("Only the visible Resume label may change")
    return original.replace(snippet[:-1], edited[:-1], 1)


CHECK = r"""
from html.parser import HTMLParser
import hashlib, sys

pdf, digest = sys.argv[1:]
class Navigation(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_nav = False
        self.labels = []
        self.count = 0
        self.active = False

    def handle_starttag(self, tag, attrs):
        if tag == "nav":
            self.in_nav = True
        if tag == "a":
            self.count += 1
            self.active = self.in_nav and dict(attrs).get("href") == pdf
            self.text = ""

    def handle_data(self, data):
        if self.active:
            self.text += data

    def handle_endtag(self, tag):
        if tag == "a" and self.active:
            self.labels.append(self.text.strip())
            self.active = False
        if tag == "nav":
            self.in_nav = False

data = open("index.html", "rb").read()
page = Navigation()
page.feed(data.decode())
page.close()
if page.count != 8 or page.labels != ["Resume (PDF)"] or data.count(b"Resume (PDF)") != 1:
    sys.exit(1)
if hashlib.sha256(data.replace(b"Resume (PDF)", b"Resume")).hexdigest() != digest:
    sys.exit(2)
print(hashlib.sha256(data).hexdigest())
"""
