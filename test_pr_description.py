import json
import unittest

import pr_description as pr


class Description(unittest.TestCase):
    patch = b"diff --git a/README.md b/README.md\n"
    issue = {"title": "Correct the README description of JavaScript usage"}

    def test_review_summary_and_risk(self):
        details = dict(title="Clarify how the site uses JavaScript", summary="Distinguish navigation from analytics.",
                       before="The README said the site excluded JavaScript.",
                       after="The README identifies analytics as the only script.",
                       tests="No browser test was run.", review="Disable scripts and follow the navigation links.",
                       door="two-way", rollback="Revert the documentation change.",
                       radius="README readers. No runtime code changed.")
        info = pr.describe(json.dumps(details), self.issue, self.patch)
        data = dict(issue=7, pr_details=info)
        title, body = pr.render(data, "a"*40, "https://demo.vercel.app")
        self.assertEqual(title, details["title"])
        for key in pr.FIELDS[1:]:
            self.assertIn(details[key], body)
        for field in ("Refs #7", "README.md", "## Evidence", "git diff --check", "https://demo.vercel.app",
                      "**Door**", "**Blast radius**"):
            self.assertIn(field, body)
        self.assertTrue(body.endswith(details["radius"]))

    def test_malformed_or_unsafe_output_falls_back(self):
        for invalid in (b"bad", b"[]", b"\xff", b"x"*9000, json.dumps(dict(
                title="Closes #123", summary="Ping @someone", tests="password=example", before="x\ny",
                door="certain", radius="[go](https://example.org)"))):
            details = pr.describe(invalid, self.issue, self.patch)
            title, body = pr.render(dict(issue=7, pr_details=details), "head", "")
            self.assertEqual(title, self.issue["title"])
            self.assertIn("unknown", body)
            self.assertIn("No test results reported", body)
            for item in ("@someone", "password", "#123", "example.org"):
                self.assertNotIn(item, body)

    def test_bound_file_list(self):
        patch = b"".join(f"diff --git a/{i}.py b/{i}.py\n".encode() for i in range(10))
        info = pr.describe(b"{}", {}, patch)
        title, body = pr.render(dict(issue=1, pr_details=info), "head", "")
        self.assertEqual(title, "Update 10 files")
        self.assertIn("and 2 more", body)
