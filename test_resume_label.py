import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import resume_label
import workflow as w


class ResumeLabel(unittest.TestCase):
    def setUp(self):
        self.a = dict(pdf="Example Resume.pdf", pdf_blob="a"*40, base="b"*40, repo="example/site")
        self.anchor = b'<a href="Example Resume.pdf"\n target="_new" title="Resume">\n  Resume\n</a>'
        self.page = b'<nav>' + self.anchor + b'</nav>' + b'<a href="/">Other</a>'*7
        self.snippet = resume_label.fragment(w, self.page, self.a)
        self.edit = self.snippet.replace(b'  Resume\n', b'  Resume (PDF)\n')

    def test_exact_label_only(self):
        self.assertEqual(self.snippet, self.anchor + b'\n')
        self.assertEqual(resume_label.assemble(w, self.page, self.a, self.snippet, self.edit),
                         self.page.replace(b'  Resume\n', b'  Resume (PDF)\n'))
        for bad in [self.snippet, self.edit.replace(b'_new', b'_blank'),
                    self.edit.replace(b'title="Resume"', b'title="Resume (PDF)"'),
                    self.edit.replace(b'.pdf', b'.html')]:
            with self.assertRaises(w.Halt):
                resume_label.assemble(w, self.page, self.a, self.snippet, bad)

    def test_reject_ambiguous_or_remote_destination(self):
        for page in [self.page*2, self.page.replace(b'Example', b'https://example'),
                     self.page.replace(b'Example', b'Other')]:
            with self.assertRaises(w.Halt):
                resume_label.fragment(w, page, self.a)

    def test_pdf_blob_must_match(self):
        with patch.object(w, 'require', return_value='a'*40) as api:
            resume_label.check_pdf(w, self.a)
            self.assertIn('repos/example/site/contents/Example%20Resume.pdf?ref=' + 'b'*40, api.call_args.args)
            api.return_value = 'c'*40
            with self.assertRaises(w.Halt):
                resume_label.check_pdf(w, self.a)

    def test_independent_check(self):
        candidate = self.page.replace(self.anchor, self.edit[:-1])
        with tempfile.TemporaryDirectory() as tmp:
            for page in [candidate, self.page, candidate.replace(b'Other', b'Changed'),
                         candidate.replace(b'nav', b'footer')]:
                Path(tmp, 'index.html').write_bytes(page)
                result = subprocess.run([sys.executable, '-c', resume_label.CHECK, self.a['pdf'],
                                         hashlib.sha256(self.page).hexdigest()], cwd=tmp, capture_output=True)
                self.assertEqual(result.returncode == 0, page == candidate)
