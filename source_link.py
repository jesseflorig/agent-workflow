"""Narrow HTML assignment for one quoted Source destination."""
import re


def fragment(w, original, approval):
    old = approval["old_url"]
    new = "https://github.com/" + approval["repo"]
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", old) or old == new:
        raise w.Halt("Invalid previous Source URL")
    text = original.decode()
    matches = list(re.finditer(r'<a\s+href="' + re.escape(old) + r'"[^>]*>\s*Source\s*</a>', text))
    if len(matches) != 1 or text.count(old) != 1 or new in text:
        raise w.Halt("Expected a unique Source anchor")
    anchor = matches[0].group()
    if not re.fullmatch(r'<a\s+href="[^"]+"(?:\s+(?:title|target)="[\w -]+")*\s*>\s*Source\s*</a>', anchor):
        raise w.Halt("Unexpected Source anchor attributes")
    return anchor.encode() + b"\n"


def assemble(w, original, approval, snippet, edited):
    old = approval["old_url"].encode()
    new = ("https://github.com/" + approval["repo"]).encode()
    if edited != snippet.replace(old, new):
        raise w.Halt("Expected only the approved Source href change")
    return original.replace(snippet[:-1], edited[:-1], 1)


# Independent parser and reverse-diff check run in a credential-free verifier.
CHECK = r"""
import hashlib, sys
from html.parser import HTMLParser

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.footer = False
        self.links = []
        self.source = []
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag == 'footer':
            self.footer = True
        if tag == 'a':
            self.anchor = dict(attrs).get('href')
            self.links.append(self.anchor)
            self.label = ''

    def handle_data(self, data):
        if self.anchor:
            self.label += data

    def handle_endtag(self, tag):
        if tag == 'a' and self.anchor:
            if self.footer and self.label.strip() == 'Source':
                self.source.append(self.anchor)
            self.anchor = None
        if tag == 'footer':
            self.footer = False

old, new, digest = sys.argv[1:]
data = open('index.html', 'rb').read()
links = Links()
links.feed(data.decode())
links.close()
if len(links.links) != 8 or not all(links.links) or links.source != [new] or data.count(new.encode()) != 1:
    sys.exit(1)
if hashlib.sha256(data.replace(new.encode(), old.encode())).hexdigest() != digest:
    sys.exit(2)
print(hashlib.sha256(data).hexdigest())
"""
