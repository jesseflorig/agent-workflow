import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import source_link
import workflow as w


class SourceLink(unittest.TestCase):
    def setUp(self):
        self.old = 'https://github.com/example/old'
        self.new = 'https://github.com/example/site'
        self.approval = dict(repo='example/site', old_url=self.old)
        self.anchor = f'<a href="{self.old}" target="_new" title="Source">Source</a>'
        self.page = ('<a href="/other">Other</a>'*7 + '<footer>' + self.anchor + '</footer>\n').encode()
        self.snippet = source_link.fragment(w, self.page, self.approval)
        self.edit = self.snippet.replace(self.old.encode(), self.new.encode())

    def test_only_anchor_sent_and_only_url_changed(self):
        self.assertEqual(self.snippet, self.anchor.encode() + b'\n')
        result = source_link.assemble(w, self.page, self.approval, self.snippet, self.edit)
        self.assertEqual(result, self.page.replace(self.old.encode(), self.new.encode()))

    def test_refuse_unexpected_source(self):
        for page in (self.page*2, self.page.replace(b'Source', b'Profile'),
                     self.page.replace(b'title=', b'onclick=')):
            with self.assertRaises(w.Halt):
                source_link.fragment(w, page, self.approval)

    def test_refuse_extra_changes(self):
        for edit in (self.snippet, self.edit + b' ', self.edit.replace(b'_new', b'_blank')):
            with self.assertRaises(w.Halt):
                source_link.assemble(w, self.page, self.approval, self.snippet, edit)

    def test_verifier_rejects_wrong_location_count_or_unrelated_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            for page, valid in [(self.page, True), (self.page.replace(b'footer', b'nav'), False),
                                (self.page.replace(b'<a href="/other">Other</a>', b'', 1), False),
                                (self.page, False)]:
                candidate = page.replace(self.old.encode(), self.new.encode())
                if not valid and page == self.page:
                    candidate = candidate.replace(b'/other', b'/new', 1)
                Path(tmp, 'index.html').write_bytes(candidate)
                result = subprocess.run([sys.executable, '-c', source_link.CHECK, self.old, self.new,
                                         hashlib.sha256(page).hexdigest()], cwd=tmp, capture_output=True)
                self.assertEqual(result.returncode == 0, valid)
                if valid:
                    self.assertEqual(result.stdout.decode().strip(), hashlib.sha256(candidate).hexdigest())
