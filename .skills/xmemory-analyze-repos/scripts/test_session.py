#!/usr/bin/env python3
"""Exercise the session's lock, atomic JSON, WebSocket framing and the whole page-to-agent loop on a real server."""
import base64
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import redirect_stderr

import session
from test_discovery import fixture

SCRIPT = str(Path(session.__file__).resolve())


def client_frame(payload, opcode=1):
    """A browser's frame: always masked."""
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    length = len(payload)
    header = bytes([0x80 | opcode]) + (bytes([0x80 | length]) if length < 126 else bytes([0x80 | 126]) + length.to_bytes(2, 'big'))
    return header + mask + masked


class Page:
    """A minimal WebSocket client standing in for the browser page."""

    def __init__(self, port, token, origin=None, team='product-team'):
        self.socket = socket.create_connection(('127.0.0.1', port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((f'GET /t/{team}/ws?token={token} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n'
                             f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n'
                             f'Origin: {origin or f"http://127.0.0.1:{port}"}\r\n\r\n').encode())
        self.stream = self.socket.makefile('rb')
        self.status = self.stream.readline().decode()
        while self.stream.readline() not in (b'\r\n', b''):
            pass
        self.accept = session.accept_key(key)

    def send(self, message):
        self.socket.sendall(client_frame(json.dumps(message).encode()))

    def receive(self, kind):
        while True:
            fin, opcode, payload = session.read_frame(self.stream, require_mask=False)
            if opcode == 1:
                message = json.loads(payload)
                if message['type'] == kind:
                    return message

    def state_where(self, predicate):
        while True:
            state = self.receive('state')['state']
            if predicate(state):
                return state

    def close(self):
        self.socket.close()


class LockTest(unittest.TestCase):
    def test_one_holder_and_stale_locks_are_broken(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'server.pid'
            lock = session.PidLock(path)
            self.assertEqual(lock.acquire(), 0)
            other = subprocess.run([sys.executable, '-c', f'import session, pathlib; print(session.PidLock(pathlib.Path({str(path)!r})).acquire())'],
                                   capture_output=True, text=True, cwd=Path(SCRIPT).parent)
            self.assertEqual(other.stdout.strip(), str(os.getpid()))
            lock.release()
            self.assertFalse(path.exists())
            dead = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True, text=True)
            path.write_text(dead.stdout.strip())
            self.assertEqual(session.PidLock(path).acquire(), 0)
            self.assertEqual(path.read_text(), str(os.getpid()))
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ['server.pid'])

    def test_json_is_replaced_whole(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            session.write_json(path, {'a': 1})
            session.write_json(path, {'a': 2})
            self.assertEqual(json.loads(path.read_text()), {'a': 2})
            self.assertEqual([p.name for p in Path(directory).iterdir()], ['session.json'])


class FrameTest(unittest.TestCase):
    def test_masked_frames_of_every_length_encoding_round_trip(self):
        for size in (0, 5, 125, 126, 70000):
            payload = os.urandom(size)
            if size < 65536:
                frame = client_frame(payload)
            else:
                mask = os.urandom(4)
                frame = bytes([0x81, 0x80 | 127]) + size.to_bytes(8, 'big') + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            self.assertEqual(session.read_frame(io.BytesIO(frame)), (True, 1, payload))
            self.assertEqual(session.read_frame(io.BytesIO(session.encode_frame(payload)), require_mask=False), (True, 1, payload))
        with self.assertRaises(ValueError):
            session.read_frame(io.BytesIO(session.encode_frame(b'unmasked')))
        self.assertIsNone(session.read_frame(io.BytesIO(b'\x81')))

    def test_sources_become_named_repositories(self):
        for written in ('org/repo', 'github.com/org/repo', 'www.github.com/Org/Repo', 'https://github.com/Org/Repo/tree/main/src',
                        'http://github.com/org/repo.git', 'git@github.com:org/repo.git', 'ssh://git@github.com/org/repo'):
            self.assertEqual(session.describe_source(written)['key'], 'github.com/org/repo', written)
        scp = session.describe_source('git@github.com:org/repo.git')
        self.assertEqual((scp['name'], scp['link'], scp['https_url'], scp['ssh_url']),
                         ('org/repo', 'https://github.com/org/repo', 'https://github.com/org/repo.git', 'git@github.com:org/repo.git'))
        self.assertEqual(session.describe_source('gitlab.example.org/group/project')['host'], 'gitlab.example.org')
        self.assertEqual(session.describe_source('~/src/repo')['path'], str(Path.home() / 'src' / 'repo'))
        for wrong in ('repo', 'org/re po', './relative', '../relative'):
            with self.assertRaises(ValueError):
                session.describe_source(wrong)

    def test_local_sources_must_be_clonable_repositories_and_name_their_default_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            upstream = make_repository(Path(directory) / 'upstream', branch='trunk')
            checkout = Path(directory) / 'checkout'
            subprocess.run(['git', 'clone', '-q', str(upstream), str(checkout)], check=True)
            subprocess.run(['git', '-C', str(checkout), 'switch', '-qc', 'feature'], check=True)
            (checkout / 'src').mkdir()
            found = session.inspect_source(session.describe_source(str(checkout / 'src')), False)
            # The repository's top, and its origin's default branch rather than the branch checked out.
            self.assertEqual((found['path'], found['default_branch'], found['clone_url']), (str(checkout.resolve()), 'trunk', str(checkout.resolve())))
            self.assertEqual(session.inspect_source(session.describe_source(str(upstream)), False)['default_branch'], 'trunk')
            plain = Path(directory) / 'plain'
            plain.mkdir()
            for wrong, reason in ((plain, 'not a git repository'), (Path(directory) / 'missing', 'no such directory')):
                with self.assertRaisesRegex(ValueError, reason):
                    session.inspect_source(session.describe_source(str(wrong)), False)

    def test_remote_sources_try_ssh_first_only_when_ssh_works(self):
        tried = []
        def remote_head(location):
            tried.append(location)
            return location.startswith('https'), 'main', 'Permission denied (publickey)'
        original, session.remote_head = session.remote_head, remote_head
        try:
            found = session.inspect_source(session.describe_source('org/repo'), True)
            self.assertEqual(tried, ['git@github.com:org/repo.git', 'https://github.com/org/repo.git'])
            self.assertEqual((found['clone_url'], found['default_branch']), ('https://github.com/org/repo.git', 'main'))
            tried.clear()
            session.inspect_source(session.describe_source('org/repo'), False)
            self.assertEqual(tried, ['https://github.com/org/repo.git'])
        finally:
            session.remote_head = original


def make_repository(path, branch='main', github=None):
    path.mkdir(parents=True)
    run = lambda *args: subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True)
    run('init', '-q', '-b', branch)
    run('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'Initial')
    if github:
        # A checkout of a GitHub repository, as if cloned from it: origin and its default branch, nothing fetched.
        run('remote', 'add', 'origin', f'https://github.com/{github}.git')
        run('update-ref', f'refs/remotes/origin/{branch}', 'HEAD')
        run('symbolic-ref', 'refs/remotes/origin/HEAD', f'refs/remotes/origin/{branch}')
    return path


class RecoveryTest(unittest.TestCase):
    def test_counted_progress_closes_and_finish_rejects_open_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            state = session.Session(session.Paths(directory).team('team'))
            with state.cond:
                state.add([{'key': 'repo', 'name': 'repo'}], 'page')
            state.progress('repo', 'tree', 'running', 1, 3, 'Read docs')
            with self.assertRaises(session.Conflict):
                state.finish('repo', 'analyzed', None, '')
            with self.assertRaises(session.Conflict):
                state.progress('repo', 'tree', 'done', 2, 3, '')
            state.progress('repo', 'tree', 'done', None, None, 'Mapped source')
            entry = state.repository('repo')['steps']['tree']
            self.assertEqual((entry['done'], entry['total']), (3, 3))
            self.assertIn('(3/3): Complete', state.state['events'][-1]['message'])
            with self.assertRaisesRegex(session.Conflict, 'not reported yet: access, snapshots'):
                state.finish('repo', 'analyzed', None, '')
            for step in session.STEP_NAMES:
                if step != 'tree':
                    state.progress('repo', step, 'skipped' if step == 'submodules' else 'done', None, None, '')
            state.finish('repo', 'analyzed', None, '')
            with self.assertRaisesRegex(session.Conflict, 'already finished'):
                state.progress('repo', 'stats', 'done', None, None, '')

    def test_interrupted_commands_survive_restart_and_are_acknowledged(self):
        for kind in ('finalize', 'step2', 'finish'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                paths = session.Paths(directory)
                first = session.Hub(paths).session('team', create=True)
                with first.cond:
                    first.state['commands'].append({'type': kind, 'handoff': 'original'})
                    first.save()
                self.assertEqual(first.hub.wait(0.1)['type'], kind)
                # A restarted server hands the unacknowledged command out again.
                restarted = session.Hub(paths)
                task = restarted.wait(0.1)
                self.assertEqual((task['type'], task['team'], task['resumed'], task['handoff']), (kind, 'team', True, 'original'))
                self.assertEqual(restarted.wait(0.1, release='team')['type'], 'idle')
                self.assertEqual(session.Hub(paths).wait(0.1)['type'], 'idle')

    def test_changed_proposals_do_not_restore_old_answers(self):
        import copy
        from render_report import same_questions
        original = fixture()['interview']
        changed = copy.deepcopy(original)
        changed['questions'][0]['memory_preview'] = ['Changed proposal']
        self.assertFalse(same_questions(original, changed))
        changed = copy.deepcopy(original)
        changed['questions'][0]['answer'] = 'Keep'
        self.assertTrue(same_questions(original, changed))

    def test_missing_origin_head_is_resolved_without_using_feature_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            upstream = make_repository(Path(directory) / 'upstream', branch='trunk')
            checkout = Path(directory) / 'checkout'
            subprocess.run(['git', 'clone', '-q', str(upstream), str(checkout)], check=True)
            subprocess.run(['git', '-C', str(checkout), 'switch', '-qc', 'feature'], check=True)
            subprocess.run(['git', '-C', str(checkout), 'symbolic-ref', '--delete', 'refs/remotes/origin/HEAD'], check=True)
            found = session.inspect_source(session.describe_source(str(checkout)), False)
            self.assertEqual(found['default_branch'], 'trunk')


class SessionTest(unittest.TestCase):
    TEAM = 'product-team'

    def run_session(self, *args, timeout=60, team=TEAM):
        prefix = ['--team', team] if team else []
        result = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, *prefix, *args], capture_output=True, text=True, timeout=timeout)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def report_steps(self, repository, *prefix, team=TEAM, skip=()):
        """Report every step not named in skip as done, as an agent does before finish."""
        for step in session.STEP_NAMES:
            if step not in skip:
                self.run_session(*prefix, 'progress', repository, step, '--status', 'done', team=team)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        self.repository = str(make_repository(Path(self.workspace) / 'product', github='acme/product').resolve())
        self.paths = session.Paths(self.workspace)
        self.team = self.paths.team(self.TEAM)
        github = Path(self.workspace) / 'fake-github'
        github.mkdir()
        self.github_signin = github / 'signed-in'
        self.github_signin.touch()
        gh = github / 'gh'
        gh.write_text('#!/bin/sh\n'
                      'if [ "$1" = --version ]; then echo "gh version fixture"; exit 0; fi\n'
                      'test -f "$FAKE_GITHUB_SIGNIN" && echo fixture\n')
        ssh = github / 'ssh'
        ssh.write_text('#!/bin/sh\necho "Permission denied (publickey)." >&2\nexit 255\n')
        for command in (gh, ssh):
            command.chmod(0o755)
        self.saved_env = {k: os.environ.get(k) for k in ('GH_HOST', 'PATH', 'FAKE_GITHUB_SIGNIN')}
        os.environ.update(GH_HOST='github.com', PATH=str(github) + os.pathsep + os.environ['PATH'],
                          FAKE_GITHUB_SIGNIN=str(self.github_signin))

    def tearDown(self):
        subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, 'stop'], capture_output=True)
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.directory.cleanup()

    def test_page_and_agent_drive_one_run_from_onboarding_to_step_2(self):
        # The way SKILL.md starts it: start.sh from the workspace, every argument (the team included) after `start`.
        result = subprocess.run(['sh', str(Path(SCRIPT).with_name('start.sh')), '--no-open', '--invocation-prefix', 'slash',
                                 '--team', 'Product Team', self.repository], cwd=self.workspace, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        started = json.loads(result.stdout)
        self.assertFalse(started['reused_running_server'])
        self.assertEqual((started['team'], started['team_name']), (self.TEAM, 'Product Team'))
        self.assertTrue(started['run_path'].startswith('output/step/xmemory-analyze-repos/product-team/'))
        self.assertTrue(started['scratch_path'].startswith('tmp/xmemory-analyze-repos/teams/product-team/'))
        self.assertEqual(started['added'], ['acme-product'])
        info = json.loads(self.paths.server.read_text())
        port, token = info['port'], info['token']
        again = json.loads(self.run_session('start', '--no-open', self.repository))
        self.assertTrue(again['reused_running_server'])
        self.assertEqual(again['added'], [])

        refused = Page(port, token, origin='http://example.invalid')
        self.assertIn('403', refused.status)
        refused.close()
        page = Page(port, token)
        self.assertIn('101', page.status)
        self.assertEqual(page.receive('state')['state']['repositories'][0]['status'], 'queued')

        task = json.loads(self.run_session('wait', '--timeout', '5'))
        self.assertEqual((task['type'], task['repository']['id'], task['resumed']), ('analyze', 'acme-product', False))
        self.assertEqual(task['run_path'], started['run_path'])
        self.run_session('progress', 'acme-product', 'snapshots', '--done', '3', '--total', '12', '--message', 'Read the first three')
        state = page.state_where(lambda s: 'snapshots' in s['repositories'][0]['steps'])
        self.assertEqual(state['repositories'][0]['steps']['snapshots']['done'], 3)
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '5'))['resumed'], True)
        page.send({'type': 'next'})
        self.assertIn('every repository is analyzed', page.receive('error')['message'])
        self.run_session('progress', 'acme-product', 'snapshots', '--status', 'done')
        # Finishing before every step is reported would offer the interview while the analysis is still being written.
        refused = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM, 'finish', 'acme-product'],
                                 capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('not reported yet: access, tree, history', refused.stderr)
        self.report_steps('acme-product', skip=('snapshots',))
        self.run_session('finish', 'acme-product', '--revision', 'abc123')
        late = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM, 'progress', 'acme-product', 'stats'],
                              capture_output=True, text=True)
        self.assertIn('already finished', late.stderr)
        page.state_where(lambda s: s['next_ready'])

        page.send({'type': 'next'})
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '5'))['type'], 'finalize')
        # While the maintainer waits, the page shows each step of preparing the interview.
        self.run_session('prepare', 'themes', '--message', 'Two themes so far')
        state = page.state_where(lambda s: 'themes' in (s.get('preparing') or {}).get('steps', {}))
        self.assertEqual(state['preparing']['steps']['themes']['message'], 'Two themes so far')
        self.assertIn('render', [step['name'] for step in state['prepare_steps']])
        run = Path(self.workspace) / started['run_path']
        run.mkdir(parents=True)
        (run / 'discovery.json').write_text('{}')
        broken = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM, 'report'],
                                capture_output=True, text=True)
        self.assertNotEqual(broken.returncode, 0)
        state = page.state_where(lambda s: (s['preparing']['steps'].get('render') or {}).get('status') == 'failed')
        self.assertEqual(state['phase'], 'finalizing')
        (run / 'discovery.json').write_text(json.dumps(fixture()))
        report = json.loads(self.run_session('report'))
        self.assertEqual(report['report'], started['run_path'] + '/report.html')
        saved = (run / 'report.html').read_text()
        self.assertIn('"mode": "static"', saved)
        self.assertNotIn(token, saved)
        state = page.state_where(lambda s: s['phase'] == 'report')
        self.assertEqual((state['preparing']['steps']['render']['status'], state['preparing']['steps']['render']['attempts']), ('done', 2))
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/t/{self.TEAM}/report') as response:
            served = response.read().decode()
        self.assertIn('id="live-session"', served)
        self.assertIn(token, served)

        decided = fixture()['interview']
        decided['questions'][0].update(memory_decisions={'m': 'skip'}, memory_decision='disagree', answer='Disagree', status='answered')
        page.send({'type': 'interview', 'interview': decided, 'touched': {'q': ['m']}, 'invocation_prefix': 'slash', 'handoff': '/xmemory-prepare-memory\nteam: product-team\nrun: x'})
        page.state_where(lambda s: s['saved'] is not None)
        stored = json.loads(self.team.session.read_text())
        self.assertEqual(stored['saved']['interview']['questions'][0]['memory_decisions'], {'m': 'skip'})
        self.assertIn('team: product-team\nteam_name: &quot;Product Team&quot;', served)
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/t/{self.TEAM}/report') as response:
            self.assertIn('"memory_decisions": {"m": "skip"}', response.read().decode())
        # Step 1 needs no xmemcli: the page hands step 2 to the agent, which checks xmemcli itself.
        self.assertIn('id="run-step2"', served)
        self.assertNotIn('xmemory-origin', served)
        page.send({'type': 'step2', 'handoff': '/xmemory-prepare-memory\nteam: product-team\nrun: x'})
        task = json.loads(self.run_session('wait', '--timeout', '5'))
        self.assertEqual((task['type'], task['handoff']), ('step2', '/xmemory-prepare-memory\nteam: product-team\nrun: x'))
        self.assertEqual(task['run_id'], started['run_id'])
        page.close()

        # A rerun picks the same session up from its JSON.
        self.run_session('stop')
        self.assertFalse(self.paths.lock.exists())
        resumed = json.loads(self.run_session('start', '--no-open'))
        self.assertEqual((resumed['run_id'], resumed['repositories'][0]['status']), (started['run_id'], 'analyzed'))

        info = json.loads(self.paths.server.read_text())
        page = Page(info['port'], info['token'])
        page.send({'type': 'reset'})
        fresh = page.state_where(lambda s: s['run_id'] != started['run_id'])
        self.assertEqual(fresh['repositories'], [])
        self.assertTrue((self.team.archive / (started['run_id'] + '.json')).exists())
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '5'))['type'], 'reset')
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '1'))['type'], 'idle')
        page.close()

    def test_a_server_running_older_code_is_replaced_and_keeps_the_session(self):
        first = json.loads(self.run_session('start', '--no-open', self.repository))
        info = json.loads(self.paths.server.read_text())
        session.write_json(self.paths.server, {**info, 'code': 'older'})
        second = json.loads(self.run_session('start', '--no-open'))
        self.assertFalse(second['reused_running_server'])
        self.assertFalse(session.alive(info['pid']) and session.lock_holder(self.paths.lock) == info['pid'])
        self.assertEqual((second['run_id'], [r['id'] for r in second['repositories']]), (first['run_id'], ['acme-product']))
        self.assertEqual(json.loads(self.paths.server.read_text())['code'], session.code_version())

    def test_reset_stops_research_and_rejects_updates_to_a_reused_repository_id(self):
        started = json.loads(self.run_session('start', '--no-open', self.repository))
        old_run = started['run_id']
        task = json.loads(self.run_session('wait', '--timeout', '1'))
        info = json.loads(self.paths.server.read_text())
        page = Page(info['port'], info['token'])
        page.receive('state')
        ready = Path(self.workspace) / 'research-ready'
        code = '''import pathlib, signal, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
def stop(*args):
    child.wait(timeout=3)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
'''
        command = [sys.executable, '-c', code, str(ready)]
        worker = subprocess.Popen([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM,
                                   '--run-id', old_run, 'research', '--', *command],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists(), 'research command did not start')
            reset_at = time.monotonic()
            page.send({'type': 'reset'})
            fresh = page.state_where(lambda s: s['run_id'] != old_run)
            _, error = worker.communicate(timeout=12)
            self.assertEqual(worker.returncode, 3, error)
            self.assertIn('stopping research', error)
            self.assertLess(time.monotonic() - reset_at, 12)
            self.assertFalse(session.alive(int(ready.read_text())), 'research child leaked after reset')

            page.send({'type': 'add', 'sources': [self.repository]})
            page.state_where(lambda s: len(s['repositories']) == 1)
            new_state = json.loads(self.team.session.read_text())
            self.assertEqual(new_state['repositories'][0]['id'], task['repository']['id'])
            for arguments in [('checkpoint',), ('progress', 'acme-product', 'tree'),
                              ('finish', 'acme-product'), ('note', 'stale'), ('report',), ('stop',)]:
                result = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM,
                                         '--run-id', old_run, *arguments], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0, arguments)
                self.assertIn('cancelled', result.stderr, arguments)
                self.assertEqual(json.loads(self.team.session.read_text()), new_state)
            self.assertEqual(json.loads(self.run_session('--run-id', fresh['run_id'], 'checkpoint'))['type'], 'continue')
            self.assertEqual(json.loads(self.run_session('wait', '--timeout', '1'))['type'], 'reset')
            self.assertEqual(json.loads(self.run_session('wait', '--timeout', '1'))['run_id'], fresh['run_id'])

            # An already-cancelled command never starts, and a normal command keeps its exit status.
            ready.unlink()
            result = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM,
                                     '--run-id', old_run, 'research', '--', *command], capture_output=True)
            self.assertEqual(result.returncode, 3)
            self.assertFalse(ready.exists())
            result = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM,
                                     '--run-id', fresh['run_id'], 'research', '--', sys.executable, '-c', 'raise SystemExit(7)'])
            self.assertEqual(result.returncode, 7)
            self.assertTrue((self.team.archive / (old_run + '.json')).exists())
        finally:
            if worker.poll() is None:
                # Trigger cancellation even when an assertion failed before the page reset.
                page.send({'type': 'reset'})
                worker.communicate(timeout=12)
            page.close()

    def test_start_without_a_team_opens_the_team_picker(self):
        self.assertFalse((Path(self.workspace) / 'tmp').exists())
        result = subprocess.run(['sh', str(Path(SCRIPT).with_name('start.sh')), '--no-open'],
                                cwd=self.workspace, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        started = json.loads(result.stdout)
        self.assertEqual((started['team'], started['teams']), (None, []))
        self.assertFalse(self.paths.teams.exists())
        self.assertTrue(self.paths.lock.exists())
        self.assertTrue(self.paths.server.exists())
        with urllib.request.urlopen(started['url']) as response:
            self.assertIn('id="team-name"', response.read().decode())
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '1', team=None)), {'type': 'idle', 'team': None})

    def test_a_source_free_restart_refreshes_saved_hosts_and_keeps_the_queue(self):
        started = json.loads(self.run_session('start', '--no-open', self.repository))
        self.assertTrue(started['access']['ok'])
        self.assertEqual(started['repositories'][0]['status'], 'queued')
        resumed = json.loads(self.run_session('start', '--no-open'))
        self.assertTrue(resumed['access']['ok'])
        self.assertEqual(resumed['access']['host'], 'github.com')
        self.assertIn('gh', resumed['access']['via'])
        saved = json.loads(self.team.session.read_text())
        self.assertEqual(saved['tools']['hosts']['github.com']['gh']['status'], 'authenticated')
        self.assertEqual(saved['repositories'][0]['status'], 'queued')
        self.assertEqual(json.loads(self.run_session('wait', '--timeout', '5'))['type'], 'analyze')

    def test_a_signed_out_submission_keeps_the_host_so_the_page_can_recheck(self):
        started = json.loads(self.run_session('start', '--no-open'))
        self.assertTrue(started['access']['ok'])
        self.assertIsNone(started['access']['host'])
        self.github_signin.unlink()
        info = json.loads(self.paths.server.read_text())
        page = Page(info['port'], info['token'])
        page.socket.settimeout(15)
        try:
            page.send({'type': 'add', 'sources': [self.repository]})
            found_state = found_error = None
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and (found_state is None or found_error is None):
                _fin, opcode, payload = session.read_frame(page.stream, require_mask=False)
                if opcode != 1:
                    continue
                message = json.loads(payload)
                if message['type'] == 'error':
                    found_error = message
                elif message['type'] == 'state' and not message['state']['access']['ok']:
                    hosts = (message['state'].get('tools') or {}).get('hosts') or {}
                    if hosts.get('github.com') and message['state']['repositories'] == []:
                        found_state = message['state']
            self.assertIsNotNone(found_error)
            self.assertIn('Neither gh nor ssh', found_error['message'])
            self.assertEqual(found_state['repositories'], [])
            self.assertEqual(found_state['tools']['hosts']['github.com']['gh']['status'], 'unauthenticated')
            self.assertFalse(found_state['access']['ok'])
            self.github_signin.touch()
            opened = None
            deadline = time.monotonic() + 10
            page.send({'type': 'access-check'})
            while time.monotonic() < deadline and opened is None:
                _fin, opcode, payload = session.read_frame(page.stream, require_mask=False)
                if opcode != 1:
                    continue
                message = json.loads(payload)
                if message.get('type') == 'state' and message['state']['access']['ok'] and not message['state']['access']['checking']:
                    opened = message['state']
                elif time.monotonic() + 8 < deadline and message.get('type') == 'state' and not message['state']['access']['checking']:
                    page.send({'type': 'access-check'})
            self.assertIsNotNone(opened)
            page.send({'type': 'add', 'sources': [self.repository]})
            queued = page.state_where(lambda state: len(state['repositories']) == 1)
            self.assertEqual(queued['repositories'][0]['status'], 'queued')
        finally:
            page.close()
        refused = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, 'start', '--no-open', self.repository],
                                 capture_output=True, text=True)
        self.assertEqual(refused.returncode, 2)
        self.assertIn('--team', refused.stderr)

    def test_one_agent_serves_every_team_in_turn_and_a_second_one_works_in_parallel(self):
        json.loads(self.run_session('start', '--no-open', team=None))
        info = json.loads(self.paths.server.read_text())
        port, token = info['port'], info['token']
        second_repository = str(make_repository(Path(self.workspace) / 'billing', github='acme/billing').resolve())

        def post(route, body):
            request = urllib.request.Request(f'http://127.0.0.1:{port}{route}', data=json.dumps(body).encode(), method='POST',
                                             headers={'Content-Type': 'application/json', 'X-Session-Token': token})
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())

        def wait(team=None, timeout='5'):
            return json.loads(self.run_session('wait', '--timeout', timeout, team=team))

        self.assertEqual(post('/api/teams', {'name': 'Payments Platform'}), {'team': 'payments-platform', 'url': '/t/payments-platform/'})
        # SECURITY-REVIEW: a rebound Host, a foreign Origin or a body that is not JSON is refused, token or not.
        def refused(route, method='GET', headers=(), body=None):
            request = urllib.request.Request(f'http://127.0.0.1:{port}{route}', data=body, method=method,
                                             headers={'X-Session-Token': token, **dict(headers)})
            with self.assertRaises(urllib.error.HTTPError, msg=(route, headers)) as caught:
                urllib.request.urlopen(request)
            return caught.exception.code
        rebound = {'Host': f'evil.example:{port}'}
        for route in ('/api/health', '/', '/t/payments-platform/', '/api/teams'):
            self.assertEqual(refused(route, headers=rebound), 403)
        body = json.dumps({'name': 'Elsewhere'}).encode()
        for headers in ({'Content-Type': 'application/json', **rebound, 'Origin': f'http://evil.example:{port}'},
                        {'Content-Type': 'application/json', 'Origin': 'https://elsewhere.example'},
                        {'Content-Type': 'text/plain; x=application/json', 'Origin': f'http://127.0.0.1:{port}'}):
            self.assertEqual(refused('/api/teams', 'POST', headers, body), 403)
        # Origin, media type and token are valid, so only the Host check can refuse this one.
        self.assertEqual(refused('/api/teams', 'POST', {
            'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}', **rebound}, body), 403)
        listed = urllib.request.Request(f'http://127.0.0.1:{port}/api/teams', headers={'X-Session-Token': token})
        with urllib.request.urlopen(listed) as response:
            names = [team['name'] for team in json.loads(response.read())['teams']]
        self.assertIn('Payments Platform', names)
        self.assertNotIn('Elsewhere', names)
        self.assertEqual(refused('/api/teams', 'POST', {'Content-Type': 'application/json', 'X-Session-Token': 'wrong'}, body), 403)
        page_post = urllib.request.Request(f'http://127.0.0.1:{port}/api/teams', data=json.dumps({'name': 'Payments Platform'}).encode(),
                                           method='POST', headers={'Content-Type': 'application/json; charset=utf-8', 'X-Session-Token': token,
                                                                   'Origin': f'http://localhost:{port}'})
        with urllib.request.urlopen(page_post) as response:
            self.assertEqual(json.loads(response.read())['team'], 'payments-platform')
        # A repository typed where the team's name goes is refused; the team is named, its repositories added on its page.
        for repository in ('https://github.com/acme/brewlog', 'acme/brewlog', 'git@github.com:acme/brewlog.git', 'github.example.test/acme/brewlog', '~/src/brewlog'):
            with self.assertRaises(urllib.error.HTTPError, msg=repository) as refused:
                post('/api/teams', {'name': repository})
            self.assertIn('looks like a repository', json.loads(refused.exception.read())['error'])
        self.assertFalse(any(session.looks_like_repository(n) for n in ('R&D / Infra', 'Payments Platform', 'search', 'Core: Web/API team')))
        post('/api/teams', {'name': 'search'})
        payments, search = Page(port, token, team='payments-platform'), Page(port, token, team='search')
        state = payments.receive('state')['state']
        self.assertEqual((state['has_work'], state['agents']['running']), (False, False))
        payments.send({'type': 'add', 'sources': [self.repository, second_repository]})
        state = payments.state_where(lambda s: len(s['repositories']) == 2)
        # Queued with no agent running: the page says so, and nothing is lost.
        self.assertEqual((state['has_work'], state['agent_working'], state['agents']['running']), (True, False, False))
        search.send({'type': 'add', 'sources': [self.repository]})
        search.state_where(lambda s: len(s['repositories']) == 1)

        # One agent: payments first, then search, then payments again; teams take turns.
        first = wait()
        self.assertEqual((first['type'], first['team'], first['repository']['id']), ('analyze', 'payments-platform', 'acme-product'))
        state = search.state_where(lambda s: s['agents']['working_on'])
        self.assertEqual(([t['team'] for t in state['agents']['working_on']], state['has_work'], state['agent_working']),
                         (['payments-platform'], True, False))
        self.report_steps('acme-product', '--run-id', first['run_id'], team='payments-platform')
        self.run_session('--run-id', first['run_id'], 'finish', 'acme-product', team='payments-platform')
        turn = wait(team='payments-platform')
        self.assertEqual((turn['team'], turn['repository']['id']), ('search', 'acme-product'))
        # A second agent meanwhile takes the team the first one is not holding.
        other = wait()
        self.assertEqual((other['team'], other['repository']['id'], other['resumed']), ('payments-platform', 'acme-billing', False))
        self.assertEqual(wait(timeout='1')['type'], 'idle')
        # A run id that is not the team's current run is refused.
        refused = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', 'payments-platform',
                                  '--run-id', other['run_id'] + 'x', 'progress', 'acme-billing', 'tree'], capture_output=True, text=True)
        self.assertIn('cancelled', refused.stderr)

        search_run = turn['run_id']
        search.send({'type': 'reset'})
        search.state_where(lambda s: s['run_id'] != search_run)
        self.assertEqual(json.loads(self.paths.team('payments-platform').session.read_text())['repositories'][1]['status'], 'analyzing')
        listing = json.loads(self.run_session('teams', team=None))
        self.assertEqual(sorted(t['team'] for t in listing['teams']), ['payments-platform', 'search'])
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health?team=search') as response:
            self.assertNotEqual(json.loads(response.read())['run_id'], search_run)
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/t/search/') as response:
            self.assertIn('id="agent-status"', response.read().decode())

        # Releasing a team keeps the server while another still has work; the last one stops it.
        self.assertIn('keeps running for Payments Platform', self.run_session('stop', team='search'))
        self.assertTrue(session.alive(info['pid']))
        payments.close()
        search.close()
        self.run_session('stop', team=None)

    def test_agent_commands_without_a_server_say_how_to_start(self):
        result = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, 'wait'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('run the start command first', result.stderr)

    def test_page_rechecks_access_without_restarting_the_session(self):
        self.github_signin.unlink()
        started = subprocess.run([sys.executable, SCRIPT, '--workspace', self.workspace, '--team', self.TEAM,
                                  'start', '--no-open', self.repository], capture_output=True, text=True, timeout=60)
        self.assertEqual(started.returncode, session.EXIT_NO_ACCESS, started.stderr)
        self.assertEqual(json.loads(started.stdout)['repositories'], [])
        info = json.loads(self.paths.server.read_text())
        page = Page(info['port'], info['token'])
        try:
            state = page.state_where(lambda state: not state['access']['checking'])
            self.assertFalse(state['access']['ok'])
            self.github_signin.touch()
            page.send({'type': 'access-check'})
            page.state_where(lambda state: state['access']['ok'])
            page.send({'type': 'add', 'sources': [self.repository]})
            page.state_where(lambda state: len(state['repositories']) == 1)
            self.assertEqual(json.loads(self.run_session('wait', '--timeout', '5'))['type'], 'analyze')
        finally:
            page.close()


class AccessTest(unittest.TestCase):
    """A repository is only taken when gh or ssh is signed in to its own GitHub host, whatever that host is."""

    TOOLS = {'github_host': 'github.com', 'hosts': {'github.com': {
             'gh': {'status': 'authenticated', 'login': 'ada'},
             'ssh': {'status': 'unauthenticated', 'detail': 'no key'}}}}

    def test_a_github_url_keeps_its_host_port_and_ssh_alias(self):
        found = session.describe_source('https://github.example.test:8443/Org/Repo/tree/main')
        self.assertEqual((found['host'], found['name'], found['key'], found['https_url'], found['ssh_url']),
                         ('github.example.test', 'Org/Repo', 'github.example.test/org/repo',
                          'https://github.example.test:8443/Org/Repo.git', 'git@github.example.test:Org/Repo.git'))
        found = session.describe_source('ssh://git@github.example.test:2222/org/repo.git')
        self.assertEqual(found['ssh_url'], 'ssh://git@github.example.test:2222/org/repo.git')
        self.assertEqual(found['ssh'], {'user': 'git', 'port': 2222, 'host': 'github.example.test'})
        original = session.ssh_hostname
        session.ssh_hostname = lambda alias: 'github.example.test'
        try:
            found = session.describe_source('git@ghe:org/repo.git')
        finally:
            session.ssh_hostname = original
        self.assertEqual((found['host'], found['ssh_url'], found['link']),
                         ('github.example.test', 'git@ghe:org/repo.git', 'https://github.example.test/org/repo'))

    def test_nothing_is_queued_or_handed_out_without_access_and_a_recheck_opens_it(self):
        refused = {'github_host': 'github.com', 'hosts': {'github.com': {'gh': {'status': 'unauthenticated', 'detail': 'Run `gh auth login`'},
                   'ssh': {'status': 'missing', 'detail': 'ssh is not installed'}}}}
        self.assertFalse(session.access(refused)['ok'])
        resolved, problems, _fresh = session.resolve_sources(['org/repo', 'https://github.example.test/org/repo'], refused)
        self.assertEqual(resolved, [])
        self.assertIn('gh auth login', problems[0])
        with tempfile.TemporaryDirectory() as directory:
            hub = session.Hub(session.Paths(directory))
            team = hub.session('team', 'Team', create=True)
            with team.cond:
                team.state['tools'] = json.loads(json.dumps(refused))
                team.add([{'key': 'repo', 'name': 'org/repo', 'host': 'github.com'}], 'page')
                team.save()
            self.assertEqual(hub.wait(0.1)['type'], 'idle')
            with team.cond:
                team.state['tools']['hosts']['github.com']['gh'] = {'status': 'authenticated', 'login': 'ada'}
                team.save()
            self.assertEqual(hub.wait(0.1)['type'], 'analyze')
        # The host is authenticated separately from github.com.
        calls = []
        original = session.github_gh, session.github_ssh
        session.github_gh = lambda host: calls.append(('gh', host)) or {'status': 'authenticated', 'login': 'ada'}
        session.github_ssh = lambda host, user='git', port=None: calls.append(('ssh', host, port)) or {'status': 'unauthenticated'}
        original_head = session.remote_head
        session.remote_head = lambda location: (True, 'main', '')
        try:
            resolved, problems, _fresh = session.resolve_sources(['https://github.example.test/org/repo'], self.TOOLS)
        finally:
            session.github_gh, session.github_ssh, session.remote_head = *original, original_head
        self.assertEqual(problems, [])
        self.assertEqual(calls, [('gh', 'github.example.test'), ('ssh', 'github.example.test', None)])
        self.assertEqual(resolved[0]['clone_url'], 'https://github.example.test/org/repo.git')
        self.assertEqual(resolved[0]['access']['gh']['login'], 'ada')
    def test_nothing_is_checked_before_a_repository_names_its_host(self):
        """Only gh --version runs until a repository is named; then only that repository's host is checked."""
        calls = []
        original = session.github_gh, session.github_ssh
        session.github_gh = lambda host: calls.append(('gh', host)) or {'status': 'authenticated', 'login': 'ada'}
        session.github_ssh = lambda host, user='git', port=None: calls.append(('ssh', host)) or {'status': 'unreachable'}
        try:
            tools = session.tool_report()
            self.assertEqual(calls, [])
            self.assertEqual(tools['hosts'], {})
            self.assertIn(tools['gh']['status'], ('ok', 'missing'))
            self.assertTrue(session.access(tools)['ok'])
            tools = session.tool_report({'github.example.test'})
            self.assertEqual(calls, [('gh', 'github.example.test'), ('ssh', 'github.example.test')])
            self.assertEqual(list(tools['hosts']), ['github.example.test'])
        finally:
            session.github_gh, session.github_ssh = original
        # A team's repository on a host nobody checked yet keeps it closed until the check says who signs in there.
        repositories = [{'host': 'github.example.test'}]
        self.assertFalse(session.access({'hosts': {}}, repositories=repositories)['ok'])
        self.assertIn('--hostname github.example.test', ' '.join(session.access({'hosts': {}}, repositories=repositories)['fix']))
        self.assertTrue(session.access(tools, repositories=repositories)['ok'])

    def test_a_local_checkout_without_git_prints_the_install_instructions(self):
        original_which, original_git = session.shutil.which, session.git

        def which(name, *args, **kwargs):
            if name == 'git':
                return None
            return original_which(name, *args, **kwargs)

        def boom(*args, **kwargs):
            raise FileNotFoundError(2, 'git')

        session.shutil.which, session.git = which, boom
        err = io.StringIO()
        try:
            with redirect_stderr(err):
                code = session.command_start(None, type('A', (), {
                    'sources': ['/tmp/not-a-real-checkout-xyz'], 'team': 'Payments', 'no_open': True,
                    'invocation_prefix': 'dollar'})())
        finally:
            session.shutil.which, session.git = original_which, original_git
        self.assertEqual(code, 2)
        self.assertIn('Git is required and was not found.', err.getvalue())
        self.assertIn('https://git-scm.com/downloads', err.getvalue())

    def test_a_checkout_stands_for_its_github_origin_and_is_refused_without_one(self):
        signed = {'github_host': 'github.com', 'hosts': {'github.com': {'gh': {'status': 'authenticated', 'login': 'ada'}, 'ssh': {'status': 'unauthenticated'}}}}
        with tempfile.TemporaryDirectory() as directory:
            checkout = make_repository(Path(directory) / 'checkout', github='acme/product').resolve()
            resolved, problems, _fresh = session.resolve_sources([str(checkout)], signed)
            self.assertEqual(problems, [])
            found = resolved[0]
            self.assertEqual((found['kind'], found['path'], found['clone_url'], found['default_branch']), ('path', str(checkout), str(checkout), 'main'))
            # Named, linked and keyed as the GitHub repository, so adding it by URL too does not queue it twice.
            self.assertEqual((found['name'], found['host'], found['key'], found['link']),
                             ('acme/product', 'github.com', 'github.com/acme/product', 'https://github.com/acme/product'))
            self.assertEqual(found['access']['gh']['login'], 'ada')
            unsigned = {'github_host': 'github.com', 'hosts': {'github.com': {'gh': {'status': 'unauthenticated'}, 'ssh': {'status': 'unauthenticated'}}}}
            self.assertIn('Neither gh nor ssh', session.resolve_sources([str(checkout)], unsigned)[1][0])
            local = make_repository(Path(directory) / 'local').resolve()
            elsewhere = make_repository(Path(directory) / 'elsewhere').resolve()
            subprocess.run(['git', '-C', str(elsewhere), 'remote', 'add', 'origin', str(local)], check=True)
            for wrong, reason in ((local, 'it has no origin'), (elsewhere, 'is not a GitHub repository')):
                resolved, problems, _fresh = session.resolve_sources([str(wrong)], signed)
                self.assertEqual(resolved, [])
                self.assertIn(reason, problems[0])
                self.assertIn('pull requests and reviews', problems[0])

    def test_a_checkout_on_a_custom_ssh_port_is_queued_from_that_endpoint(self):
        calls = []

        def gh(host):
            calls.append(('gh', host))
            return {'status': 'unauthenticated', 'detail': 'no gh'}

        def ssh(host, user='git', port=None):
            calls.append(('ssh', host, user, port))
            if (host, port) == ('ghe.example.test', 2222):
                return {'status': 'authenticated', 'login': 'ada'}
            return {'status': 'unauthenticated', 'detail': 'port 22'}

        original = session.github_gh, session.github_ssh
        session.github_gh, session.github_ssh = gh, ssh
        try:
            with tempfile.TemporaryDirectory() as directory:
                checkout = make_repository(Path(directory) / 'checkout').resolve()
                run = lambda *args: subprocess.run(['git', '-C', str(checkout), *args], check=True, capture_output=True)
                run('remote', 'add', 'origin', 'ssh://git@ghe.example.test:2222/org/repo.git')
                run('update-ref', 'refs/remotes/origin/main', 'HEAD')
                run('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')
                target = session.source_target(str(checkout))
                self.assertEqual(target['ssh'], {'user': 'git', 'port': 2222, 'host': 'ghe.example.test'})
                calls.clear()
                tools = session.tool_report([target])
                self.assertIn(('ssh', 'ghe.example.test', 'git', 2222), calls)
                self.assertEqual(tools['hosts']['ghe.example.test']['ssh']['status'], 'authenticated')
                generic = {'github_host': 'github.com', 'hosts': {'ghe.example.test': {
                    'gh': {'status': 'unauthenticated', 'detail': 'no gh'},
                    'ssh': {'status': 'unauthenticated', 'detail': 'port 22'}}}}
                calls.clear()
                resolved, problems, fresh = session.resolve_sources([str(checkout)], generic)
                self.assertEqual(problems, [])
                self.assertEqual(resolved[0]['name'], 'org/repo')
                self.assertIn(('ssh', 'ghe.example.test', 'git', 2222), calls)
                self.assertEqual(fresh['ghe.example.test']['ssh_target']['port'], 2222)
                calls.clear()
                resolved, problems, fresh = session.resolve_sources([str(checkout)], tools)
                self.assertEqual(problems, [])
                self.assertEqual(resolved[0]['host'], 'ghe.example.test')
                self.assertEqual(calls, [])
                self.assertEqual(fresh, {})
        finally:
            session.github_gh, session.github_ssh = original

    def test_a_refresh_probes_the_saved_ssh_endpoint(self):
        calls = []

        def gh(host):
            calls.append(('gh', host))
            return {'status': 'unauthenticated', 'detail': 'no gh'}

        def ssh(host, user='git', port=None):
            calls.append(('ssh', host, user, port))
            if port == 2222:
                return {'status': 'authenticated', 'login': 'ada'}
            return {'status': 'unauthenticated', 'detail': 'port 22'}

        original = session.github_gh, session.github_ssh
        session.github_gh, session.github_ssh = gh, ssh
        try:
            with tempfile.TemporaryDirectory() as directory:
                hub = session.Hub(session.Paths(directory))
                team = hub.session('team', 'Team', create=True)
                with team.cond:
                    team.add([{'key': 'ghe.example.test/org/repo', 'name': 'org/repo', 'host': 'ghe.example.test',
                               'ssh': {'user': 'git', 'port': 2222, 'host': 'ghe.example.test'},
                               'access': {'gh': {'status': 'unauthenticated'}, 'ssh': {'status': 'authenticated', 'login': 'ada'}}}], 'page')
                    team.save()
                self.assertEqual(team.state['tools']['hosts']['ghe.example.test']['ssh_target']['port'], 2222)
                calls.clear()
                self.assertTrue(hub.recheck())
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and hub.checking:
                    time.sleep(0.02)
                self.assertFalse(hub.checking)
                self.assertIn(('ssh', 'ghe.example.test', 'git', 2222), calls)
                with team.cond:
                    self.assertEqual(team.state['tools']['hosts']['ghe.example.test']['ssh']['status'], 'authenticated')
                    self.assertTrue(team.access()['ok'])
        finally:
            session.github_gh, session.github_ssh = original

    def test_a_task_stays_held_through_daylight_saving(self):
        with tempfile.TemporaryDirectory() as directory:
            state = session.Session(session.Paths(directory).team('team'))
            with state.cond:
                state.state['agent'] = {'state': 'working', 'last_seen': session.now(), 'task': {'type': 'analyze'}}
            self.assertTrue(state.held())


class GhBehindASandbox(unittest.TestCase):
    """gh signed in but unable to verify TLS (an agent's sandbox): its token, sent from Python, opens the session."""

    def check(self, through):
        directory = tempfile.TemporaryDirectory()
        gh = Path(directory.name) / 'gh'
        gh.write_text('#!/bin/sh\n[ "$1" = "--version" ] && echo "gh version 2.80.0" && exit 0\n'
                      'echo \'Get "https://api.github.com/user": tls: failed to verify certificate: x509: OSStatus -26276\' >&2\nexit 1\n')
        gh.chmod(0o755)
        saved_path, saved_login = os.environ['PATH'], session.github_api.login
        os.environ['PATH'] = f'{directory.name}:{saved_path}'
        session.github_api.login = lambda host: through
        try:
            return session.github_gh('github.com')
        finally:
            os.environ['PATH'], session.github_api.login = saved_path, saved_login
            directory.cleanup()

    def test_the_token_working_from_python_counts_as_signed_in(self):
        found = self.check({'status': 'authenticated', 'login': 'ada'})
        self.assertEqual((found['status'], found['login'], found['api']), ('authenticated', 'ada', 'github_api.py'))
        self.assertTrue(session.access({'hosts': {'github.com': {'gh': found, 'ssh': {'status': 'unreachable'}}}})['ok'])

    def test_otherwise_it_says_what_failed_both_ways(self):
        found = self.check({'status': 'unreachable', 'detail': 'api.github.com: timed out'})
        self.assertEqual(found['status'], 'unauthenticated')
        self.assertIn('cannot verify TLS', found['detail'])
        self.assertIn('timed out', found['detail'])


class GitCredentialHelperTest(unittest.TestCase):
    def test_https_calls_offer_gh_only_to_that_host(self):
        directory = tempfile.TemporaryDirectory()
        record = Path(directory.name) / 'record'
        gh = Path(directory.name) / 'gh'
        gh.write_text('#!/bin/sh\n'
                      'if [ "$1" = auth ] && [ "$2" = git-credential ]; then\n'
                      f'  printf CALLED\\\\n >> "{record}"\n'
                      f'  cat >> "{record}"\n'
                      f'  printf \\\\n---\\\\n >> "{record}"\n'
                      '  echo username=x-access-token\n'
                      '  echo password=from-gh\n'
                      '  exit 0\n'
                      'fi\n'
                      'exit 1\n')
        gh.chmod(0o755)
        saved = os.environ['PATH']
        os.environ['PATH'] = str(directory.name) + os.pathsep + saved
        try:
            seen = []
            real = session.subprocess.run

            def run(command, **kwargs):
                seen.append(list(command))

                class Result:
                    returncode = 0
                    stdout = 'ref: refs/heads/main\tHEAD\n'
                    stderr = ''

                return Result()

            session.subprocess.run = run
            try:
                ok, branch, _error = session.remote_head('https://allowed.example/org/repo.git')
                self.assertTrue(ok)
                self.assertEqual(branch, 'main')
                session.remote_head('ssh://git@allowed.example/org/repo.git')
            finally:
                session.subprocess.run = real
            https = ' '.join(seen[0])
            self.assertIn('credential.helper=', seen[0])
            self.assertIn('credential.https://allowed.example.helper=', https)
            self.assertIn('auth git-credential', https)
            self.assertNotIn('credential.helper=!', https)
            self.assertNotIn('credential.', ' '.join(seen[1]))

            def fill(url, host):
                record.write_text('')
                result = subprocess.run(['git', *session.https_credential_args(url), 'credential', 'fill'],
                                        input=f'protocol=https\nhost={host}\n\n', text=True, capture_output=True,
                                        env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
                return result, record.read_text()

            allowed, seen_host = fill('https://allowed.example/org/repo.git', 'allowed.example')
            self.assertIn('password=from-gh', allowed.stdout)
            self.assertIn('host=allowed.example', seen_host)
            refused, seen_host = fill('https://allowed.example/org/repo.git', 'evil.example')
            self.assertNotIn('from-gh', refused.stdout)
            self.assertNotIn('CALLED', seen_host)
            port_args = ' '.join(session.https_credential_args('https://allowed.example:8443/org/repo.git'))
            self.assertIn('credential.https://allowed.example:8443.helper=', port_args)
            self.assertNotIn('credential.https://allowed.example.helper=', port_args)
            self.assertEqual(session.https_credential_args('git@github.com:org/repo.git'), [])
            self.assertEqual(session.https_credential_args('/tmp/checkout'), [])
        finally:
            os.environ['PATH'] = saved
            directory.cleanup()


if __name__ == '__main__':
    unittest.main()
