import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import assignment
import identities
import workflow as w


class Identities(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        patcher = patch.object(w, "ROOT", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home = root / "codex-birch-123"
        self.home.mkdir()
        w.save(self.home / "state.json", dict(id=self.home.name, kit=w.KIT, events=[],
                                              stage="passed", scoped_key=True))

    def test_reserve_avoids_existing_directory_and_legacy_alias(self):
        legacy = w.ROOT / "trial-900000000001"
        legacy.mkdir()
        w.save(legacy / "state.json", {})
        with patch("secrets.choice", side_effect=["birch", "maple", "ash"]), patch(
                "secrets.randbelow", side_effect=[123, 1, 42]):
            self.assertEqual(identities.reserve(w.ROOT), "codex-ash-042")

    def test_cutover_only_after_scoped_pass(self):
        legacy = w.ROOT / "trial-900000000001"
        legacy.mkdir()
        w.save(legacy / "state.json", dict(stage="passed", scoped_key=True))
        assignment.check_trial(w, self.home)
        with self.assertRaisesRegex(w.Halt, "Legacy worker retired"):
            assignment.check_trial(w, legacy)
        w.save(self.home / "state.json", dict(stage="paused", scoped_key=True))
        assignment.check_trial(w, legacy)

    def test_names(self):
        self.assertRegex(identities.isolation(self.home.name), r"^isolation-birch-123-[a-f0-9]{8}$")
        self.assertRegex(identities.verifier("owner/My_Project.io", 7, 2),
                         r"^verify-my-project-io-7-r2-[a-f0-9]{8}$")
        self.assertFalse(identities.worker("codex-birch-123/.."))
        self.assertFalse(identities.worker("codex-birch-123-v-12345678"))

    def test_checked_removal_preserves_proof(self):
        name = identities.verifier("owner/site", 4)
        proof = self.home / name / "result.json"
        proof.parent.mkdir()
        record = dict(peer=name, worker=self.home.name, stage="passed")
        w.save(proof, record)
        row = dict(id="one", name=name, agent="codex", status="stopped",
                   workspaces=[str(proof.parent / "worker")])
        rows = json.dumps([row])
        with patch("sys.stderr"):
            for changed in (dict(id="two"), dict(status="running"), dict(workspaces=["elsewhere"])):
                with patch.object(w, "sbx", side_effect=[rows, json.dumps([dict(row, **changed)])]) as cli:
                    w.retire_verifier(self.home, name, proof, record)
                    self.assertTrue(all(c.args[0] == "ls" for c in cli.call_args_list))
            with patch.object(w, "sbx") as cli:
                w.retire_verifier(self.home, name, proof, dict(record, stage="checking"))
                w.retire_verifier(self.home, self.home.name, proof, record)
                cli.assert_not_called()
        with patch.object(w, "sbx", side_effect=[rows, rows, "", "[]"]) as cli:
            w.retire_verifier(self.home, name, proof, record)
            self.assertEqual(cli.call_args_list[2].args, ("rm", "--force", name))
            self.assertEqual(json.loads(proof.read_text()), record)
