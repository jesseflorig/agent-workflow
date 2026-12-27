import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import publish
import workflow as w


class Publication(unittest.TestCase):
    def test_report_results_bound_to_base_and_candidate(self):
        data = dict(file="example.txt", issue=5, base="base", candidate="digest",
                    report=dict(expected=dict(widths=[320, 607, 608, 1024], name="Example", overflow=0),
                                summary="zero horizontal overflow"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "result.json"
            self.assertFalse(publish.report_passed(path, data))
            receipt = dict(base="base", candidate="digest")
            for change in ({}, {"base": "old"}, {"candidate": "other"}, {"overflow": 1},
                           {"widths": [320]}, {"name": "Resume"}):
                results = dict(data["report"]["expected"])
                results.update({k: v for k, v in change.items() if k in results})
                row = dict(receipt, results=results)
                row.update({k: v for k, v in change.items() if k in receipt})
                path.with_name("report.json").write_text(json.dumps(row))
                passed = publish.report_passed(path, data)
                self.assertEqual(passed, not change)
                _, body = publish.draft_text(dict(data, report_passed=passed), "head", "url")
                self.assertEqual("zero horizontal overflow" in body, passed)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.site), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, css):
        (self.site/"style.css").write_bytes(css)
        self.git("add", "style.css")
        self.git("commit", "-m", "Update stylesheet")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.site = self.root/"site"
        self.site.mkdir()
        self.git("init", "-b", "agent/8-change")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.remote = str(self.root/"remote.git")
        self.git("init", "--bare", self.remote)
        self.git("remote", "add", "origin", self.remote)
        base = self.commit(b"body {}\n")
        self.css = b"body {color: black}\n"
        self.head = self.commit(self.css)
        self.dest = self.root/"assignment-test"
        self.dest.mkdir()
        (self.dest/"style.css").write_bytes(self.css)
        worker, peer = "trial-" + "a"*12, "peer-" + "b"*12
        digest = hashlib.sha256(self.css).hexdigest()
        self.data = dict(repo="example/site", issue=8, file="style.css", profile="change", branch="main", base=base,
                         content_sha256="f"*64, visibility="PUBLIC", worker=worker,
                         verifier=peer, candidate=digest, time="1", stage="review")
        self.proof = self.root/worker/peer/"result.json"
        self.proof.parent.mkdir(parents=True)
        w.save(self.proof, dict(worker=worker, peer=peer, candidate=digest, profile="change", stage="passed"))
        self.stack.enter_context(patch.object(w, "ROOT", self.root))
        self.stack.enter_context(patch.object(w, "check_assignment", return_value=self.data.copy()))
        self.stack.enter_context(patch.object(w, "require", side_effect=self.dispatch))
        self.pulls = []
        self.posts = []
        self.pushes = 0
        self.deployments = []
        self.statuses = []
        self.url = "git@github.com:example/site.git"

    def draft(self):
        repo = dict(full_name=self.data["repo"])
        return dict(state="open", number=42, draft=True,
                    head=dict(ref="agent/8-change", sha=self.head, repo=repo),
                    base=dict(ref="main", sha=self.data["base"], repo=repo))

    def successful_preview(self):
        bot = dict(login="vercel[bot]")
        self.deployments = [dict(id=1, sha=self.head, environment="Preview", creator=bot)]
        self.statuses = [dict(state="success", creator=bot, environment_url="https://demo.vercel.app")]

    def dispatch(self, *args):
        if args[0] == "gh":
            if "POST" in args:
                self.assertIn("repos/example/site/pulls", args)
                self.assertIn("draft=true", args)
                self.assertIn("head=agent/8-change", args)
                self.assertIn("base=main", args)
                self.assertFalse(self.pulls)
                self.posts.append(args)
                self.pulls.append(self.draft())
                return json.dumps(self.pulls[0])
            if "/pulls?" in args[-1]:
                self.assertIn("head=example%3Aagent%2F8-change", args[-1])
                return json.dumps(self.pulls)
            return json.dumps(self.statuses if "/statuses?" in args[-1] else self.deployments)
        self.assertEqual(args[:2], ("git", "-C"))
        cmd = args[3:]
        if cmd[0] == "remote":
            return self.url
        if cmd[0] == "ls-remote":
            return self.git("ls-remote", self.remote, cmd[-1])
        if cmd[0] == "push":
            self.assertEqual(cmd[-2], self.url)
            cmd = (*cmd[:-2], self.remote, cmd[-1])
            self.pushes += 1
        return self.git(*cmd)

    def cli(self, *options):
        w.save(self.dest/"result.json", self.data)
        with patch("sys.argv", ["agent", "publish", "example/site", "8", "--checkout", str(self.site),
                               "--branch", "agent/8-change", "--head", self.head, *options]):
            return w.main()

    def test_dry_run_push_and_retry_with_delayed_preview(self):
        receipt = self.dest/"publication.json"
        self.assertEqual(self.cli("--dry-run"), 0)
        self.assertEqual(self.pushes, 0)
        self.assertFalse(receipt.exists())
        self.assertFalse(self.posts)
        self.assertEqual(self.cli(), 1)
        self.assertFalse(self.posts)
        self.assertEqual(json.loads(receipt.read_text())["preview"]["state"], "unverified")
        self.assertEqual(self.git("ls-remote", self.remote).split()[0], self.head)
        bot = dict(login="vercel[bot]")
        self.deployments = [dict(id=1, sha=self.head, environment="Preview", creator=bot)]
        self.statuses = [dict(state="success", creator=bot, environment_url="https://demo.vercel.app")]
        self.assertEqual(self.cli(), 0)
        self.assertEqual(self.pushes, 1)
        self.assertEqual(json.loads(receipt.read_text())["preview"]["url"], "https://demo.vercel.app")

    def test_resume_waits_for_preview_and_reuses_publication(self):
        dest = self.root / ("assignment-" + self.data["content_sha256"])
        self.dest.rename(dest)
        w.save(dest / "result.json", self.data)
        self.site.rename(dest / "site")
        self.site = dest / "site"
        with patch("assignment.run") as generate, patch("publish.time.sleep",
                                                         side_effect=lambda _: self.successful_preview()) as wait:
            self.assertEqual(w.assign("example/site", 8, True, resume=True), 0)
            self.assertEqual(self.pushes, 0)
            self.assertEqual(w.assign("example/site", 8, False, resume=True), 0)
            self.assertEqual(w.assign("example/site", 8, False, resume=True), 0)
            wait.assert_called_once_with(5)
            generate.assert_not_called()
        self.assertEqual(self.pushes, 1)
        self.assertEqual(len(self.posts), 1)

    def test_prepare_isolated_commit(self):
        self.git("branch", "-m", "unrelated")
        self.git("remote", "set-url", "origin", self.url)
        self.git("config", "user.email", "test@users.noreply.github.com")
        args = publish.SimpleNamespace(checkout=self.dest / "site", branch="agent/8-change",
                                       dry_run=False)
        def local(*args):
            return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()
        with patch.object(publish, "__file__", str(self.site / "publish.py")), patch.object(
                w, "require", side_effect=local):
            head = publish.prepare(w, args, self.data, self.css)
            self.assertEqual(publish.prepare(w, args, self.data, self.css), head)
            self.assertEqual(publish.check_checkout(w, lambda *cmd: local(
                "git", "-C", str(args.checkout), *cmd), self.data, args.branch, head, self.css), self.url)
        self.assertEqual(self.git("branch", "--show-current"), "unrelated")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_local_only_stops_at_review(self):
        with patch("assignment.run", return_value=True), patch("publish.automatic") as auto:
            self.assertEqual(w.assign("example/site", 8, False, local_only=True), 0)
            auto.assert_not_called()

    def test_publication_requires_same_approved_contract(self):
        import task_spec
        approval = dict(self.data, title="Update", summary="Verified change")
        self.data.update(title="Update", summary="Verified change", contract=task_spec.fingerprint(approval))
        folder = self.root / "approvals"
        folder.mkdir()
        path = folder / (self.data["content_sha256"] + ".json")
        w.save(path, approval)
        proof = json.loads(self.proof.read_text())
        w.save(self.proof, dict(proof, contract=self.data["contract"], file=self.data["file"]))
        self.assertEqual(self.cli("--dry-run"), 0)
        w.save(path, dict(approval, title="New title"))
        with self.assertRaisesRegex(w.Halt, "approval changed"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_existing_branch_blocks_first_push(self):
        self.git("push", "origin", self.data["base"] + ":refs/heads/agent/8-change")
        with self.assertRaisesRegex(w.Halt, "remote branch"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_deferred_and_failed_evidence_block_publication(self):
        self.data["stage"] = "deferred"
        with self.assertRaisesRegex(w.Halt, "Deferred"):
            self.cli()
        self.data["stage"] = "review"
        w.save(self.proof, dict(stage="failed"))
        with self.assertRaisesRegex(w.Halt, "evidence"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_wrong_remote_and_dirty_tree(self):
        url = self.url
        self.url = "git@github.com:other/site.git"
        with self.assertRaisesRegex(w.Halt, "destination"):
            self.cli()
        self.url = url
        (self.site/"extra").write_text("unexpected")
        with self.assertRaisesRegex(w.Halt, "clean checkout"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_earlier_unrelated_change_blocks_revision(self):
        (self.site/"other").write_text("unexpected")
        self.git("add", "other")
        self.data["reviewed_head"] = self.commit(b"body {color: gray}\n")
        self.head = self.commit(self.css)
        with self.assertRaisesRegex(w.Halt, "regular style"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_commit_must_match_verified_bytes(self):
        self.data["reviewed_head"] = self.head
        self.head = self.commit(b"body {color: green}\n")
        with self.assertRaisesRegex(w.Halt, "verified file"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_preview_ignores_wrong_sha_and_untrusted_urls(self):
        bot = dict(login="vercel[bot]")
        self.deployments = [dict(id=1, sha=self.head, environment="Preview", creator=bot)]
        self.statuses = [dict(state="success", creator=bot, environment_url="https://bad.vercel.app.invalid")]
        self.assertEqual(publish.preview(w, "example/site", self.head), {"state": "unverified"})
        self.statuses[0]["state"] = "failure"
        self.assertEqual(publish.preview(w, "example/site", self.head)["state"], "failed")
        self.assertEqual(publish.preview(w, "example/site", "0"*40)["state"], "unverified")

    def test_revision_rejects_extra_commits(self):
        self.git("push", "origin", "HEAD:refs/heads/agent/8-change")
        parent = self.head
        self.data.update(review_branch="agent/8-change", reviewed_head=parent)
        self.head = self.commit(b"body {color: navy}\n")
        self.head = self.commit(self.css)
        with self.assertRaisesRegex(w.Halt, "one commit"):
            self.cli()
        self.assertEqual(self.pushes, 0)

    def test_revision_recovers_after_status_error(self):
        self.data.update(review_branch="agent/8-change", reviewed_head=self.data["base"])
        self.git("push", "origin", self.data["base"] + ":refs/heads/agent/8-change")
        with patch.object(publish, "preview", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                self.cli()
        self.assertEqual(self.pushes, 1)
        self.assertEqual(self.cli(), 1)
        self.assertEqual(self.pushes, 1)
        self.assertEqual(self.git("ls-remote", self.remote).split()[0], self.head)

    def test_html_profile_publishes_only_verified_index(self):
        (self.site/"index.html").write_bytes(b"old\n")
        self.git("add", "index.html")
        self.git("commit", "-m", "Add page")
        self.data.update(base=self.git("rev-parse", "HEAD"), file="index.html", profile="page")
        w.check_assignment.return_value = self.data.copy()
        html = b'<a href="https://github.com/example/site">Source</a>\n'
        self.data["candidate"] = hashlib.sha256(html).hexdigest()
        proof = json.loads(self.proof.read_text())
        w.save(self.proof, dict(proof, candidate=self.data["candidate"], file="index.html", profile="page"))
        (self.site/"index.html").write_bytes(html)
        self.git("commit", "-am", "Update page")
        self.head = self.git("rev-parse", "HEAD")
        (self.dest/"index.html").write_bytes(html)
        self.assertEqual(self.cli("--dry-run"), 0)
        self.assertEqual(self.pushes, 0)
        self.assertEqual(self.cli(), 1)
        self.assertEqual(self.pushes, 1)

    def test_create_once_and_reuse_after_retry(self):
        self.successful_preview()
        self.assertEqual(self.cli(), 0)
        self.assertEqual(self.cli(), 0)
        self.assertEqual((self.pushes, len(self.posts)), (1, 1))
        body = next(x for x in self.posts[0] if x.startswith("body="))
        self.assertIn("Refs #8", body)
        self.assertIn("https://demo.vercel.app", body)
        self.assertIn(self.head[:12], body)
        result = json.loads((self.dest/"publication.json").read_text())
        self.assertEqual(result["pr"], dict(number=42, url="https://github.com/example/site/pull/42"))

    def test_recover_after_github_created_draft_but_response_lost(self):
        self.successful_preview()
        def unreliable(*args):
            result = self.dispatch(*args)
            if "POST" in args:
                raise RuntimeError("timeout")
            return result
        with patch.object(w, "require", side_effect=unreliable):
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                self.cli()
        self.assertEqual(self.cli(), 0)
        self.assertEqual((self.pushes, len(self.posts)), (1, 1))

    def test_closed_ready_wrong_base_and_ambiguous_prs_block_push(self):
        self.data["reviewed_head"] = self.data["base"]
        self.git("push", "origin", self.data["base"] + ":refs/heads/agent/8-change")
        for changes in (dict(state="closed"), dict(draft=False),
                        dict(base=dict(ref="other")), dict(number=12)):
            pr = self.draft()
            pr["head"]["sha"] = self.data["base"]
            pr.update(changes)
            self.pulls = [pr] if "number" not in changes else [pr, self.draft()]
            with self.assertRaises(w.Halt):
                self.cli()
        self.assertEqual(self.pushes, 0)
        self.assertFalse(self.posts)

    def test_missing_recorded_draft_is_not_replaced(self):
        self.successful_preview()
        self.cli()
        self.pulls.clear()
        with self.assertRaisesRegex(w.Halt, "Missing"):
            self.cli()
        self.assertEqual(len(self.posts), 1)

    def test_failed_preview_never_opens_pr(self):
        self.successful_preview()
        self.statuses[0]["state"] = "failure"
        self.assertEqual(self.cli(), 1)
        self.assertFalse(self.posts)

    def test_draft_uses_reviewed_metadata(self):
        data = dict(self.data, file="notes.txt", title="Correct link", summary="Before A, after B")
        title, body = publish.draft_text(data, self.head, "https://demo.vercel.app")
        self.assertEqual(title, data["title"])
        self.assertIn(data["summary"], body)
        self.assertIn("notes.txt", body)

    def test_revision_reuses_open_draft_without_editing_it(self):
        self.data["reviewed_head"] = self.data["base"]
        self.git("push", "origin", self.data["base"] + ":refs/heads/agent/8-change")
        self.pulls = [self.draft()]
        self.pulls[0]["head"]["sha"] = self.data["base"]
        self.successful_preview()

        def advance_branch(*args):
            result = self.dispatch(*args)
            if args[0] == "git" and args[3] == "push":
                self.pulls[0]["head"]["sha"] = self.head
            return result

        with patch.object(w, "require", side_effect=advance_branch):
            self.assertEqual(self.cli(), 0)
        self.assertEqual(self.pushes, 1)
        self.assertFalse(self.posts)
        receipt = json.loads((self.dest/"publication.json").read_text())
        self.assertEqual(receipt["pr"]["number"], 42)

    def test_post_create_head_mismatch_does_not_record_success(self):
        self.successful_preview()

        def race(*args):
            result = self.dispatch(*args)
            if "POST" in args:
                self.pulls[0]["head"]["sha"] = "d"*40
            return result

        with patch.object(w, "require", side_effect=race):
            with self.assertRaisesRegex(w.Halt, "mismatched"):
                self.cli()
        self.assertNotIn("pr", json.loads((self.dest/"publication.json").read_text()))
