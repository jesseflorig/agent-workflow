import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import assignment
import reconcile
import workflow as w


class Sync(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(w, "ROOT", root))
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.fetch = stack.enter_context(patch.object(reconcile, "fetch"))
        self.read = stack.enter_context(patch.object(assignment, "read_file", return_value=b"verified"))
        self.command = stack.enter_context(patch.object(w, "command", side_effect=AssertionError))
        self.folder = root/"assignment-demo"
        self.folder.mkdir()
        self.record = self.folder/"result.json"
        self.snapshot = self.folder/"sync.json"
        self.repo = "example/site"
        worker = "trial-" + "1"*12
        (root/worker).mkdir()
        self.data = dict(repo=self.repo, issue=4, worker=worker, stage="review", time="1",
                         branch="main", candidate=hashlib.sha256(b"verified").hexdigest(),
                         base="c"*40, profile="source-link")
        w.save(self.record, self.data)
        self.receipt = dict(branch="agent/4-link", head="a"*40, candidate=self.data["candidate"],
                            pr=dict(number=9))
        w.save(self.folder/"publication.json", self.receipt)
        self.pr = dict(number=9, state="OPEN", isDraft=True, headRefName="agent/4-link",
                       headRefOid="a"*40, baseRefName="main", reviewDecision=None,
                       headRepository=dict(nameWithOwner=self.repo), mergeCommit=None,
                       comments=dict(totalCount=2), reviews=dict(totalCount=1),
                       reviewThreads=dict(nodes=[dict(isResolved=False)], pageInfo=dict(hasNextPage=False)),
                       commits=dict(nodes=[dict(commit=dict(oid="a"*40, statusCheckRollup=None))]))
        self.fetch.return_value = dict(nameWithOwner=self.repo, issue=dict(state="OPEN"), pullRequest=self.pr)

    def cli(self, *args):
        with patch("sys.argv", ["agent", *args]):
            return w.main()

    def test_feedback_summary_and_local_review(self):
        self.pr.update(reviewDecision="CHANGES_REQUESTED", body="untrusted feedback")
        self.assertEqual(self.cli("sync", self.repo, "4"), 0)
        result = json.loads(self.snapshot.read_text())
        self.assertEqual(result["outcome"], "changes_requested")
        self.assertEqual(result["checks"], "UNVERIFIED")
        self.assertEqual(result["unresolved"], 1)
        self.assertNotIn("untrusted", self.snapshot.read_text())
        self.cli("review", self.repo, "4")
        self.assertIn("changes_requested", self.output.getvalue())
        self.command.assert_not_called()

    def question(self):
        self.data["profile"] = "resume-label"
        w.save(self.record, self.data)
        node = dict(databaseId=123, updatedAt="today", author={"__typename": "User"},
                    body="Move PDF to the Resume title instead? private text")
        self.pr["comments"]["nodes"] = [node, dict(node, author={"__typename": "Bot"})]
        self.assertEqual(self.cli("sync", self.repo, "4"), 0)
        self.assertNotIn("reply", json.loads(self.snapshot.read_text())["feedback"][0])
        with patch("reply_model.generate", return_value="Keep Resume (PDF) visible.") as gen:
            for _ in range(2):
                self.assertEqual(self.cli("sync", self.repo, "4", "--draft-reply", "issuecomment-123"), 0)
            gen.assert_called_once_with(w, self.data, node["body"])
        item, = json.loads(self.snapshot.read_text())["feedback"]
        self.assertEqual(item["kind"], "question")
        self.assertIn("Resume (PDF)", item["reply"])
        self.assertNotIn("private text", self.snapshot.read_text() + self.output.getvalue())
        self.command.assert_not_called()
        return node, item["key"]

    def test_reply_once_after_approval(self):
        _, key = self.question()
        self.command.return_value = (0, "")
        self.command.side_effect = None
        args = ("sync", self.repo, "4", "--approve-reply", key)
        self.assertEqual(self.cli(*args), 0)
        self.assertEqual(self.cli(*args), 1)
        self.command.assert_called_once()
        self.assertIn("repos/example/site/issues/9/comments", self.command.call_args.args)
        self.assertIn("#issuecomment-123", str(self.command.call_args))

    def test_posted_reply_survives_close_and_reopen(self):
        node, key = self.question()
        self.command.side_effect = None
        self.command.return_value = (0, "")
        self.assertEqual(self.cli("sync", self.repo, "4", "--approve-reply", key), 0)
        self.pr["state"] = "CLOSED"
        self.assertEqual(self.cli("sync"), 0)
        self.pr["state"] = "OPEN"
        with patch("reply_model.generate") as generate:
            self.assertEqual(self.cli("sync", self.repo, "4", "--draft-reply", "issuecomment-123"), 0)
            generate.assert_not_called()
        self.assertIn("Reply posted", self.output.getvalue())
        self.assertEqual(self.cli("sync", self.repo, "4", "--approve-reply", key), 1)
        self.command.assert_called_once()
        node["updatedAt"] = "tomorrow"
        self.assertEqual(self.cli("sync"), 0)
        self.assertNotIn("key", json.loads(self.snapshot.read_text())["feedback"][0])

    def test_superseded_model_draft_requires_fresh_approval(self):
        _, key = self.question()
        with patch("reply_model.DRAFT_VERSION", 999), patch("reply_model.generate") as generate:
            self.assertEqual(self.cli("sync", self.repo, "4", "--approve-reply", key), 1)
            generate.assert_not_called()
        self.command.assert_not_called()

    def test_changed_or_incomplete_feedback_blocks_post(self):
        node, key = self.question()
        args = ("sync", self.repo, "4", "--approve-reply", key)
        node["updatedAt"] = "tomorrow"
        self.assertEqual(self.cli(*args), 1)
        node["updatedAt"] = "today"
        self.pr["comments"]["pageInfo"] = dict(hasPreviousPage=True)
        self.assertEqual(self.cli(*args), 1)
        self.pr["state"] = "CLOSED"
        self.assertEqual(self.cli(*args), 1)
        self.command.assert_not_called()

    def test_inline_reply_targets_thread_root(self):
        node, _ = self.question()
        self.pr["comments"]["nodes"] = []
        self.pr["reviewThreads"]["nodes"][0]["comments"] = dict(
            nodes=[dict(node, databaseId=22, body="Please update this"), node])
        with patch("reply_model.generate", return_value="A different answer"):
            self.cli("sync", self.repo, "4", "--draft-reply", "discussion_r123")
        first, second = json.loads(self.snapshot.read_text())["feedback"]
        self.assertEqual(first["kind"], "revision")
        self.command.side_effect = None
        self.command.return_value = (0, "")
        self.assertEqual(self.cli("sync", self.repo, "4", "--approve-reply", second["key"]), 0)
        self.assertIn("repos/example/site/pulls/9/comments/22/replies", self.command.call_args.args)

    def test_closed_then_reopened(self):
        before = self.record.read_bytes()
        self.pr["state"] = "CLOSED"
        self.assertEqual(self.cli("sync"), 0)
        with self.assertRaisesRegex(w.Halt, "Reopen"):
            assignment.check_synced_state(w, self.record)
        self.pr.update(state="OPEN", reviewDecision="APPROVED", isDraft=False)
        self.assertEqual(self.cli("sync"), 0)
        assignment.check_synced_state(w, self.record)
        self.assertEqual(json.loads(self.snapshot.read_text())["outcome"], "approved")
        self.assertEqual(self.record.read_bytes(), before)

    def test_legacy_merge_and_mismatch(self):
        del self.receipt["pr"]
        w.save(self.folder/"publication.json", self.receipt)
        w.save(self.folder/"draft.json", dict(headRefOid="a"*40, baseRefName="main", number=9))
        self.pr.update(state="MERGED", mergeCommit=dict(oid="b"*40))
        self.read.return_value = b"changed"
        self.assertEqual(self.cli("sync"), 1)
        self.assertFalse(self.snapshot.exists())
        self.read.return_value = b"verified"
        self.assertEqual(self.cli("sync"), 0)
        self.read.assert_called_with(w, self.repo, "b"*40, "index.html")
        with self.assertRaisesRegex(w.Halt, "merged"):
            assignment.check_synced_state(w, self.record)

    def test_stale_head_or_api_failure_preserves_snapshot(self):
        self.assertEqual(self.cli("sync"), 0)
        before = self.snapshot.read_bytes()
        self.pr["headRefOid"] = "d"*40
        self.assertEqual(self.cli("sync"), 1)
        self.fetch.side_effect = RuntimeError("sensitive error")
        self.assertEqual(self.cli("sync"), 1)
        self.assertNotIn("sensitive error", self.output.getvalue())
        self.assertEqual(self.snapshot.read_bytes(), before)

    def test_deferred_without_publication_is_untouched(self):
        folder = self.folder.parent/"assignment-other"
        folder.mkdir()
        w.save(folder/"result.json", dict(self.data, issue=8, stage="deferred"))
        self.assertEqual(self.cli("sync", self.repo, "8"), 0)
        self.fetch.assert_not_called()
        self.fetch.side_effect = RuntimeError()
        self.assertEqual(self.cli("sync"), 1)
        self.assertIn("deferred locally", self.output.getvalue())

    def test_incomplete_filter_is_rejected(self):
        with self.assertRaises(w.Halt):
            self.cli("sync", self.repo)

    def test_unpublished_revision_does_not_hide_published_pr(self):
        folder = self.folder/"revision-local"
        folder.mkdir()
        w.save(folder/"result.json", dict(self.data, time="2", candidate="d"*64))
        self.assertEqual(self.cli("sync", self.repo, "4"), 0)
        self.assertTrue(self.snapshot.exists())
        self.assertFalse((folder/"sync.json").exists())
