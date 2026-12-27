from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import assignment
import task_spec as spec
import workflow as w


class Contract(unittest.TestCase):
    def setUp(self):
        self.source = b"version=1\nprivate=untouched\n"
        self.script = b'raise RuntimeError("must not run on host")'
        self.approval = dict(repo="example/settings", issue=1, base="a"*40, file="sample.ini",
                             profile="version", title="Update version", summary="Version change",
                             context="Version field only", mode="replace", before="version=1\n",
                             after="version=2\n", source_bytes=len(self.source),
                             source_sha256=spec.digest(self.source), check="checks/version.py",
                             check_sha256=spec.digest(self.script), check_args=["2"])
        self.read = Mock(return_value=self.script)

    def test_only_approved_fragment_changes(self):
        part = spec.fragment(w, self.source, self.approval)
        self.assertEqual(part, b"version=1\n")
        self.assertEqual(spec.assemble(w, self.source, self.approval, part, b"version=2\n"),
                         b"version=2\nprivate=untouched\n")
        for bad in (part, b"version=3\n", b"version=2\nextra"):
            with self.assertRaises(w.Halt):
                spec.assemble(w, self.source, self.approval, part, bad)
        with self.assertRaises(w.Halt):
            spec.fragment(w, self.source*2, self.approval)

    def test_bounded_append(self):
        spec_data = dict(self.approval, mode="append")
        for bad in (b'other', self.source, self.source+b' \n', self.source+b'\0\n',
                    self.source+b'x'*4096+b'\n', self.source+b'x'):
            with self.assertRaises(w.Halt):
                spec.assemble(w, self.source, spec_data, self.source, bad)

    def test_refuse_missing_or_unsafe_contract(self):
        for values in (dict(mode="unknown"), dict(file=".git/config"), dict(file="result.json"), dict(file="report.json"),
                       dict(file="a/b.txt"), dict(check="../bad.py"), dict(check="https://bad"),
                       dict(check_sha256="0"*64), dict(check_args=["bad\0"]), dict(report={})):
            with self.subTest(values=values), self.assertRaises(w.Halt):
                spec.prepare(w, dict(self.approval, **values), self.read)

    def test_verify_asset_identity_before_generation(self):
        approval = dict(self.approval, assets={"Example file.txt": "b"*40})
        with patch.object(w, "require", return_value="b"*40) as api:
            spec.prepare(w, approval, self.read)
            self.assertIn("repos/example/settings/contents/Example%20file.txt?ref=" + "a"*40,
                          api.call_args.args)
            api.return_value = "c"*40
            with self.assertRaises(w.Halt):
                spec.prepare(w, approval, self.read)

    def test_pinned_check_runs_only_in_peer(self):
        check = spec.prepare(w, self.approval, self.read)
        self.read.assert_called_once_with(w, "example/settings", "a"*40, "checks/version.py")
        with tempfile.TemporaryDirectory() as tmp, patch.object(w, "create"), patch.object(
                w, "preflight"), patch.object(w, "check_scope") as scope, patch.object(
                w, "sbx", return_value=spec.digest(self.source)) as sbx:
            peer = assignment.verify(w, Path(tmp), self.source, self.approval, check)
            scope.assert_called_once_with(peer, verifier=True)
            self.assertEqual(sbx.call_args_list[0].args[4:], (peer, "python3", "-I", "-c",
                             self.script.decode(), spec.digest(self.source), str(len(self.source)), "2"))
            sbx.assert_called_with("stop", peer)
            sbx.return_value = "wrong"
            with self.assertRaises(w.Halt):
                assignment.verify(w, Path(tmp), self.source, self.approval, check)

    def test_legacy_filename_requires_unique_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"result.json"
            data = dict(stage="review", candidate=spec.digest(self.source))
            (path.parent/"example.ini").write_bytes(self.source)
            self.assertEqual(spec.historical(path, data.copy())["file"], "example.ini")
            (path.parent/"copy.ini").write_bytes(self.source)
            self.assertNotIn("file", spec.historical(path, data.copy()))


class Draft(unittest.TestCase):
    def setUp(self):
        import json
        import sys
        from contextlib import ExitStack
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(w, "ROOT", self.root))
        self.receipt = dict(repo="example/settings", issue=1, visibility="PUBLIC",
                            base="a"*40, branch="main", content_sha256="b"*64)
        stack.enter_context(patch.object(w, "check_assignment", return_value=self.receipt))
        stack.enter_context(patch.object(w, "sbx", side_effect=AssertionError))
        self.stack = stack
        self.run = assignment.run
        stack.enter_context(patch.object(assignment, "run", side_effect=AssertionError))
        self.files = {"sample.ini": b"old", "checks/test.py": b"raise Exception()"}
        self.read = stack.enter_context(patch.object(
            assignment, "read_file", side_effect=lambda *args: self.files[args[-1]]))
        self.argv = ["agent", "assign", "example/settings", "1"]
        stack.enter_context(patch.object(sys, "argv", self.argv))
        self.argv.extend(["--prepare", *self.files])
        w.main()
        self.path = next(self.root.glob("assignment-draft-*.json"))
        self.data = json.loads(self.path.read_text())
        self.argv[4:] = ["--approve-draft", self.path.stem.split("-")[-1]]
        self.target = self.root / "approvals" / ("b"*64 + ".json")
        worker = "trial-" + "c"*12
        (self.root / worker).mkdir()
        w.save(self.root / worker / "state.json", dict(stage="passed", scoped_key=True))
        self.complete = dict(self.data, worker=worker, title="Change version", summary="Update",
                             context="Settings", profile="version", brief="Update the value",
                             mode="replace", before="old", after="new")

    def test_prepare_then_approve_once(self):
        import json
        self.assertFalse(self.target.exists())
        self.assertEqual(self.data["source_bytes"], 3)
        self.assertEqual(self.data["check_sha256"], spec.digest(self.files["checks/test.py"]))
        w.save(self.path, self.complete)
        w.main()
        w.save(self.path, dict(self.complete, brief="Changed"))
        with self.assertRaises(w.Halt):
            w.main()
        self.assertEqual(json.loads(self.target.read_text()), self.complete)

    def test_reject_incomplete_stale_or_invalid(self):
        for changes in (dict(worker=""), dict(base="d"*40), dict(content_sha256="e"*64),
                        dict(before="missing"), dict(check_sha256="0"*64), dict(source_sha256="0"*64)):
            w.save(self.path, dict(self.complete, **changes))
            with self.assertRaises(w.Halt):
                w.main()
            self.assertFalse(self.target.exists())

    def test_reject_private_and_unsafe_before_fetch(self):
        self.read.reset_mock()
        with self.assertRaises(w.Halt):
            assignment.draft(w, dict(self.receipt, visibility="PRIVATE"), *self.files)
        with self.assertRaises(w.Halt):
            assignment.draft(w, self.receipt, "sample.ini", "../check.py")
        self.read.assert_not_called()

    def interactive(self, answer="approve"):
        self.argv[4:] = []
        self.stack.enter_context(patch.object(assignment, "run", self.run))
        self.stack.enter_context(patch("sys.stdin.isatty", return_value=True))
        self.stack.enter_context(patch("builtins.print"))
        answers = [*self.files, "", "replace", "old", "new", "version",
                   "Update the value", "Change version", "Update", "Settings", answer]
        return self.stack.enter_context(patch("builtins.input", side_effect=answers))

    def test_guided_assignment_publishes_after_approval(self):
        import json
        self.interactive()
        worker = self.complete["worker"]
        with patch.object(w, "sbx", return_value="[]"), patch.object(
                w, "inventory", return_value={worker: {"status": "stopped"}}), patch.object(
                w, "check_scope"), patch.object(w, "openai_entry", return_value=True), patch.object(
                w, "active"), patch.object(w, "preflight"), patch.object(w, "reuse_worker"), patch.object(
                assignment, "generate", return_value=b"new") as generate, patch.object(
                assignment, "verify", return_value="peer"), patch("publish.automatic", return_value=0) as publish:
            self.assertEqual(w.main(), 0)
            self.assertEqual(json.loads(self.target.read_text()), self.complete)
            generate.assert_called_once()
            publish.assert_called_once()

    def test_cancel_before_execution(self):
        self.interactive("no")
        with self.assertRaisesRegex(w.Halt, "cancelled"):
            w.main()
        self.assertFalse(self.target.exists())

    def test_eof_before_execution(self):
        self.interactive(EOFError())
        with self.assertRaisesRegex(w.Halt, "cancelled"):
            w.main()
        self.assertFalse(self.target.exists())

    def test_issue_changes_during_review(self):
        self.interactive()
        w.check_assignment.side_effect = [self.receipt, dict(self.receipt, content_sha256="d"*64)]
        with self.assertRaisesRegex(w.Halt, "matching public issue"):
            w.main()
        self.assertFalse(self.target.exists())

    def test_noninteractive_or_dry_run_never_prompts(self):
        prompt = self.interactive()
        with patch("sys.stdin.isatty", return_value=False), self.assertRaises(w.Halt):
            w.main()
        self.argv.append("--dry-run")
        self.assertEqual(w.main(), 0)
        prompt.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_multiple_workers_prompt_and_validate_selection(self):
        other = self.root / ("trial-" + "d"*12)
        other.mkdir()
        w.save(other / "state.json", dict(stage="passed", scoped_key=True))
        with patch("builtins.input", return_value="unknown") as prompt:
            with self.assertRaisesRegex(w.Halt, "Choose a listed worker"):
                assignment.guided(w, self.receipt, False)
            self.assertIn("Worker ID", prompt.call_args.args[0])
        with patch("builtins.input", side_effect=[other.name, *self.files, "", "append",
                                                  "settings", "Update", "Title", "Summary", "Context", "approve"]):
            data = assignment.guided(w, self.receipt, False)
        self.assertEqual(data["worker"], other.name)

    def test_worker_alias_selects_full_id_and_rejects_collisions(self):
        other = self.root / "trial-900000000001"
        other.mkdir()
        w.save(other / "state.json", dict(stage="passed", scoped_key=True))
        alias = w.worker_alias(other.name)
        self.assertEqual(alias, "codex-maple-001")
        with patch("builtins.input", side_effect=[alias, *self.files, "", "append",
                                                  "settings", "Update", "Title", "Summary", "Context", "approve"]):
            data = assignment.guided(w, self.receipt, False)
        self.assertEqual(data["worker"], other.name)
        duplicate = self.root / "trial-9000000003e9"
        duplicate.mkdir()
        w.save(duplicate / "state.json", dict(stage="passed", scoped_key=True))
        with patch("builtins.input", return_value=alias), self.assertRaisesRegex(w.Halt, "unique alias"):
            assignment.guided(w, self.receipt, False)
