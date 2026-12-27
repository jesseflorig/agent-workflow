from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import assignment
import default_profile
import reply_model
import task_spec
import workflow as w


class DefaultProfile(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory()))
        enter(patch.object(w, "ROOT", self.root))
        enter(patch("builtins.print"))
        self.worker = "trial-" + "c"*12
        home = self.root / self.worker
        home.mkdir()
        w.save(home / "state.json", dict(stage="passed", scoped_key=True))
        self.files = {"sample.ini": b"old\n", "checks/test.py": b"verify"}
        enter(patch.object(assignment, "read_file", side_effect=lambda *a: self.files[a[-1]]))
        self.sbx = enter(patch.object(w, "sbx", return_value="[]"))
        enter(patch.object(w, "inventory", return_value={self.worker: {"status": "stopped"}}))
        for key in ("active", "preflight", "reuse_worker", "check_scope", "openai_entry"):
            enter(patch.object(w, key))
        self.model = enter(patch.object(reply_model, "request", return_value=json.dumps({"edit": "new\n"})))
        self.verify = enter(patch.object(assignment, "verify", return_value="peer"))
        self.publish = enter(patch("publish.automatic", return_value=0))
        self.issue = {"title": "New setting", "body": "Add the new setting."}
        self.digest = task_spec.digest(json.dumps(list(self.issue.values())).encode())
        self.receipt = dict(repo_id="repo1", repo="example/site", branch="main", base="a"*40,
                            content_sha256=self.digest, visibility="PUBLIC")

        def check(repo, number, *, public_text=None):
            if public_text is not None:
                public_text.update(self.issue)
            return dict(self.receipt, issue=number)

        enter(patch.object(w, "check_assignment", side_effect=check))
        self.argv = ["agent", "configure", "example/site"]
        repo = dict(id="repo1", nameWithOwner="example/site", visibility="PUBLIC", isArchived=False,
                    defaultBranchRef=dict(name="main", target=dict(oid="a"*40)))
        api = enter(patch.object(w, "require", return_value=json.dumps(dict(data=dict(repository=repo)))))
        enter(patch.object(sys, "argv", self.argv))
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="y") as ask:
            w.main()
            ask.assert_called_once()
            self.assertIn("trust only", ask.call_args.args[0])
        self.assertFalse(default_profile.location(w, "example/site").exists())
        assignment.read_file.assert_not_called()
        self.argv.append("--policy")
        answers = [*self.files, "", "append", "settings", "Only settings", "Config", "approve"]
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=answers):
            w.main()
        self.model.assert_not_called()
        self.sbx.assert_not_called()
        self.profile = default_profile.location(w, "example/site")
        self.approval = self.root / "approvals" / (self.digest + ".json")
        self.assertFalse(self.approval.exists())
        self.assertEqual(api.call_count, 4)
        self.assertNotIn("issue", str(api.call_args_list))
        w.check_assignment.assert_not_called()
        self.argv[1:] = ["assign", "example/site", "2"]
        self.receipt["base"] = "b"*40
        enter(patch("builtins.input", side_effect=AssertionError))
        enter(patch("sys.stdin.isatty", return_value=False))

    def test_plain_assign_reviews_no_prompts_and_publishes(self):
        self.assertEqual(w.main(), 0)
        data = json.loads(self.approval.read_text())
        self.assertEqual(data["issue"], 2)
        self.assertEqual(data["base"], "b"*40)
        self.assertNotIn(self.issue["body"], self.approval.read_text())
        payload = self.model.call_args.args[-1]
        self.assertEqual(payload["tools"], [])
        self.assertFalse(payload["store"])
        self.assertEqual(json.loads(payload["input"])["issue"], self.issue)
        self.assertEqual(self.verify.call_args.args[2], b"old\nnew\n")
        self.publish.assert_called_once()

    def test_dry_run_and_local_only(self):
        self.argv.append("--dry-run")
        self.assertEqual(w.main(), 0)
        self.model.assert_not_called()
        self.assertFalse(self.approval.exists())
        self.argv[-1] = "--local-only"
        self.assertEqual(w.main(), 0)
        self.verify.assert_called_once()
        self.publish.assert_not_called()

    def test_invalid_profile_or_verifier_stops_before_model(self):
        original = json.loads(self.profile.read_text())
        for changes in (dict(repo="example/other"), dict(branch="other"), dict(issue=2),
                        dict(check_sha256="0"*64), dict(mode="overwrite")):
            w.save(self.profile, dict(original, **changes))
            with self.assertRaises(w.Halt):
                w.main()
        w.save(self.profile, original)
        self.files["checks/test.py"] = b"changed"
        with self.assertRaisesRegex(w.Halt, "verifier changed"):
            w.main()
        self.model.assert_not_called()
        self.assertFalse(self.approval.exists())

    def test_changed_issue(self):
        self.issue["body"] = "Different requirements"
        with self.assertRaisesRegex(w.Halt, "Issue changed"):
            w.main()
        self.model.assert_not_called()
        self.assertFalse(self.approval.exists())

    def test_failed_verifier_stops_publication(self):
        self.verify.side_effect = w.Halt("failed")
        with self.assertRaisesRegex(w.Halt, "failed"):
            w.main()
        self.publish.assert_not_called()

    def test_out_of_scope_edit(self):
        self.model.return_value = json.dumps({"edit": "x"*4097 + "\n"})
        with self.assertRaises(w.Halt):
            w.main()
        self.verify.assert_not_called()
        self.publish.assert_not_called()

    def test_repo_default_cannot_change_exact_replacement(self):
        profile = json.loads(self.profile.read_text())
        w.save(self.profile, dict(profile, mode="replace", before="old", after="expected"))
        with self.assertRaisesRegex(w.Halt, "approved replacement"):
            w.main()
        self.verify.assert_not_called()
        self.publish.assert_not_called()

    def test_sensitive_public_issue(self):
        self.issue["body"] = "password=example"
        self.receipt["content_sha256"] = task_spec.digest(json.dumps(list(self.issue.values())).encode())
        with self.assertRaisesRegex(w.Halt, "sensitive"):
            w.main()
        self.model.assert_not_called()

    def test_removed_profile_blocks_reuse(self):
        self.argv.append("--local-only")
        w.main()
        self.profile.rename(self.root / "disabled.json")
        with self.assertRaisesRegex(w.Halt, "removed"):
            w.main()
        self.model.assert_called_once()

    def test_alias_without_number(self):
        self.argv[3:] = ["--configure-default"]
        with patch("sys.stdin.isatty", return_value=True), patch.object(default_profile, "trust") as guided:
            w.main()
        guided.assert_called_once()
        self.assertNotIn("issue", guided.call_args.args[1])
        w.check_assignment.assert_not_called()

    def test_assign_still_requires_number(self):
        self.argv.pop()
        with patch("sys.stderr"), self.assertRaises(SystemExit) as error:
            w.main()
        self.assertEqual(error.exception.code, 2)
        w.check_assignment.assert_not_called()

    def test_first_assignment_saves_policy_and_continues(self):
        self.profile.rename(self.root / "old.json")
        answers = [*self.files, "", "append", "settings", "Only settings", "Config", "approve"]
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=answers):
            self.assertEqual(w.main(), 0)
        self.assertTrue(self.profile.is_file())
        self.publish.assert_called_once()

    def test_trust_alone_does_not_authorize_a_run(self):
        self.profile.rename(self.root / "old.json")
        with self.assertRaises(w.Halt):
            w.main()
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="~/profile.json") as ask:
            with self.assertRaisesRegex(w.Halt, "top-level repository file"):
                w.main()
            ask.assert_called_once()
        self.model.assert_not_called()
        self.assertFalse(self.approval.exists())

    def test_same_name_different_repository_is_not_trusted(self):
        self.receipt["repo_id"] = "other"
        with self.assertRaisesRegex(w.Halt, "identity"):
            w.main()
        self.model.assert_not_called()

    def test_trust_defaults_to_no(self):
        path = default_profile.trust_path(w, "example/site")
        path.rename(self.root / "previous.json")
        self.argv[1:] = ["configure", "example/site"]
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value=""):
            w.main()
        self.assertFalse(path.exists())
        self.model.assert_not_called()

    def test_readme_onboarding_new_and_existing_trust(self):
        self.profile.rename(self.root / "previous.json")
        self.files["README.md"] = b"*This page has no scripts. See [docs](docs.md)*\n"
        self.argv[1:] = ["configure", "example/site"]
        for existing in (True, False):
            if not existing:
                self.profile.rename(self.root / "first.json")
                default_profile.trust_path(w, "example/site").rename(self.root / "old-trust.json")
            with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="readme") as ask:
                w.main()
                ask.assert_called_once()
            self.assertEqual(json.loads(self.profile.read_text())["mode"], "prose")
        self.argv[1:] = ["assign", "example/site", "2"]
        with self.assertRaisesRegex(w.Halt, "mentioning README"):
            w.main()
        self.model.assert_not_called()
        self.issue["title"] = "Correct README wording"
        self.receipt["content_sha256"] = task_spec.digest(json.dumps(list(self.issue.values())).encode())
        with patch.object(task_spec, "readme_verifier", return_value=b"changed"), self.assertRaisesRegex(
                w.Halt, "verifier changed"):
            w.main()
        self.model.assert_not_called()
        self.model.return_value = json.dumps({"edit": "*This page uses analytics. See [docs](docs.md)*\n"})
        self.assertEqual(w.main(), 0)
        self.verify.assert_called_once()
        self.publish.assert_called_once()
