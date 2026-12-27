from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import assignment
import default_profile
import publish
import repository
import workflow as w


class Repository(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.enter = stack.enter_context
        self.root = Path(self.enter(tempfile.TemporaryDirectory()))
        self.enter(patch.object(w, "ROOT", self.root))
        self.enter(patch("builtins.print"))
        self.site = self.root / "site"
        self.site.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("remote", "add", "origin", "https://github.com/example/site.git")
        (self.site / "old").write_text("obsolete\n")
        (self.site / "example.py").write_text("a = 1\n")
        self.git("add", ".")
        self.git("commit", "-m", "init")
        (self.site / "private").write_text("local only")
        (self.site / "example.py").write_text("uncommitted")
        self.receipt = dict(repo_id="repo1", repo="example/site", branch="main", visibility="PUBLIC",
                            base=self.git("rev-parse", "HEAD"))
        self.worker = "codex-ash-001"
        home = self.root / self.worker
        home.mkdir()
        w.save(home / "state.json", dict(stage="passed", scoped_key=True))
        self.enter(patch.object(w, "check_repository", return_value=self.receipt))
        with patch("builtins.input", return_value="y") as ask:
            default_profile.trust(w, self.receipt)
            ask.assert_called_once()
        self.enter(patch("builtins.input", side_effect=AssertionError))
        self.issue = dict(title="Change site", body="Add assets and update logic.")
        import task_spec
        self.receipt.update(time=w.now(), issue=3, content_sha256=task_spec.digest(json.dumps(list(self.issue.values())).encode()))

        def check(repo, number, *, public_text=None):
            if public_text is not None:
                public_text.update(self.issue)
            return self.receipt.copy()

        self.enter(patch.object(w, "check_assignment", side_effect=check))
        for name in ("check_scope", "openai_entry", "preflight", "create", "reuse_worker", "retire_verifier"):
            self.enter(patch.object(w, name))
        self.enter(patch.object(w, "sbx", return_value="[]"))
        self.enter(patch.object(w, "inventory", return_value={self.worker: {"status": "stopped"}}))
        self.enter(patch.object(repository, "source", return_value=self.site))
        self.enter(patch.object(repository, "execute", side_effect=self.execute))
        self.dest = self.root / ("assignment-" + self.receipt["content_sha256"])

    def git(self, *args):
        return w.require("git", "-C", str(self.site), *args)

    def execute(self, host, worker, script, folder, tree, payload, timeout=120):
        # Run real snapshot and verification commands in temporary repositories.
        # Substitute only the model, using a deterministic multi-file edit.
        if script == repository.EDIT:
            self.assertEqual(worker, self.worker)
            self.assertIn(self.issue["body"].encode(), payload)
            script = script.replace(repository.CODEX, """
printf '%s' '{"title":"Update example logic and rename the asset","summary":"Move the legacy asset and update the example.","door":"two-way","radius":"Example users","rollback":"Revert the commit."}' > "$1.message"
test ! -e private
test "$(cat example.py)" = "a = 1"
printf 'a = 2\\n' > example.py
mv old renamed
mkdir assets
printf '\\000\\001' > 'assets/new file'
""")
        if script == repository.CHECK:
            self.assertNotEqual(worker, self.worker)
        # macOS base64 uses -D for the sandbox's Linux -d option.
        if os.uname().sysname == "Darwin":
            script = script.replace("base64 -d", "base64 -D")
        run = subprocess.run(["sh", "-ec", script, "test", str(self.root / (worker + "-scratch")), tree],
                             input=payload, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_trust_supersedes_old_profile_and_publishes_verified_tree(self):
        default_profile.save_profile(w, default_profile.readme_profile(self.receipt, self.worker))
        self.assertEqual(w.assign("example/site", 3, True), 0)
        self.assertFalse(self.dest.exists())
        repository.execute.assert_not_called()
        self.assertEqual(w.assign("example/site", 3, False, local_only=True), 0)
        path = self.dest / "result.json"
        data = json.loads(path.read_text())
        content = publish.evidence(w, path, data)
        with self.assertRaisesRegex(w.Halt, "description"):
            publish.evidence(w, path, dict(data, pr_details=dict(data["pr_details"], title="Changed")))
        self.assertIn(b"assets/new file", content)
        self.assertNotIn(b"uncommitted", content)
        from types import SimpleNamespace
        args = SimpleNamespace(checkout=self.dest / "site", branch="agent/3-issue", dry_run=False)
        self.git("worktree", "add", "-b", args.branch, str(args.checkout), data["base"])
        require = w.require
        def host(*cmd):
            if cmd[-1] == "user.email":
                return "test@users.noreply.github.com"
            if cmd[-1] == "user.name":
                return "Test"
            return require(*cmd)
        with patch.object(w, "require", side_effect=host):
            head = publish.prepare(w, args, data, content)
        git = lambda *cmd: require("git", "-C", str(args.checkout), *cmd)
        self.assertEqual(publish.check_checkout(w, git, data, args.branch, head, content),
                         "https://github.com/example/site.git")
        self.assertEqual((args.checkout / "assets/new file").read_bytes(), b"\0\1")
        self.assertFalse((args.checkout / "old").exists())
        self.assertTrue((args.checkout / "renamed").is_file())
        self.assertEqual((self.site / "example.py").read_text(), "uncommitted")
        with self.assertRaises(w.Halt):
            publish.check_checkout(w, git, dict(data, tree="a"*40), args.branch, head, content)
        (self.dest / "candidate.patch").write_bytes(b"tampered")
        with self.assertRaises(w.Halt):
            publish.evidence(w, path, data)

    def test_no_changes_never_publish(self):
        with patch.object(repository, "execute", return_value=b""), patch.object(publish, "automatic") as auto:
            with self.assertRaisesRegex(w.Halt, "no Git patch"):
                w.assign("example/site", 3, False)
            auto.assert_not_called()

    def test_replaced_repository_blocked_before_generation(self):
        self.receipt["repo_id"] = "different"
        with self.assertRaises(w.Halt):
            w.assign("example/site", 3, False)
        repository.execute.assert_not_called()

    def test_plain_assign_to_local_remote_and_mock_draft(self):
        remote = str(self.root / "test.git")
        self.git("init", "--bare", remote)
        require = w.require
        pushes = []
        def host(*cmd):
            self.assertEqual(cmd[0], "git")
            if cmd[-1] == "user.email":
                return "test@users.noreply.github.com"
            if cmd[-1] == "user.name":
                return "Test"
            if cmd[3] in ("ls-remote", "push"):
                if cmd[3] == "push":
                    pushes.append(cmd[-1])
                self.assertEqual(cmd[-2], "https://github.com/example/site.git")
                cmd = (*cmd[:-2], remote, cmd[-1])
            return require(*cmd)
        with patch.object(w, "require", side_effect=host), patch.object(
                publish, "__file__", str(self.site / "publish.py")), patch.object(
                publish, "preview", return_value=dict(state="success", url="https://demo.vercel.app")), patch.object(
                publish, "find_draft", return_value=None), patch.object(
                publish, "ensure_draft", return_value=dict(number=1, url="draft")) as create:
            self.assertEqual(w.assign("example/site", 3, False), 0)
            create.assert_called_once()
            data = create.call_args.args[1]
            self.assertEqual(data["tree"], require("git", "-C", remote, "rev-parse", "agent/3-issue^{tree}"))
            self.assertEqual(len(pushes), 1)
            title, body = publish.draft_text(data, "head", "url")
            self.assertEqual(title, "Update example logic and rename the asset")
            self.assertEqual(require("git", "-C", remote, "log", "-1", "--format=%s", "agent/3-issue"), title)
            self.assertIn("Git tree", body)
            self.assertIn("assets/new file", body)
            self.assertIn("## Merge Danger", body)
            default_profile.trust_path(w, "example/site").rename(self.root / "revoked.json")
            with self.assertRaisesRegex(w.Halt, "trust changed"):
                w.assign("example/site", 3, False, resume=True)
            self.assertEqual(len(pushes), 1)

    def test_remove_and_readd_without_deleting_work(self):
        import sys
        import feedback
        self.assertEqual(w.assign("example/site", 3, False, local_only=True), 0)
        record = self.dest / "result.json"
        before = record.read_bytes()
        with patch.object(w, "require", side_effect=AssertionError), patch.object(
                sys, "argv", ["agent", "remove", "Example/Site"]):
            self.assertEqual(w.main(), 0)
            self.assertEqual(w.main(), 0)
        self.assertIsNone(default_profile.trusted_worker(w, self.receipt))
        for options in ({}, {"resume": True}, {"retry": True}):
            with self.assertRaisesRegex(w.Halt, "trust removed"):
                w.assign("example/site", 3, False, **options)
        with self.assertRaisesRegex(w.Halt, "trust removed"):
            feedback.handle(w, record, self.receipt, {}, None, "anchor")
        self.assertEqual(record.read_bytes(), before)
        self.assertTrue((self.root / self.worker / "state.json").exists())
        self.assertTrue((self.site / "private").exists())
        with patch("builtins.input", return_value="y"):
            default_profile.trust(w, self.receipt)
        self.assertEqual(default_profile.repository_worker(w, self.receipt), self.worker)

    def test_remove_shorthand_only_resolves_owner(self):
        import sys
        with patch.object(w, "require", return_value="example") as gh, patch.object(
                sys, "argv", ["agent", "remove", "site"]):
            self.assertEqual(w.main(), 0)
            gh.assert_called_once()
            self.assertIn("user", gh.call_args.args)
        self.assertIsNone(default_profile.repository_worker(w, self.receipt))

    def test_remove_refuses_invalid_paths_and_symlinks(self):
        with self.assertRaises(RuntimeError):
            default_profile.remove(w, "../example/site")
        path = default_profile.trust_path(w, "example/site")
        saved = path.rename(self.root / "original.json")
        path.symlink_to(saved)
        with self.assertRaises(w.Halt):
            default_profile.remove(w, "example/site")
        self.assertTrue(path.is_symlink())
