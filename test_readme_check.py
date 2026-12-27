import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import readme_check
import task_spec


class Prose(unittest.TestCase):
    original = b"# Heading\n\n*Old wording. See [example](docs.md) and `code`.*\n"
    updated = original.replace(b"Old wording.", b"New, accurate wording.")

    def test_restrict_sentence(self):
        self.assertTrue(readme_check.allowed(self.original, self.updated))
        for candidate in (self.original, self.updated.rstrip(), self.updated.replace(b"docs.md", b"evil"),
                          self.updated.replace(b"code", b"command"), self.updated.replace(b"Heading", b"New"),
                          self.updated.replace(b"See", b"Visit"), self.updated.replace(b"New", b"<img>"),
                          self.updated.replace(b"New", b"[New](evil)"), self.updated + b"more\n"):
            with self.subTest(candidate=candidate):
                self.assertFalse(readme_check.allowed(self.original, candidate))
        for prefix in (b"```\n\n", b"~~~\n\n", b"<pre>\n\n", b"    ", b"# ", b"---\n\n"):
            self.assertFalse(readme_check.allowed(prefix+b"Old.\n", prefix+b"New.\n"))

    def test_standalone_pinned_check(self):
        args = [sys.executable, "-I", "-c", task_spec.readme_verifier().decode(),
                task_spec.digest(self.original), str(len(self.original)), base64.b64encode(self.original).decode()]
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "README.md"
            target.write_bytes(self.updated)
            self.assertEqual(subprocess.check_output(args, cwd=root).strip().decode(), task_spec.digest(self.updated))
            target.write_bytes(self.updated.replace(b"docs.md", b"evil"))
            self.assertNotEqual(subprocess.run(args, cwd=root).returncode, 0)
