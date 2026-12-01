"""Drive instance.py end to end against a fake xmemcli that logs every call and answers like the real one."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name('instance.py')

FAKE = r'''
import json, os, sys
from pathlib import Path
home = Path(os.environ['FAKE_HOME'])
argv = sys.argv[1:]
with open(home / 'calls.jsonl', 'a') as log:
    log.write(json.dumps(argv) + '\n')
words = [a for a in argv if a != '--json']
options = {}
while words and words[0].startswith('--'):
    options[words[0]] = words[1]
    words = words[2:]
def out(document, code=0):
    print(json.dumps(document))
    sys.exit(code)
if words == ['version']:
    out({'version': '9.9'})
if words[:2] == ['auth', 'status']:
    if (home / 'other-origin').exists():
        print(json.dumps({'error': 'refusing to use the .xmemrc.json key (bound to http://localhost:8000) against https://memory.example.test/xmem', 'stage': 'usage'}, indent=2))
        sys.exit(2)
    if (home / 'logged-out').exists():
        out({'authenticated': False, 'logged_in': False})
    out({'authenticated': True, 'logged_in': True, 'email': 'maintainer@example.test', 'key_prefix': 'xmem_abc'})
if words[:2] == ['xmd', 'validate']:
    if 'broken' in Path(words[2]).read_text():
        print('objects.Entry.fields.title: unknown type "texty"', file=sys.stderr); sys.exit(1)
    out({'ok': True, 'data': {'valid': True}})
if words[:2] == ['instance', 'create']:
    counter = home / 'instances'
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    out({'ok': True, 'data': {'instance_id': f'inst-{n}', 'name': words[words.index('--name') + 1], 'console_url': f'https://console.test/instance/inst-{n}'}})
if words[:2] == ['instance', 'get']:
    if (home / f'deleted-{words[2]}').exists():
        out({'error': f'instance {words[2]} not found or not visible to this key', 'status': 404, 'stage': 'request'}, 3)
    out({'id': words[2], 'name': 'x'})
if words[:2] == ['instance', 'delete']:
    # Like xmemcli 1.9.3: only a person at a terminal who types yes can delete.
    if not sys.stdin.isatty():
        out({'error': 'instance delete requires an interactive terminal; type yes when prompted (do not pipe yes)', 'status': None, 'stage': 'usage'}, 2)
    print('Type yes to delete: ', end='', file=sys.stderr, flush=True)
    if input().strip() != 'yes':
        out({'error': 'instance delete aborted (confirmation required; type yes)', 'stage': 'usage'}, 2)
    (home / f'deleted-{words[2]}').touch()
    out({'deleted': words[2]})
if words[0] == 'write':
    mutations = json.loads(Path(words[words.index('--mutations-file') + 1]).read_text())
    assert len(mutations) <= 100
    if any('FAIL' in json.dumps(m) for m in mutations) and not (home / 'fixed').exists():
        print('relation_mutation: unknown role "owner"', file=sys.stderr); sys.exit(1)
    # xmemcli 1.9's shape: each change lists the records it touched, objects apart from relations.
    changes = {'created': {'objects': [m for m in mutations if 'object_mutation' in m], 'relations': [m for m in mutations if 'relation_mutation' in m]},
               'updated': {'objects': [], 'relations': []}}
    unbound = [{'object_type': 'Entry', 'outcome': 'no stored record has this key', 'written': False} for m in mutations if 'UNBOUND' in json.dumps(m)]
    if unbound and not (home / 'fixed').exists():
        changes['unbound_records'] = unbound
    out({'ok': True, 'data': {'changes': changes}})
if words[0] == 'read':
    out({'ok': True, 'data': {'answer': 'The runner owns execution.'}})
print('unexpected ' + ' '.join(argv), file=sys.stderr); sys.exit(2)
'''


def mutation(kind, n, fail=False):
    if kind == 'object':
        return {'object_mutation': {'object_type': 'Entry', 'create': {'key': {'slug': f'e{n}'}, 'values': {'title': 'FAIL' if fail else f'Entry {n}'}}}}
    return {'relation_mutation': {'relation_type': 'relates', 'create': {'from': {'slug': f'e{n}'}, 'to': {'slug': f'e{n + 1}'}}}}


class InstanceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.home = root / 'fake'
        self.home.mkdir()
        (self.home / 'xmemcli.py').write_text(FAKE)
        self.run_dir = root / 'output' / 'step' / 'xmemory-prepare-memory' / 'payments' / 'run1'
        self.run_dir.mkdir(parents=True)
        (self.run_dir / 'xmd-schema.yml').write_text('xmd_version: v1\nobjects: {}\n')
        self.env = {**os.environ, 'FAKE_HOME': str(self.home), 'XMEMCLI': f'{sys.executable} {self.home / "xmemcli.py"}',
                    'XMEM_API_URL': 'http://localhost:8000', 'XMEM_RC_DIR': str(root)}
        self.root = root

    def tearDown(self):
        self.directory.cleanup()

    def tool(self, *args, code=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env, cwd=self.root)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def calls(self):
        return [json.loads(line) for line in (self.home / 'calls.jsonl').read_text().splitlines()]

    def state(self):
        return json.loads((self.run_dir / 'instance.json').read_text())

    def test_check_reports_login_needed_with_the_origin(self):
        (self.home / 'logged-out').touch()
        result = self.tool('check', str(self.run_dir), code=4)
        report = json.loads(result.stdout)
        self.assertEqual((report['xmemcli'], report['signed_in']), ('9.9', False))
        self.assertEqual(report['login'], 'uvx xmemcli@latest --api-url http://localhost:8000 auth login')
        self.assertEqual((report['api_url'], report['origin_from']), ('http://localhost:8000', 'XMEM_API_URL'))
        (self.home / 'logged-out').unlink()
        self.assertEqual(report['problem'], 'no key: xmemcli is not signed in')
        signed = json.loads(self.tool('check', str(self.run_dir)).stdout)
        self.assertEqual((signed['signed_in'], signed['who']['email']), (True, 'maintainer@example.test'))
        self.assertIn(['--json', '--api-url', 'http://localhost:8000', 'auth', 'status'], self.calls())
        (self.home / 'other-origin').touch()
        report = json.loads(self.tool('check', str(self.run_dir), code=4).stdout)
        self.assertIn('refusing to use the .xmemrc.json key', report['problem'])

    def test_schema_iterations_are_kept_and_only_a_validated_schema_creates(self):
        schema = self.run_dir / 'xmd-schema.yml'
        schema.write_text('broken\n')
        result = self.tool('validate', str(self.run_dir), code=1)
        self.assertIn('unknown type', result.stdout)
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'Payments memory', code=1)
        schema.write_text('xmd_version: v1\nobjects: {}\n')
        self.tool('validate', str(self.run_dir))
        validations = self.state()['validations']
        self.assertEqual([v['ok'] for v in validations], [False, True])
        self.assertEqual((self.run_dir / 'schema-iterations' / '01.yml').read_text(), 'broken\n')

    def test_batches_of_fifty_go_to_a_tested_trial_before_the_final_instance(self):
        source = self.run_dir / 'mutations.json'
        source.write_text(json.dumps([mutation('relation', n) for n in range(30)] + [mutation('object', n, fail=n == 60) for n in range(120)]))
        batches = json.loads(self.tool('batch', str(self.run_dir), str(source)).stdout)['batches']
        self.assertEqual([(b['file'], b['mutations']) for b in batches],
                         [('01-objects.json', 50), ('02-objects.json', 50), ('03-objects.json', 20), ('04-relations.json', 30)])
        self.tool('validate', str(self.run_dir))
        self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'Payments memory', code=1)
        created = json.loads(self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'Payments memory').stdout)
        self.assertEqual((created['instance_id'], created['name']), ('inst-1', 'Payments memory (trial run1)'))
        # The second batch carries a write the server refuses; seeding stops there and resumes there.
        self.tool('seed', str(self.run_dir), '--role', 'trial', code=1)
        self.assertEqual([b['file'] for b in self.state()['instances']['trial']['batches']], ['01-objects.json'])
        (self.home / 'fixed').touch()
        self.tool('seed', str(self.run_dir), '--role', 'trial')
        trial = self.state()['instances']['trial']
        self.assertEqual((trial['seeded'], trial['seed_mutations']), (True, 150))
        writes = [c for c in self.calls() if 'write' in c]
        # The failed batch is sent again; the one already taken is not.
        self.assertEqual([Path(c[c.index('--mutations-file') + 1]).name for c in writes],
                         ['01-objects.json', '02-objects.json', '02-objects.json', '03-objects.json', '04-relations.json'])
        self.assertTrue(all('inst-1' in c for c in writes))
        # Not tested until the trial answers a read.
        self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'Payments memory', code=1)
        probe = json.loads(self.tool('probe', str(self.run_dir), '--role', 'trial', 'Who owns execution?').stdout)
        self.assertEqual(probe['answer'], 'The runner owns execution.')
        final = json.loads(self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'Payments memory').stdout)
        self.assertEqual((final['instance_id'], final['name']), ('inst-2', 'Payments memory'))
        self.tool('seed', str(self.run_dir), '--role', 'final')
        self.assertTrue(self.state()['instances']['final']['seeded'])
        # Creating again reports the instance it has; the final one is never replaced.
        self.assertTrue(json.loads(self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'x').stdout)['existing'])
        self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'x', '--replace', code=1)
        # Without a terminal, xmemcli would refuse: the maintainer gets the command to run themselves.
        stopped = self.tool('delete-trial', str(self.run_dir), code=5)
        self.assertIn("instance delete inst-1", stopped.stderr)
        self.assertNotIn('delete', [w for call in self.calls() for w in call])
        self.assertIsNone(self.state()['instances']['trial'].get('deleted_at'))
        # Once they have, running it again finds the instance gone and records that.
        (self.home / 'deleted-inst-1').touch()
        self.tool('delete-trial', str(self.run_dir))
        self.assertIsNotNone(self.state()['instances']['trial']['deleted_at'])

    def test_at_a_terminal_xmemcli_asks_the_maintainer_to_confirm_the_delete(self):
        import pty
        source = self.run_dir / 'mutations.json'
        source.write_text(json.dumps([mutation('object', 1)]))
        self.tool('batch', str(self.run_dir), str(source))
        self.tool('validate', str(self.run_dir))
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T')
        controller, terminal = pty.openpty()
        os.write(controller, b'yes\n')
        result = subprocess.run([sys.executable, str(SCRIPT), 'delete-trial', str(self.run_dir)], stdin=terminal, capture_output=True, text=True, env=self.env, cwd=self.root)
        os.close(terminal), os.close(controller)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(['--json', '--api-url', 'http://localhost:8000', 'instance', 'delete', 'inst-1'], self.calls())
        self.assertIsNotNone(self.state()['instances']['trial']['deleted_at'])

    def test_a_changed_seed_needs_a_fresh_trial(self):
        source = self.run_dir / 'mutations.json'
        source.write_text(json.dumps([mutation('object', n) for n in range(3)]))
        self.tool('batch', str(self.run_dir), str(source))
        self.tool('validate', str(self.run_dir))
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T')
        self.tool('seed', str(self.run_dir), '--role', 'trial')
        source.write_text(json.dumps([mutation('object', n) for n in range(4)]))
        self.tool('batch', str(self.run_dir), str(source))
        self.assertIn('--replace', self.tool('seed', str(self.run_dir), '--role', 'trial', code=1).stderr)
        self.assertIn('instance delete inst-1', self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T', '--replace', code=5).stderr)
        (self.home / 'deleted-inst-1').touch()  # the maintainer ran the printed command
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T', '--replace')
        self.assertEqual(self.state()['instances']['trial']['id'], 'inst-2')

    def test_the_confirmed_origin_is_recorded_and_used_for_the_whole_run(self):
        # The maintainer confirmed this origin when step 2 started; `check --api-url` records it.
        report = json.loads(self.tool('--api-url', 'https://memory.example.test/xmem/', 'check', str(self.run_dir)).stdout)
        self.assertEqual((report['api_url'], report['origin_from']), ('https://memory.example.test/xmem', '--api-url'))
        self.assertEqual(self.state()['api_url'], 'https://memory.example.test/xmem')
        # Later commands use the recorded origin, not whatever XMEM_API_URL happens to say.
        self.tool('validate', str(self.run_dir))
        self.assertEqual(self.calls()[-1][:3], ['--json', '--api-url', 'https://memory.example.test/xmem'])
        self.assertEqual(json.loads(self.tool('check', str(self.run_dir)).stdout)['origin_from'], 'instance.json')
        self.tool('--api-url', 'memory.example.test', 'check', str(self.run_dir), code=1)
        # Without anything confirmed, the origin xmemcli signed in to comes before the deployment file.
        other = self.root / 'output' / 'step' / 'xmemory-prepare-memory' / 'payments' / 'run2'
        other.mkdir(parents=True)
        (self.root / 'xmemory-deployment.json').write_text(json.dumps({'api_url': 'https://deployment.test/xmem'}))
        (self.root / '.xmemrc.json').write_text(json.dumps({'email': 'x', 'api_url': 'http://localhost:9000', 'api_key': 'k'}))
        del self.env['XMEM_API_URL']
        # `origin` shows what the fallback would pick, so the agent can ask, and records nothing.
        self.assertEqual(json.loads(self.tool('origin', str(other)).stdout),
                         {'api_url': 'http://localhost:9000', 'origin_from': '.xmemrc.json', 'recorded': False})
        self.assertFalse((other / 'instance.json').exists())
        self.assertEqual(json.loads(self.tool('check', str(other)).stdout)['origin_from'], '.xmemrc.json')
        self.assertEqual(json.loads(self.tool('check', str(other)).stdout)['origin_from'], 'instance.json')
        (self.root / '.xmemrc.json').unlink()
        third = other.with_name('run3')
        third.mkdir()
        self.assertEqual(json.loads(self.tool('check', str(third)).stdout)['api_url'], 'https://deployment.test/xmem')

    def test_the_final_instance_needs_a_trial_at_the_same_origin(self):
        source = self.run_dir / 'mutations.json'
        source.write_text(json.dumps([mutation('object', n) for n in range(3)]))
        self.tool('batch', str(self.run_dir), str(source))
        self.tool('validate', str(self.run_dir))
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T')
        self.tool('seed', str(self.run_dir), '--role', 'trial')
        self.tool('probe', str(self.run_dir), '--role', 'trial', 'q')
        refused = self.tool('--api-url', 'https://elsewhere.test', 'create', str(self.run_dir), '--role', 'final', '--name', 'T', code=1)
        self.assertIn('after the trial', refused.stderr)
        self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'T')

    def test_records_the_server_did_not_store_keep_the_trial_untested(self):
        source = self.run_dir / 'mutations.json'
        entries = [mutation('object', n) for n in range(3)]
        entries[1]['object_mutation']['create']['values']['title'] = 'UNBOUND'
        source.write_text(json.dumps(entries))
        self.tool('batch', str(self.run_dir), str(source))
        self.tool('validate', str(self.run_dir))
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T')
        result = self.tool('seed', str(self.run_dir), '--role', 'trial')
        self.assertIn('note: unbound_records', result.stdout)
        self.assertIn('1 record(s) were not stored', result.stderr)
        trial = self.state()['instances']['trial']
        self.assertEqual((trial['seeded'], trial['dropped'], trial['batches'][0]['summary']), (True, 1, 'created 3 objects, updated 0'))
        self.tool('probe', str(self.run_dir), '--role', 'trial', 'q')
        self.assertIn('every record is stored', self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'T', code=1).stderr)
        # The fix lands in a fresh trial; once it holds every record, the final instance follows.
        (self.home / 'fixed').touch()
        (self.home / 'deleted-inst-1').touch()  # the maintainer deleted the old trial
        self.tool('create', str(self.run_dir), '--role', 'trial', '--name', 'T', '--replace')
        self.tool('seed', str(self.run_dir), '--role', 'trial')
        self.tool('probe', str(self.run_dir), '--role', 'trial', 'q')
        self.tool('create', str(self.run_dir), '--role', 'final', '--name', 'T')


if __name__ == '__main__':
    unittest.main()
