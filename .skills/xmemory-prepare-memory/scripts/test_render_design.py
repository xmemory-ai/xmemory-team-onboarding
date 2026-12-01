import html
import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import render_design  # noqa: E402


class RenderDesignTest(unittest.TestCase):
    def make_run(self):
        run = pathlib.Path(tempfile.mkdtemp()) / 'run'
        (run / 'examples').mkdir(parents=True)
        (run / 'knowledge-model.yaml').write_text(
            'entry_kinds:\n  - kind: invariant\n    purpose: A rule.\n    identity: invariant/<repo>/<slug>\n'
            'entries_proposed:\n  - id: M02\n  - id: M01\n'
            'candidates:\n  - {id: M03, kind: models, title: "Pending one", status: candidate, interview_decision: pending}\n'
            'exclusions: [secrets]\n', encoding='utf-8')
        (run / 'design.md').write_text('# Design\n\n## What this layer adds, and what it does not\n\nAdds M01.\n', encoding='utf-8')
        (run / 'readiness.md').write_text('# Readiness\n\n**Verdict: ready**\n', encoding='utf-8')
        (run / 'validation.md').write_text('# Validation\n', encoding='utf-8')
        (run / 'input-manifest.json').write_text(json.dumps({'step1_run': '', 'repository_revisions': {'org/repo': 'abc'}}), encoding='utf-8')
        (run / 'examples' / 'README.md').write_text('Representative entries.', encoding='utf-8')
        (run / 'examples' / 'M01.md').write_text(
            '---\nid: invariant/repo/first\ntitle: First rule\nkind: invariant\nadoption: kept\nsource_proposal: M01\n'
            'evidence:\n  - {id: E01, kind: code, location: "https://example.test/a", revision: abc}\n---\n**Statement.** One & two.\n', encoding='utf-8')
        (run / 'examples' / 'M02.md').write_text('---\nid: invariant/repo/second\ntitle: Second rule\nkind: invariant\nsource_proposal: M02\n---\nBody two.\n', encoding='utf-8')
        return run

    def test_seed_entries_follow_proposal_order_and_render_fields(self):
        page = render_design.render(self.make_run())
        self.assertLess(page.index('Second rule'), page.index('First rule'))
        self.assertIn('One &amp; two.', page)
        self.assertIn('<a href="https://example.test/a">E01</a> (code)', page)
        self.assertIn('<strong>2</strong><span>Seed entries</span>', page)
        self.assertIn('Candidates not yet in the seed (1)', page)
        self.assertEqual(page.count('<header>'), 1)
        self.assertNotIn('id="step1"', page)

    def test_instance_commands_appear_only_with_an_xmd_export(self):
        run = self.make_run()
        self.assertNotIn('id="instance"', render_design.render(run))
        (run / 'xmd-schema.yml').write_text('xmd_version: v1\nobjects: {}\nrelations: {}\n', encoding='utf-8')
        page = render_design.render(run)
        self.assertIn('instance.py validate', page)
        self.assertIn('--role final', page)
        self.assertIn('--untested', page)
        self.assertIn('id="copy-create"', page)
        self.assertNotIn('--role trial', page)
        (run / 'seed').mkdir()
        (run / 'seed' / '01-objects.json').write_text('[{"object_mutation": {"object_type": "Term", "create": {"key": {"phrase": "x"}, "values": {}}}}]', encoding='utf-8')
        page = render_design.render(run)
        self.assertIn('instance.py seed', page)
        self.assertIn('--role trial', page)
        self.assertIn('1 records and links in 1 writes', page)
        self.assertNotIn('--untested', page)
        (run / 'instance.json').write_text(json.dumps({'validations': [{'ok': False}, {'ok': True}], 'instances': {'trial': {
            'id': 'inst-1', 'name': 'Team (trial run)', 'batches': [{'mutations': 1}], 'seeded': True, 'probes': [{'ok': True}],
            'deleted_at': '2026-11-03T00:00:00Z'}}}), encoding='utf-8')
        page = render_design.render(run)
        self.assertIn('Schema validated 1 of 2 attempts', page)
        self.assertIn('deleted 2026-11-03T00:00:00Z', page)
        self.assertIn('1 writes, 1 mutations', page)

    def test_instance_is_named_for_the_team_as_typed(self):
        import shlex
        run = self.make_run()
        (run / 'xmd-schema.yml').write_text('xmd_version: v1\nobjects: {}\nrelations: {}\n', encoding='utf-8')
        (run / 'input-manifest.json').write_text(json.dumps({'step1_run': '', 'team': 'splendor-ai', 'team_name': 'Splendor: "AI" Team'}), encoding='utf-8')
        self.assertEqual(render_design.instance_name(run, {}, json.loads((run / 'input-manifest.json').read_text())), 'Splendor: "AI" Team memory')
        page = render_design.render(run)
        import html as markup
        command = markup.unescape(page.split('<pre id="create-text">')[1].split('</pre>')[0])
        line = next(l for l in command.splitlines() if '--role final' in l and ' create ' in l)
        self.assertEqual(shlex.split(line)[shlex.split(line).index('--name') + 1], 'Splendor: "AI" Team memory')
        self.assertIn('xmemory · Prepare memory · Splendor: &quot;AI&quot; Team', page)
        (run / 'instance.json').write_text(json.dumps({'instances': {'final': {'id': 'i', 'name': 'Kept name'}}}), encoding='utf-8')
        self.assertIn("--name 'Kept name'", html.unescape(render_design.render(run)))

    def test_commands_target_the_confirmed_origin_else_the_signed_in_one_else_the_deployment_file(self):
        import subprocess
        source = self.make_run()
        workspace = pathlib.Path(tempfile.mkdtemp())
        (workspace / '.git').mkdir()
        run = workspace / 'output' / 'step' / 'xmemory-prepare-memory' / 'team' / 'run'
        run.parent.mkdir(parents=True)
        source.rename(run)
        (run / 'xmd-schema.yml').write_text('xmd_version: v1\nobjects: {}\nrelations: {}\n', encoding='utf-8')
        (run / 'seed').mkdir()
        (run / 'seed' / '01-objects.json').write_text('[{"object_mutation": {"object_type": "Term", "create": {"key": {"phrase": "x"}, "values": {}}}}]', encoding='utf-8')
        (workspace / 'xmemory-deployment.json').write_text(json.dumps({'name': 'Example', 'api_url': 'https://memory.example.test/xmem', 'console_url': 'https://memory.example.test/console'}), encoding='utf-8')
        environment = {'PATH': os.environ['PATH'], 'XMEM_RC_DIR': str(workspace)}
        saved = {k: os.environ.pop(k, None) for k in ('XMEM_API_URL', 'XMEM_RC_DIR')}
        os.environ['XMEM_RC_DIR'] = str(workspace)
        try:
            page = html.unescape(render_design.render(run))
            self.assertIn('uvx xmemcli@latest --api-url https://memory.example.test/xmem auth login', page)
            self.assertIn('instance.py --api-url https://memory.example.test/xmem check', page)
            self.assertIn('xmemory-deployment.json</code> in the workspace', page)
            self.assertNotIn('export XMEM_API_URL', page)
            (workspace / '.xmemrc.json').write_text(json.dumps({'email': 'x', 'api_url': 'http://localhost:8000', 'api_key': 'k'}))
            self.assertIn('--api-url http://localhost:8000 auth login', html.unescape(render_design.render(run)))
            script = pathlib.Path(__file__).resolve().parent / 'instance.py'
            dry = [sys.executable, str(script), '--xmemcli', 'x', 'seed', str(run), '--role', 'trial', '--dry-run']
            result = subprocess.run(dry, capture_output=True, text=True, env=environment, cwd=workspace)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--api-url http://localhost:8000', result.stdout)
            # Once the run recorded the confirmed origin, the page and every command use it.
            (run / 'instance.json').write_text(json.dumps({'api_url': 'https://confirmed.example.test/xmem'}))
            page = html.unescape(render_design.render(run))
            self.assertIn('--api-url https://confirmed.example.test/xmem auth login', page)
            self.assertIn('the one confirmed for it', page)
            result = subprocess.run(dry, capture_output=True, text=True, env={**environment, 'XMEM_API_URL': 'https://other.example.test'}, cwd=workspace)
            self.assertIn('--api-url https://confirmed.example.test/xmem', result.stdout)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_seed_dry_run_lists_batches_and_rejects_oversized_ones(self):
        import subprocess
        run = self.make_run()
        (run / 'seed').mkdir()
        (run / 'seed' / '01-objects.json').write_text('[{"object_mutation": {"object_type": "Term", "create": {"key": {"phrase": "x"}, "values": {}}}}]', encoding='utf-8')
        script = pathlib.Path(__file__).resolve().parent / 'instance.py'
        environment = {'PATH': os.environ['PATH'], 'XMEM_API_URL': 'https://api.example.test'}
        result = subprocess.run([sys.executable, str(script), '--xmemcli', 'xmemcli-test', 'seed', str(run), '--role', 'trial', '--dry-run'], capture_output=True, text=True, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('xmemcli-test --json --api-url https://api.example.test --instance-id \'<instance id>\' write --mutations-file', result.stdout)
        self.assertIn('would send 1 mutations', result.stdout)
        (run / 'seed' / '02-objects.json').write_text(json.dumps([{'object_mutation': {}}] * 51), encoding='utf-8')
        result = subprocess.run([sys.executable, str(script), 'seed', str(run), '--role', 'trial', '--dry-run'], capture_output=True, text=True, env=environment)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('1 to 50 mutations', result.stderr)
        result = subprocess.run([sys.executable, str(script), 'seed', str(run), '--role', 'trial'], capture_output=True, text=True, env=environment)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('create --role trial', result.stderr)

    def test_split_front_matter_without_block(self):
        self.assertEqual(render_design.split_front_matter('plain'), ({}, 'plain'))


if __name__ == '__main__':
    unittest.main()
