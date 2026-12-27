"""Standalone verifier for one README prose correction. No Markdown execution."""
import base64
import hashlib
from pathlib import Path
import re
import sys


def allowed(original, candidate):
    # Restrict changes to a single paragraph's initial plain-text sentence.
    # The optional emphasis marker and everything after the sentence stay exact.
    lines = original.decode().splitlines(keepends=True)
    edited = candidate.decode().splitlines(keepends=True)
    if len(lines) != len(edited):
        return False
    changed = [i for i, pair in enumerate(zip(lines, edited)) if pair[0] != pair[1]]
    if len(changed) != 1:
        return False
    i = changed[0]
    if i and lines[i-1].strip():
        return False
    # Be conservative around front matter, fenced code, HTML and multiline spans.
    if (lines and lines[0].strip() in ("---", "+++")) or any(
            re.search(r"^\s*(?:```|~~~)|<|>", line) for line in lines[:i+1]):
        return False
    if "".join(lines[:i]).count("`") % 2:
        return False
    sentence = re.compile(r"^(\*?)([A-Za-z][A-Za-z0-9 ,’'()&-]{1,510}[.!?])(?= |\*|\r?$)")
    before, after = (sentence.match(line) for line in (lines[i], edited[i]))
    if not before or not after or before[1] != after[1]:
        return False
    if re.search(r"(?i)\bwww\b|&[a-z0-9]+", after[2]):
        return False
    return lines[i][before.end():] == edited[i][after.end():]


if __name__ == "__main__":
    digest, size, encoded = sys.argv[1:]
    source = base64.b64decode(encoded, validate=True)
    result = Path("README.md").read_bytes()
    if (len(source) != int(size) or hashlib.sha256(source).hexdigest() != digest
            or not allowed(source, result)):
        sys.exit(1)
    print(hashlib.sha256(result).hexdigest())
