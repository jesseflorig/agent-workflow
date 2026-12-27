import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import workflow as w


class Trials(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(w, 'ROOT', root))
        self.root = root
        stack.enter_context(patch.object(w.time, "sleep"))
        self.signed_out = False
        self.actions = []
        self.calls = []
        stack.enter_context(patch.object(w, 'command', self.fake))

    def fake(self, *args, interactive=False):
        self.calls.append(args)
        if args[-1] == w.DOWNLOAD_PROMPT:
            (self.home/'worker/index.html').write_bytes(w.DOWNLOAD)
            return 0, ''
        if args[-1] == w.LABEL_PROMPT:
            self.assertFalse(interactive)
            (self.home/'worker/index.html').write_bytes(w.LABEL)
            return 0, ''
        if 'codex login status' in args[-1]:
            return 0, 'api'
        if interactive:
            action = self.actions.pop(0)
            if action == 'interrupt':
                raise KeyboardInterrupt()
            if action == 'fix':
                (self.home/'worker/index.html').write_bytes(w.FIX)
            if action == 'tamper':
                (self.home/'worker/check.sh').write_text('exit 0')
            return 0, ''
        if args[:2] == ('sbx', 'version'):
            return 0, 'sbx version v0.57.0'
        verb = args[2]
        if verb == 'create':
            if '-v-' not in args[4]:
                self.home = Path(args[-1]).parent
            return 0, ''
        if verb == 'ls':
            removed = {c[-1] for c in self.calls if c[2:3] == ('rm',)}
            rows = [dict(name=c[4], id=c[4], agent='codex', status='stopped', workspaces=[c[-1]])
                    for c in self.calls if c[2:3] == ('create',) and c[4] not in removed]
            return 0, json.dumps(rows)
        if verb == 'rm':
            self.assertIn('-v-', args[-1])
            return 0, ''
        if verb == 'settings':
            return 0, 'false'
        if verb in ('secret', 'stop'):
            return 0, ''
        if verb == 'policy':
            if args[3] == 'check':
                allowed = args[-1] == 'example.com'
                return int(not allowed), ('Allowed:' if allowed else 'Denied:') + ' target\nContext: sandbox:' + args[-2]
            count = sum(c[2:5] == args[2:5] for c in self.calls)
            return 0, f'{args[4]} network localhost:443 forward Denied by local rule {count}'
        if args[-1] == 'check.sh':
            p = subprocess.run(['sh', 'check.sh'], cwd=args[5], capture_output=True, text=True)
            return p.returncode, p.stdout.strip()
        if args[-2:] == ('login', 'status'):
            return int(self.signed_out), ''
        if args[-1] == '--version':
            return 0, 'codex-cli 0.1.0'
        if args[-1] == 'https://example.com/':
            return 0, '200'
        if args[-1].endswith(w.AUTH):
            return 0, 'rejected'
        if 'host.docker.internal' in args[-1]:
            return 0, ''
        raise AssertionError(args)

    def cli(self, *args):
        with patch('sys.argv', ['agent', *args]):
            return w.main()

    def state(self):
        return json.loads((self.home/'state.json').read_text())

    def test_correction(self):
        self.actions = ['miss', 'fix']
        self.assertEqual(self.cli('start'), 1)
        self.assertEqual(self.state()['stage'], 'correction')
        self.assertEqual(self.cli('resume', self.home.name), 0)
        self.assertEqual(self.state()['attempts'], 2)
        names = [c[4] for c in self.calls if c[2:3] == ('create',)]
        self.assertEqual(len(set(names)), 3)
        self.assertRegex(names[0], w.identities.WORKER)
        self.assertEqual([c[-1] for c in self.calls if c[2:3] == ('rm',)], [names[2]])
        self.assertEqual(self.state()['stage'], 'passed')
        with self.assertRaises(RuntimeError):
            self.cli('resume', self.home.name)

    def test_interruption(self):
        self.actions = ['interrupt', 'fix']
        with self.assertRaises(KeyboardInterrupt):
            self.cli('start')
        self.assertEqual(self.calls[-1][2], 'stop')
        self.assertEqual(self.state()['stage'], 'paused')
        self.assertEqual(self.cli('resume', self.home.name), 0)
        self.assertEqual(self.state()['attempts'], 1)

    def test_exhaustion(self):
        self.actions = ['miss'] * 3
        self.cli('start')
        for _ in range(2):
            self.cli('resume', self.home.name)
        self.assertEqual(self.state()['stage'], 'exhausted')
        with self.assertRaises(RuntimeError):
            self.cli('resume', self.home.name)

    def test_tamper(self):
        self.actions = ['tamper']
        with self.assertRaises(w.Halt):
            self.cli('start')
        self.assertEqual(self.state()['stage'], 'halted')
        self.assertEqual(self.calls[-1][2], 'stop')
        with self.assertRaises(RuntimeError):
            self.cli('resume', self.home.name)

    def test_symlink(self):
        w.populate(self.root/'case', w.FILES)
        (self.root/'case/index.html').rename(self.root/'outside')
        (self.root/'case/index.html').symlink_to(self.root/'outside')
        with self.assertRaises(w.Halt):
            w.snapshot(self.root/'case')

    def test_proxy_403_requires_fresh_deny(self):
        log = 'sandbox network localhost:443 forward Denied by local rule 1'
        w.check_proxy('', log, 'sandbox')
        for before, after in [(log, log), ('', ''), ('', log.replace('Denied', 'Allowed'))]:
            with self.assertRaises(w.Halt):
                w.check_proxy(before, after, 'sandbox')

    def test_allow_private(self):
        with patch.object(w, 'command', return_value=(0, 'Allowed: localhost\nContext: sandbox:s')):
            with self.assertRaises(w.Halt):
                w.decision('s', 'localhost', False)

    def test_scrollbar_and_overflow(self):
        rows = [dict(width=x, client=x-15, scroll=x-15, links=8, tab=list(range(8)),
                     fonts=['a','b','c','d']) for x in [160,320,375,512,607,608,720,1024,1440]]
        self.assertTrue(w.browser_pass(rows))
        rows[0]['scroll'] += 1
        self.assertFalse(w.browser_pass(rows))

    def test_ci(self):
        sha = 'a' * 40
        good = json.dumps(dict(head_sha=sha, status='completed', conclusion='success',
                               name='test', html_url='https://github.com/x/y?private'))
        pending = json.dumps(dict(json.loads(good), status='in_progress', conclusion=None))
        failed = good.replace('success', 'failure')
        for data, code, expected in [('', 1, 'UNVERIFIED'), (good, 0, 'SUCCESS'),
                                     (failed, 1, 'UNSUCCESSFUL'), (pending, 1, 'PENDING'),
                                     (pending + '\n' + failed, 1, 'UNSUCCESSFUL')]:
            with patch.object(w, 'require', side_effect=[sha, data, sha]), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(w.ci('x/y', 2), code)
                self.assertIn('CI ' + expected, out.getvalue())
                record = json.loads(Path(out.getvalue().splitlines()[0]).read_text())
                self.assertEqual(record['outcome'], expected)
                self.assertEqual(record['all_reported_runs_successful'], code == 0)
        for record in self.root.glob('ci-*'):
            self.assertNotIn('private', record.read_text())
        with patch.object(w,'require',side_effect=[sha,good,'b'*40]):
            with self.assertRaises(RuntimeError):
                w.ci('x/y', 2)

    def test_stop_failure_halts(self):
        self.actions = ['fix']
        def fail_stop(*args, **kwargs):
            if args[2:3] == ('stop',):
                raise RuntimeError('unavailable')
            return self.fake(*args, **kwargs)
        with patch.object(w, 'command', fail_stop), self.assertRaises(w.Halt):
            self.cli('start')
        self.assertEqual(self.state()['stage'], 'halted')

    def test_verifier_interruption(self):
        self.actions = ['fix']
        calls = []
        def interrupt(name, folder):
            calls.append(name)
            if len(calls) == 2:
                raise KeyboardInterrupt()
        with patch.object(w, 'preflight', interrupt), self.assertRaises(KeyboardInterrupt):
            self.cli('start')
        self.assertTrue(self.state()['pending'])
        self.assertEqual(self.cli('resume', self.home.name), 0)
        self.assertEqual(self.state()['attempts'], 1)
        self.assertEqual(sum(c[0] == 'caffeinate' for c in self.calls), 1)

    def test_sign_in_cancelled_with_success_exit(self):
        self.actions = ['miss', 'fix']
        self.signed_out = True
        with self.assertRaisesRegex(RuntimeError, 'sign-in'):
            self.cli('start')
        self.assertEqual(self.state()['stage'], 'paused')
        self.assertEqual(self.state()['attempts'], 0)
        self.assertFalse(any(e['stage'] == 'verifying' for e in self.state()['events']))
        self.signed_out = False
        self.assertEqual(self.cli('resume', self.home.name), 0)
        self.assertEqual(self.state()['attempts'], 1)

    def test_auth_status_is_read_only(self):
        with patch.object(w.subprocess, 'run') as login:
            self.assertEqual(self.cli('auth', 'status'), 1)
            login.assert_not_called()
        self.assertEqual(self.calls, [('sbx', '--no-input', 'secret', 'ls', '--global',
                                       '--service', 'openai', '--quiet')])

    def test_auth_preserves_existing_credential(self):
        with patch.object(w, 'sbx', return_value='configured'), patch.object(w.subprocess, 'run') as login:
            self.assertEqual(self.cli('auth', 'login'), 0)
            login.assert_not_called()

    def test_host_login_rechecks_storage(self):
        for stored in ('configured', ''):
            with patch.object(w, 'sbx', side_effect=['', stored]), patch.object(w.subprocess, 'run') as login:
                login.return_value.returncode = 0
                if stored:
                    self.assertEqual(self.cli('auth', 'login'), 0)
                else:
                    with self.assertRaises(RuntimeError):
                        self.cli('auth', 'login')
                self.assertEqual(login.call_args.args[0], ['sbx','secret','set','openai','--oauth'])
                self.assertEqual(login.call_args.kwargs['stdout'], subprocess.DEVNULL)
                self.assertFalse(list(self.root.iterdir()))

    def test_scoped_enrollment_only_uses_stdin(self):
        name = 'trial-0123456789ab'
        with patch.object(w.sys.stdin, 'isatty', return_value=True), \
             patch.object(w.getpass, 'getpass', return_value='synthetic'), \
             patch.object(w, 'openai_entry', side_effect=[False,False,True,False]), \
             patch.object(w.subprocess, 'run') as store:
            store.return_value.returncode = 0
            self.assertEqual(w.authorize_worker(name), 'stored')
            store.assert_called_once_with(['sbx','secret','set','openai','--sandbox',name],
                                          input=b'synthetic\n', stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, timeout=60)

    def test_scoped_resume_does_not_enroll_verifier(self):
        self.actions = ['miss', 'fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and '-v-' not in name)), \
             patch.object(w.getpass, 'getpass') as prompt:
            self.assertEqual(self.cli('start','--scoped-key'), 1)
            self.assertEqual(self.cli('resume',self.home.name), 0)
            prompt.assert_not_called()
        events = self.state()['events']
        self.assertEqual([e['source'] for e in events if e['stage']=='authorized'], ['existing']*2)

    def test_global_entry_blocks_scoped_start(self):
        with patch.object(w, 'openai_entry', return_value=True), self.assertRaises(RuntimeError):
            self.cli('start','--scoped-key')
        self.assertFalse(self.calls)

    def test_verifier_credential_halts(self):
        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name)), self.assertRaises(w.Halt):
            self.cli('start','--scoped-key')
        self.assertEqual(self.state()['stage'], 'halted')
        self.assertEqual(self.state()['attempts'], 0)

    def test_noninteractive_missing_key_pauses(self):
        with patch.object(w.sys.stdin, 'isatty', return_value=False), self.assertRaises(RuntimeError):
            self.cli('start','--scoped-key')
        self.assertEqual(self.state()['stage'], 'paused')
        self.assertTrue(self.state()['scoped_key'])
        self.assertEqual(self.state()['attempts'], 0)

    def test_reuse_preserves_original_and_creates_new_verifier(self):
        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and '-v-' not in name)):
            self.cli('start', '--scoped-key')
            original = self.state()
            with patch.object(w, 'authorize_worker', side_effect=AssertionError):
                self.assertEqual(self.cli('reuse', self.home.name), 0)
            self.assertEqual(self.state(), original)
            result = json.loads((self.home/'reuse.json').read_text())
            self.assertEqual(result['stage'], 'passed')
            self.assertEqual(result['attempts'], 1)
            self.assertEqual(len(set(c[4] for c in self.calls if c[2:3]==('create',))), 3)
            with self.assertRaises(RuntimeError):
                self.cli('reuse', self.home.name)

    def test_missing_reuse_key_does_not_prompt(self):
        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and '-v-' not in name)):
            self.cli('start', '--scoped-key')
        with patch.object(w.getpass, 'getpass') as prompt, self.assertRaisesRegex(RuntimeError,'key missing'):
            self.cli('reuse', self.home.name)
        prompt.assert_not_called()

    def test_unscoped_trial_cannot_reuse(self):
        self.actions = ['fix']
        self.cli('start')
        with self.assertRaisesRegex(RuntimeError, 'passed scoped'):
            self.cli('reuse', self.home.name)

    def test_parallel_intersection(self):
        import parallel
        self.assertEqual(parallel.overlap(['10 14', '11 15']), 2)
        self.assertEqual(parallel.overlap(['10 14', '14 18']), 0)

    def test_parallel_refuses_unscoped(self):
        self.actions = ['fix']
        self.cli('start')
        with self.assertRaisesRegex(RuntimeError, 'scoped'):
            self.cli('parallel', self.home.name)

    def test_parallel_deny_before_tasks(self):
        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and w.identities.worker(name))):
            self.cli('start','--scoped-key')
            with patch.object(w, 'preflight'), patch.object(w, 'reuse_worker'), \
                 patch.object(w, 'sbx', return_value='200') as sbx, self.assertRaises(w.Halt):
                self.cli('parallel', self.home.name)
        self.assertEqual(sum(c.args[0] == 'stop' for c in sbx.call_args_list), 2)
        self.assertEqual(sum(c.args[0] == 'exec' for c in sbx.call_args_list), 1)
        self.assertEqual(self.state()['stage'], 'passed')

    def test_parallel_requires_positive_control(self):
        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and w.identities.worker(name))):
            self.cli('start','--scoped-key')
            with patch.object(w, 'preflight'), patch.object(w, 'reuse_worker'), \
                 patch.object(w, 'sbx', return_value='401') as sbx, self.assertRaises(w.Halt):
                self.cli('parallel', self.home.name)
        self.assertEqual(sum(c.args[0] == 'exec' for c in sbx.call_args_list), 2)
        self.assertEqual(sum(c.args[0] == 'stop' for c in sbx.call_args_list), 2)

    def test_concurrent_jobs_keep_primary_intact(self):
        import parallel
        def sandbox(*args):
            if args[0] != 'exec':
                return ''
            directory = Path(args[3])
            primary = directory == self.home / 'worker'
            if args[-1] == parallel.MODELS:
                return '200' if primary else '401'
            if not primary:
                (directory / 'index.html').write_bytes(w.FIX)
            return '10\n14'

        self.actions = ['fix']
        with patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and w.identities.worker(name))):
            self.cli('start', '--scoped-key')
            original = self.state()
            with patch.object(w, 'preflight'), patch.object(w, 'reuse_worker'), \
                 patch.object(w, 'sbx', side_effect=sandbox):
                self.assertEqual(self.cli('parallel', self.home.name), 0)
        self.assertEqual(original, self.state())
        result = json.loads(next(self.home.glob('isolation-*/result.json')).read_text())
        self.assertEqual(result['overlap_seconds_lower_bound'], 3)
        self.assertEqual(result['stage'], 'passed')

    def interrupt_edit(self):
        self.actions = ['fix']
        scope = patch.object(w, 'openai_entry', side_effect=lambda name=None: bool(name and w.identities.worker(name)))
        scope.start()
        self.addCleanup(scope.stop)
        self.cli('start', '--scoped-key')
        self.cli('reuse', self.home.name)
        with self.assertRaises(KeyboardInterrupt):
            self.cli('recover', self.home.name)
        self.assertEqual(self.calls[-1][2], 'stop')
        record = json.loads((self.home/'recover.json').read_text())
        self.assertEqual((record['stage'], record['attempts']), ('paused', 0))

    def test_resume_edit_without_second_model_call(self):
        self.interrupt_edit()
        self.assertEqual(self.cli('recover', self.home.name), 0)
        self.assertEqual(sum(c[-1] == w.DOWNLOAD_PROMPT for c in self.calls), 1)
        record = json.loads((self.home/'recover.json').read_text())
        self.assertEqual((record['stage'],record['attempts']), ('passed',1))
        self.assertEqual([e['stage'] for e in record['events']].count('restored'), 1)

    def test_checkpoint_change_halts(self):
        self.interrupt_edit()
        (self.home/'worker/index.html').write_bytes(w.LABEL)
        with self.assertRaises(w.Halt):
            self.cli('recover', self.home.name)
        self.assertEqual(sum(c[-1] == w.DOWNLOAD_PROMPT for c in self.calls), 1)

    def test_recovery_requires_followup(self):
        self.actions = ['fix']
        self.cli('start')
        with self.assertRaises(RuntimeError):
            self.cli('recover', self.home.name)

    def lifecycle_fixture(self):
        self.actions = ['fix']
        self.cli('start')
        name = self.home.name
        verifier = next(e['verifier'] for e in self.state()['events'] if 'verifier' in e)
        self.live = {key: dict(name=key, agent='codex', id=key, status='stopped',
                               workspaces=[str(self.home / folder)])
                     for key, folder in [(name, 'worker'), (verifier, verifier), ('other', 'other')]}

        def daemon(verb, *args):
            if verb == 'ls':
                return json.dumps(list(self.live.values()))
            if verb == 'stop':
                self.live[args[-1]]['status'] = 'stopped'
            elif verb == 'rm':
                del self.live[args[-1]]
            else:
                self.fail(verb)

        mock = patch.object(w, 'sbx', side_effect=daemon)
        self.addCleanup(mock.stop)
        self.daemon = mock.start()
        return name

    def test_list_hides_absent_without_hiding_stopped_or_running(self):
        name = self.lifecycle_fixture()
        verifier = next(k for k in self.live if k.startswith(name + '-v-'))
        del self.live[verifier]
        self.live[name]['status'] = 'running'
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.cli('list')
        self.assertIn('Codex worker', out.getvalue())
        self.assertIn('running', out.getvalue())
        self.assertNotIn(verifier, out.getvalue())
        self.assertNotIn('other', out.getvalue())
        self.assertIn('--all', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.cli('list', '--all')
        self.assertIn('Trial verifier', out.getvalue())
        self.assertIn('absent', out.getvalue())
        self.assertIn(verifier, out.getvalue())
        self.assertEqual([c.args for c in self.daemon.call_args_list], [('ls', '--json')]*2)

    def test_list_labels_verified_assignments_and_revisions(self):
        name = self.lifecycle_fixture()
        dest = self.root / 'assignment-example'
        dest.mkdir()
        for number, role in enumerate(('verifier', 'revision verifier')):
            peer = 'peer-' + str(number)*12
            folder = self.home / peer
            folder.mkdir()
            w.save(folder/'result.json', dict(worker=name, peer=peer))
            self.live[peer] = dict(name=peer, agent='codex', status='stopped',
                                   workspaces=[str(folder/'worker')])
            if number:
                dest = dest/'revision-example'
                dest.mkdir()
            w.save(dest/'result.json', dict(worker=name, verifier=peer, issue=17, brief='private'))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.cli('list')
        self.assertRegex(out.getvalue(), r'unknown +Issue #17 verifier')
        self.assertIn('Issue #17 revision verifier', out.getvalue())
        self.assertIn('stopped', out.getvalue())
        self.assertNotIn('private', out.getvalue())
        self.live[peer]['workspaces'] = ['/unexpected']
        with self.assertRaisesRegex(w.Halt, 'identity'):
            self.cli('list')

    def test_list_distinguishes_same_issue_across_repositories(self):
        name = self.lifecycle_fixture()
        for i, repo in enumerate(('beta/site', 'alpha/site', 'bad/repo\nprivate')):
            peer = 'peer-' + str(i)*12
            folder = self.home / peer
            folder.mkdir()
            w.save(folder/'result.json', dict(worker=name, peer=peer))
            self.live[peer] = dict(name=peer, agent='codex', status='stopped',
                                   workspaces=[str(folder/'worker')])
            dest = self.root / f'assignment-{i}'
            dest.mkdir()
            w.save(dest/'result.json', dict(worker=name, verifier=peer, issue=17, repo=repo))
        for args in ((), ('--all',)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.cli('list', *args)
            rows = [line.split() for line in out.getvalue().splitlines() if '#17' in line]
            self.assertEqual([(r[0], r[-1]) for r in rows],
                             [('alpha/site', 'peer-' + '1'*12), ('beta/site', 'peer-' + '0'*12),
                              ('unknown', 'peer-' + '2'*12)])
            self.assertNotIn('private', out.getvalue())
            self.assertRegex(out.getvalue(), r'- +Codex worker')

    def test_list_empty_inventory(self):
        self.lifecycle_fixture()
        self.live.clear()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.cli('list')
        self.assertIn('No tracked sandboxes present', out.getvalue())
        self.assertIn('--all', out.getvalue())

    def test_close_preview_and_retention(self):
        name = self.lifecycle_fixture()
        before = self.state()
        self.cli('list')
        self.cli('close', name)
        self.assertEqual(len(self.live), 3)
        self.assertFalse((self.home/'lifecycle.json').exists())
        self.cli('close', name, '--apply')
        self.cli('close', name, '--apply')
        self.assertEqual(list(self.live), ['other'])
        self.assertEqual(self.state(), before)
        self.assertEqual(self.cli('review', name), 0)
        with self.assertRaisesRegex(w.Halt, 'closed'):
            self.cli('resume', name)

    def test_stop_before_close(self):
        name = self.lifecycle_fixture()
        self.live[name]['status'] = 'running'
        with self.assertRaises(w.Halt):
            self.cli('close', name, '--apply')
        self.assertEqual(len(self.live), 3)
        self.cli('stop', name)
        self.assertEqual(self.live[name]['status'], 'stopped')
        self.assertEqual(len(self.live), 3)

    def test_wrong_mount_blocks_cleanup(self):
        name = self.lifecycle_fixture()
        self.live[name]['workspaces'] = ['/other']
        with self.assertRaises(w.Halt):
            self.cli('close', name, '--apply')
        self.assertEqual(len(self.live), 3)

    def test_interrupted_cleanup(self):
        name = self.lifecycle_fixture()
        daemon = self.daemon.side_effect

        def interrupted(verb, *args):
            if verb == 'rm' and args[-1] == name:
                raise KeyboardInterrupt()
            return daemon(verb, *args)

        self.daemon.side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.cli('close', name, '--apply')
        self.assertEqual(set(self.live), {name, 'other'})
        with self.assertRaises(w.Halt):
            self.cli('parallel', name)
        self.daemon.side_effect = daemon
        self.cli('close', name, '--apply')
        self.assertEqual(list(self.live), ['other'])

    def test_replaced_sandbox_blocks_removal(self):
        name = self.lifecycle_fixture()
        daemon = self.daemon.side_effect

        def replaced(verb, *args):
            result = daemon(verb, *args)
            for row in self.live.values():
                row['id'] += '-new'
            return result

        self.daemon.side_effect = replaced
        with self.assertRaisesRegex(w.Halt, 'changed'):
            self.cli('close', name, '--apply')
        self.assertEqual(len(self.live), 3)

    def test_prune_keeps_worker_and_peer_evidence(self):
        name = self.lifecycle_fixture()
        peer = 'peer-123456789abc'
        folder = self.home / peer
        folder.mkdir()
        result = folder / 'result.json'
        result.write_text(json.dumps(dict(worker=name, peer=peer)))
        self.live[peer] = dict(self.live[name], id=peer, name=peer,
                               workspaces=[str(folder/'worker')])
        worker = self.live[name].copy()
        self.cli('prune', name)
        self.assertEqual(len(self.live), 4)
        self.assertFalse((self.home/'lifecycle.json').exists())
        self.cli('prune', name, '--apply')
        self.cli('prune', name, '--apply')
        self.assertEqual(set(self.live), {name, 'other'})
        self.assertEqual(self.live[name], worker)
        self.assertTrue(result.exists())
        with patch.object(w, 'trial', return_value=0) as trial:
            self.cli('resume', name)
            trial.assert_called_once()

    def test_prune_requires_stopped_targets_and_existing_worker(self):
        name = self.lifecycle_fixture()
        verifier = next(k for k in self.live if '-v-' in k)
        self.live[verifier]['status'] = 'running'
        with self.assertRaises(w.Halt):
            self.cli('prune', name, '--apply')
        self.live[verifier]['status'] = 'stopped'
        del self.live[name]
        with self.assertRaises(w.Halt):
            self.cli('prune', name, '--apply')
        self.assertIn(verifier, self.live)

    def issue_data(self):
        return dict(nameWithOwner='example/site', visibility='PRIVATE', isArchived=False,
                    defaultBranchRef=dict(name='main', target=dict(oid='a'*40)),
                    issue=dict(number=2, state='OPEN', title='private title', body='private body',
                               updatedAt='2026-12-26T00:00:00Z', assignees=dict(totalCount=0),
                               closedByPullRequestsReferences=dict(totalCount=0)))

    def test_assign_uses_active_github_login(self):
        response = json.dumps(dict(data=dict(repository=self.issue_data())))
        with patch.object(w, "require", side_effect=["example", response]) as api:
            self.cli("assign", "site", "2", "--dry-run")
        self.assertEqual(api.call_args_list[0].args[:5], ("gh", "api", "--hostname", "github.com", "user"))
        self.assertIn("owner=example", api.call_args.args)
        preview, = self.root.glob("assignment-preview-*.json")
        self.assertEqual(json.loads(preview.read_text())["repo"], "example/site")

    def test_repo_shorthand_requires_valid_login(self):
        with patch.object(w, "require", return_value="") as api:
            with self.assertRaises(w.Halt):
                self.cli("assign", "site", "2", "--dry-run")
            api.assert_called_once()
        self.assertFalse(self.calls)

    def test_assign_host_only(self):
        data = self.issue_data()
        with patch.object(w, 'require', return_value=json.dumps(dict(data=dict(repository=data)))) as call:
            self.cli('assign', '--dry-run', 'example/site', '2')
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[:3], ('gh', 'api', 'graphql'))
        path, = self.root.glob('assignment-preview-*.json')
        receipt = json.loads(path.read_text())
        self.assertEqual(receipt['base'], 'a'*40)
        self.assertEqual(receipt['visibility'], 'PRIVATE')
        self.assertEqual(len(receipt['content_sha256']), 64)
        self.assertNotIn('private', path.read_text() + w.sys.stdout.getvalue())
        self.assertFalse(self.calls)

    def test_assign_refuses_conflicts(self):
        for field in ('assignees', 'closedByPullRequestsReferences', 'state'):
            data = self.issue_data()
            data['issue'][field] = 'CLOSED' if field == 'state' else dict(totalCount=1)
            with patch.object(w, 'require', return_value=json.dumps(dict(data=dict(repository=data)))):
                with self.assertRaises(w.Halt):
                    self.cli('assign', '--dry-run', 'example/site', '2')
        self.assertFalse(list(self.root.iterdir()))

    def test_assign_rejects_invalid_input_before_request(self):
        for repo, number in [('x/..', '1'), ('--help', '1'), ('example/site', '0')]:
            with self.assertRaises(RuntimeError):
                self.cli('assign', '--dry-run', '--', repo, number)
        self.assertFalse(self.calls)

    def test_assign_rejects_archived_repository(self):
        data = self.issue_data()
        data['isArchived'] = True
        with patch.object(w, 'require', return_value=json.dumps(dict(data=dict(repository=data)))):
            with self.assertRaisesRegex(w.Halt, 'Repository archived'):
                self.cli('assign', '--dry-run', 'example/site', '2')
        self.assertFalse(list(self.root.iterdir()))

    def test_assign_live_checks_eligibility_and_stops_before_execution(self):
        data = self.issue_data()
        for state, reason in [('CLOSED', 'open issue'), ('OPEN', 'Live assignment')]:
            data['issue']['state'] = state
            with patch.object(w, 'require', return_value=json.dumps(dict(data=dict(repository=data)))) as call:
                with self.assertRaisesRegex(w.Halt, reason):
                    self.cli('assign', 'example/site', '2')
                self.assertEqual(call.call_count, 1)
                self.assertEqual(call.call_args.args[:3], ('gh', 'api', 'graphql'))
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(self.calls)

    def test_no_standalone_intake_commands(self):
        for command in ('plan', 'preflight'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                self.cli(command, 'example/site', '2')
            self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.calls)

    def test_assignment_pipeline(self):
        self.run_assignment_case(False)

    def test_assignment_failed_preflight_never_calls_model(self):
        self.run_assignment_case(True)

    def test_revision_uses_reviewed_input_and_preserves_first_result(self):
        self.run_assignment_case(False, 'success')

    def test_revision_stops_when_head_moves_before_generation(self):
        self.run_assignment_case(False, 'stale')

    def test_revision_stops_when_head_moves_after_verification(self):
        self.run_assignment_case(False, 'late')

    def test_revision_rejects_unchanged_candidate(self):
        self.run_assignment_case(False, 'unchanged')

    def test_explicit_generation_retry(self):
        self.run_assignment_case(False, retry=True)

    def test_generation_timeout_reports_only_fixed_indicators(self):
        import assignment
        timeout = subprocess.TimeoutExpired('codex', 600, output=b'private prompt',
                                            stderr=b'Reconnecting 1/5: private response')
        with patch.object(w, 'sbx'), patch.object(w, 'command', side_effect=timeout):
            with self.assertRaises(assignment.GenerationTimeout) as caught:
                assignment.generate(w, 'worker', b'body {}', 'brief')
        self.assertEqual(str(caught.exception),
                         'Codex exceeded 600s (reconnecting). Inspect the worker before retrying.')

    def test_generation_closes_terminal_and_keeps_prompt_literal(self):
        import assignment
        brief = 'literal "$HOME" $(echo unexpected)'
        with patch.object(w, 'sbx', return_value='YQ=='), patch.object(
                w, 'command', return_value=(0, '')) as run:
            assignment.generate(w, 'worker', b'a', brief)
        args = run.call_args.args
        guest = args[args.index('worker') + 1:]
        self.assertEqual(guest[4:6], ('codex', 'exec'))
        # Keep the parent pipe open. The guest must still see immediate EOF.
        with subprocess.Popen([*guest[:4], 'sh', '-c',
                               'if read -r line; then exit 1; fi; printf %s "$1"',
                               'probe', guest[-1]], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as proc:
            try:
                self.assertEqual(proc.wait(timeout=3), 0)
                self.assertTrue(proc.stdout.read().endswith(brief))
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_only_generation_uses_extended_timeout(self):
        import assignment
        with patch.object(w, 'sbx'), patch.object(w, 'command', side_effect=subprocess.TimeoutExpired('codex', 600)) as run:
            with self.assertRaises(assignment.GenerationTimeout):
                assignment.generate(w, 'worker', b'body {}', 'brief')
            self.assertEqual(run.call_args.kwargs['timeout'], 600)

    def run_assignment_case(self, fail, revision=None, retry=False):
        import assignment
        import hashlib
        name = self.lifecycle_fixture()
        home = self.home
        w.save(home / 'state.json', dict(self.state(), scoped_key=True))
        receipt = dict(repo='example/site', issue=8, base='a'*40, branch='main',
                       visibility='PUBLIC', content_sha256='b'*64, stage='preview')
        original = b'[settings]\n'
        candidate = original + b'level=1\n'
        approval = dict(receipt, worker=name, brief='approved', mode='append', file='sample.ini',
                        profile='example', title='Update settings', summary='Test change', context='Example',
                        source_sha256=hashlib.sha256(original).hexdigest(), source_bytes=len(original),
                        check='checks/verify.py', check_sha256=hashlib.sha256(b'check').hexdigest())
        check = ('check', approval['source_sha256'], str(len(original)))
        (self.root/'approvals').mkdir()
        w.save(self.root/'approvals'/('b'*64+'.json'), approval)
        with contextlib.ExitStack() as stack:
            for key in ('check_scope', 'openai_entry', 'preflight', 'reuse_worker'):
                stack.enter_context(patch.object(w, key, return_value=True))
            stack.enter_context(patch.object(w, 'check_assignment', side_effect=lambda *_: receipt.copy()))
            stack.enter_context(patch.object(assignment, 'source', return_value=original))
            stack.enter_context(patch.object(assignment, 'read_file', return_value=b'check'))
            auto = stack.enter_context(patch('publish.automatic', return_value=0))
            gen = stack.enter_context(patch.object(assignment, 'generate', return_value=candidate))
            verify = stack.enter_context(patch.object(assignment, 'verify', return_value='peer'))
            self.cli('assign', 'example/site', '8', '--dry-run')
            gen.assert_not_called()
            auto.assert_not_called()
            dest = self.root/('assignment-'+'b'*64)
            self.assertFalse(dest.exists())
            if retry:
                gen.side_effect = assignment.GenerationTimeout('timed out')
                with self.assertRaises(assignment.GenerationTimeout):
                    self.cli('assign', 'example/site', '8')
                before = (dest/'result.json').read_bytes()
                with self.assertRaisesRegex(w.Halt, 'already reserved'):
                    self.cli('assign', 'example/site', '8')
                self.cli('assign', 'example/site', '8', '--retry', '--dry-run')
                self.assertEqual(before, (dest/'result.json').read_bytes())
                gen.assert_called_once()
                verify.assert_not_called()
                gen.side_effect = None
                self.cli('assign', 'example/site', '8', '--retry')
                result = json.loads((dest/'result.json').read_text())
                self.assertEqual(result['prior_attempts'], [json.loads(before)])
                self.assertEqual(result['stage'], 'review')
                with self.assertRaisesRegex(w.Halt, 'Only an interrupted'):
                    self.cli('assign', 'example/site', '8', '--retry')
                self.assertEqual(gen.call_count, 2)
                return
            if fail:
                w.preflight.side_effect = w.Halt('isolation failed')
                with self.assertRaisesRegex(w.Halt, 'isolation failed'):
                    self.cli('assign', 'example/site', '8')
                with self.assertRaisesRegex(w.Halt, 'Only an interrupted'):
                    self.cli('assign', 'example/site', '8', '--retry')
                gen.assert_not_called()
                verify.assert_not_called()
                self.assertEqual(json.loads((dest/'result.json').read_text())['stage'], 'interrupted')
                return
            self.cli('assign', 'example/site', '8')
            auto.assert_called_once()
            verify.assert_called_once_with(w, home, candidate, approval, check, 0)
            self.assertEqual((dest/'sample.ini').read_bytes(), candidate)
            self.assertIn('+level', (dest/'candidate.patch').read_text())
            self.assertEqual(json.loads((dest/'result.json').read_text())['stage'], 'review')
            with self.assertRaisesRegex(w.Halt, 'already reserved'):
                self.cli('assign', 'example/site', '8')
            gen.assert_called_once()
            if not revision:
                return
            initial = (dest/'result.json').read_bytes()
            deployed = original + b'level=2\n'
            revised = original + b'level=3\n'
            feedback = self.root/'feedback.txt'
            feedback.write_text('Increase level')
            head = 'c'*40
            args = ('revise', 'example/site', '8', '--branch', 'agent/8-example',
                    '--head', head, '--feedback-file', str(feedback))
            gen.reset_mock()
            verify.reset_mock()
            gen.return_value = deployed if revision == 'unchanged' else revised
            stack.enter_context(patch.object(assignment, 'read_file', side_effect=lambda *a: b'check' if a[-1].endswith('.py') else deployed))
            remote = stack.enter_context(patch.object(w, 'require', return_value=head))
            self.cli(*args, '--dry-run')
            gen.assert_not_called()
            self.assertFalse(list(dest.glob('revision-*')))
            if revision in ('stale', 'late'):
                remote.side_effect = [head] * (1 if revision == 'stale' else 2) + ['d'*40]
            if revision == 'success':
                self.cli(*args)
                verify.assert_called_once_with(w, home, revised, approval, check, 1)
                self.assertIn('Increase level', gen.call_args.args[3])
                self.assertEqual(gen.call_args.args[2], deployed)
                with self.assertRaisesRegex(w.Halt, 'already reserved'):
                    self.cli(*args)
            else:
                reason = 'unchanged' if revision == 'unchanged' else 'branch moved'
                with self.assertRaisesRegex(w.Halt, reason):
                    self.cli(*args)
                if revision == 'stale':
                    gen.assert_not_called()
            folder, = dest.glob('revision-*')
            self.assertEqual((dest/'result.json').read_bytes(), initial)
            record = json.loads((folder/'result.json').read_text())
            self.assertEqual(record['reviewed_head'], head)
            self.assertNotIn('Increase level', str(record))
            if revision == 'success':
                self.assertIn('-level=2', (folder/'candidate.patch').read_text())
            else:
                self.assertFalse((folder/'candidate.patch').exists())

    def test_assignment_approval_scope(self):
        import assignment
        approved = dict(repo='example/site', issue=8, base='a'*40, branch='main',
                        visibility='PUBLIC', content_sha256='b'*64, worker='trial-'+'0'*12)
        for key in assignment.FIELDS:
            with self.assertRaises(w.Halt):
                assignment.matching(w, dict(approved, **{key: 'changed'}), approved)

    def test_local_issue_review_lists_only_matching_records(self):
        folder = self.root/'assignment-example'
        folder.mkdir()
        parent = dict(repo='example/site', issue=8, stage='review', base='a'*40, time='1')
        w.save(folder/'result.json', parent)
        revision = folder/'revision-example'
        revision.mkdir()
        w.save(revision/'result.json', dict(parent, time='2', stage='interrupted', reviewed_head='b'*40))
        with self.assertRaisesRegex(w.Halt, 'No local'):
            self.cli('review', 'example/site', '9')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.cli('review', 'example/site', '8')
        rows = json.loads(out.getvalue())
        self.assertEqual([r['input_commit'] for r in rows], ['a'*40, 'b'*40])
        self.assertIn('patch', rows[0])
        self.assertNotIn('patch', rows[1])
        self.assertFalse(self.calls)

    def decision_fixture(self):
        import hashlib
        worker = 'trial-' + '1'*12
        (self.root/worker).mkdir()
        folder = self.root/'assignment-example'
        folder.mkdir()
        css = b'body {}\n'
        (folder/'style.css').write_bytes(css)
        path = folder/'result.json'
        w.save(path, dict(repo='example/site', issue=8, worker=worker, time='1',
                          stage='review', base='a'*40, candidate=hashlib.sha256(css).hexdigest()))
        return path, ('example/site', '8', '--branch', 'agent/8-example', '--head', 'b'*40)

    def test_decision_cycle_preserves_history_and_avoids_duplicate_writes(self):
        path, args = self.decision_fixture()
        before = path.read_bytes()
        with patch('assignment.read_file', return_value=b'body {}\n'), patch.object(w, 'require', return_value='b'*40):
            self.cli('reject', '--defer', *args, '--dry-run')
            self.assertEqual(path.read_bytes(), before)
            self.cli('reject', '--defer', *args)
            parked = path.read_bytes()
            self.assertEqual(json.loads(parked)['stage'], 'deferred')
            self.cli('reject', '--defer', *args)
            self.cli('restore', *args, '--dry-run')
            self.assertEqual(path.read_bytes(), parked)
            self.cli('restore', *args)
            restored = json.loads(path.read_text())
            self.assertEqual(restored['stage'], 'review')
            self.assertEqual([d['decision'] for d in restored['decisions']], ['declined', 'restored'])
            with self.assertRaisesRegex(w.Halt, 'Only deferred'):
                self.cli('restore', *args)
        self.assertFalse(self.calls)

    def test_restore_legacy_revision_leaves_parent_intact(self):
        path, args = self.decision_fixture()
        parent = path.read_bytes()
        folder = path.parent/'revision-example'
        folder.mkdir()
        (folder/'style.css').write_bytes(b'body {}\n')
        revision = folder/'result.json'
        w.save(revision, dict(json.loads(parent), time='2', stage='deferred', decision='declined',
                              decision_time='3', saved_head='b'*40, review_branch='agent/8-example'))
        with patch('assignment.read_file', return_value=b'body {}\n'), patch.object(w, 'require', return_value='b'*40):
            with self.assertRaisesRegex(w.Halt, 'commit mismatch'):
                self.cli('restore', *args[:-1], 'c'*40)
            self.cli('restore', *args)
        self.assertEqual(path.read_bytes(), parent)
        self.assertEqual(json.loads(revision.read_text())['decisions'][0]['time'], '3')

    def test_decision_refuses_stale_or_modified_candidate(self):
        path, args = self.decision_fixture()
        before = path.read_bytes()
        with patch('assignment.read_file', return_value=b'wrong'):
            with self.assertRaisesRegex(w.Halt, 'Published file'):
                self.cli('reject', '--defer', *args)
        with patch('assignment.read_file', return_value=b'body {}\n'), patch.object(w, 'require', return_value='c'*40):
            with self.assertRaisesRegex(w.Halt, 'branch moved'):
                self.cli('reject', '--defer', *args)
        path.with_name('style.css').write_bytes(b'changed')
        with self.assertRaisesRegex(w.Halt, 'Local candidate'):
            self.cli('reject', '--defer', *args)
        self.assertEqual(path.read_bytes(), before)

    def test_deferred_review_blocks_execution_before_worker_access(self):
        import assignment
        path, _ = self.decision_fixture()
        data = dict(json.loads(path.read_text()), stage='deferred', branch='main',
                    visibility='PUBLIC', content_sha256='d'*64, brief='approved')
        w.save(path, data)
        (self.root/'approvals').mkdir()
        w.save(self.root/'approvals'/('d'*64+'.json'), data)
        with self.assertRaisesRegex(w.Halt, 'Review deferred'):
            assignment.run(w, data, False, ('agent/8-example', 'b'*40, 'feedback'))
        self.assertFalse(self.calls)
