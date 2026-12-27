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
        self.approval = dict(repo="example/settings", base="a"*40, file="sample.ini",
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
