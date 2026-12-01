#!/usr/bin/env python3
"""Check offline completeness, untrusted content and failed-render preservation."""

from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import render_report


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.text = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


class ReportTest(unittest.TestCase):
    def sources(self, directory):
        run = Path(directory)
        for name, _ in render_report.DOCUMENTS:
            value = json.dumps({'source': name, 'value': 'A & B < C'}) if name.endswith('.json') else '# ' + name + '\n\nA & B < C\n'
            (run / name).write_text(value, encoding='utf-8')
        return run

    def test_report_contains_every_source_without_loading_local_or_remote_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            result = render_report.render(run)
            # Reading the generated file needs none of its original neighbours.
            for source in run.iterdir():
                source.unlink()
        page = Page(result)
        text = ''.join(page.text)
        for filename, _ in render_report.DOCUMENTS:
            self.assertIn(filename, text)
        self.assertIn('A & B < C', text)
        ids = {attrs.get('id') for _, attrs in page.tags}
        for _, attrs in page.tags:
            self.assertNotIn('src', attrs)
            if attrs.get('href', '').startswith('#'):
                self.assertIn(attrs['href'][1:], ids)
        self.assertEqual(sum(tag == 'script' for tag, _ in page.tags), 2)
        # Without a component map the page carries no Wasm and its CSP allows none.
        self.assertNotIn('wasm-unsafe-eval', result)
        self.assertNotIn('NODELINKVIZ_WASM', result)
        # The only link is the inline favicon; nothing is fetched.
        self.assertFalse(any(tag in {'iframe', 'object'} or (tag == 'link' and not (attrs.get('rel') == 'icon' and attrs.get('href', '').startswith('data:image/x-icon;base64,AAABAA'))) for tag, attrs in page.tags))

    def test_source_html_and_active_links_remain_inert(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            (run / 'briefing.md').write_text(
                '# Untrusted source\n\n<script>alert(1)</script>\n\n'
                '[bad](javascript:alert) [good](https://example.com/evidence)\n\n'
                '[notes](interview-notes.md)\n\n'
                '```html\n<img src="https://example.com/pixel">\n```\n',
                encoding='utf-8',
            )
            page = Page(render_report.render(run))
        self.assertEqual(sum(tag == 'script' for tag, _ in page.tags), 2)
        self.assertFalse(any(tag == 'img' for tag, _ in page.tags))
        links = [attrs['href'] for tag, attrs in page.tags if tag == 'a']
        self.assertIn('https://example.com/evidence', links)
        self.assertIn('#interview-notes', links)
        self.assertFalse(any(link.startswith('javascript:') for link in links))
        self.assertIn('<script>alert(1)</script>', ''.join(page.text))

    def test_repository_and_evidence_views_keep_provenance_and_source_text(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            documents = {
                'repository-inventory.json': {'repositories': [{
                    'repository': 'owner/project', 'role': 'Runtime', 'revision': 'abc123',
                    'sampling': {'gap': 'Interview pending'},
                }]},
                'evidence-index.json': {'evidence': [{
                    'id': 'E01', 'location': 'README.md', 'repository': 'owner/project',
                    'revision': 'abc123', 'source_statement': '<script>source text</script>',
                    'interpretation': 'Unconfirmed observation', 'url': 'https://example.com/source',
                    'extra_field': 'Retained in original source',
                }]},
            }
            for filename, document in documents.items():
                (run / filename).write_text(json.dumps(document), encoding='utf-8')
            page = Page(render_report.render(run))
        text = ''.join(page.text)
        for value in ('owner/project', 'abc123', 'Interview pending', 'E01', 'Unconfirmed observation', 'Retained in original source'):
            self.assertIn(value, text)
        self.assertEqual(sum(tag == 'script' for tag, _ in page.tags), 2)
        self.assertIn('https://example.com/source', [attrs.get('href') for _, attrs in page.tags])

    def test_legacy_guide_extracts_questions_but_never_invents_answers(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            (run / 'interview-guide.md').write_text(
                '# Guide\n\n## Q01 (P0): Authority\n\nAsk exactly: “Who resolves conflicts?”\n\n'
                'Evidence: E01\n\n## Q02: Scope\n\nWhat scope applies?\n', encoding='utf-8')
            interview = render_report.load_interview(run)
        self.assertEqual([q['id'] for q in interview['questions']], ['Q01', 'Q02'])
        self.assertEqual(interview['questions'][0]['prompt'], 'Who resolves conflicts?')
        self.assertTrue(all(q['answer'] is None and q['status'] == 'pending' for q in interview['questions']))
        self.assertEqual(interview['transcript'], '')

    def test_interview_validation_and_transcript_agreement(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            path = run / 'interview-results.json'
            question = {'id': 'Q01', 'prompt': 'Choose?', 'control': 'select', 'options': ['A', 'B']}
            doc = {'schema_version': 1, 'questions': [question], 'transcript': 'Alice: actual words.'}
            path.write_text(json.dumps(doc), encoding='utf-8')
            self.assertIsNone(render_report.load_interview(run)['questions'][0]['answer'])
            question['answer'] = 'invented option'
            path.write_text(json.dumps(doc), encoding='utf-8')
            with self.assertRaises(ValueError):
                render_report.load_interview(run)
            question['answer'] = 'A'
            path.write_text(json.dumps(doc), encoding='utf-8')
            (run / 'interview-transcript.md').write_text('Different words.', encoding='utf-8')
            with self.assertRaises(ValueError):
                render_report.load_interview(run)
            (run / 'interview-transcript.md').write_text(doc['transcript'], encoding='utf-8')
            self.assertEqual(render_report.load_interview(run)['transcript'], doc['transcript'])

    def test_interview_embedding_preserves_actual_paths_and_cannot_close_script(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            doc = {'schema_version': 1, 'questions': [{'id': 'Q01', 'prompt': '</script><img src=x>', 'answer': None}]}
            (run / 'interview-results.json').write_text(json.dumps(doc), encoding='utf-8')
            result = render_report.render(run, 'slash', run / 'tmp/scratch with spaces')
            page = Page(result)
            self.assertEqual(sum(tag == 'script' for tag, _ in page.tags), 2)
            self.assertFalse(any(tag == 'img' for tag, _ in page.tags))
            config = json.loads(result.split('<script id="interview-data" type="application/json">')[1].split('</script>')[0])
            self.assertEqual(config['invocation_prefix'], 'slash')
            self.assertEqual(config['run_path'], str(run.resolve()))
            self.assertEqual(config['scratch_path'], str((run / 'tmp/scratch with spaces').resolve()))
            self.assertEqual(config['interview']['questions'][0]['prompt'], '</script><img src=x>')

    def test_overview_leads_and_full_analysis_starts_collapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            document = {
                'schema_version': 1,
                'overview': {'headline': 'One toolkit. Three homes.', 'points': ['The runtime ships pinned reviewers.']},
                'questions': [{'id': 'Q01', 'prompt': 'Who owns updates?', 'belief': 'Reviewer changes start upstream.'}],
            }
            (run / 'interview-results.json').write_text(json.dumps(document), encoding='utf-8')
            result = render_report.render(run)
            page = Page(result)
            sections = [attrs['id'] for tag, attrs in page.tags if tag == 'section']
            self.assertEqual(sections[0], 'our-read')
            self.assertLess(result.index('The runtime ships pinned reviewers.'), result.index('id="interview-workspace"'))
            deep = next(attrs for tag, attrs in page.tags if tag == 'details' and attrs.get('id') == 'deep-dive')
            self.assertNotIn('open', deep)
            interview = render_report.load_interview(run)
            self.assertIsNone(interview['questions'][0]['answer'])
            self.assertEqual(interview['questions'][0]['status'], 'pending')

    def test_category_decisions_are_explicit_and_separate_from_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            q = {'id': 'Q1', 'kind': 'memory-category', 'category_id': 'components',
                 'proposal': 'Remember components', 'scope': 'API', 'prompt': 'Keep this?',
                 'belief': 'An observed boundary', 'answer': None, 'status': 'pending'}
            path = run / 'interview-results.json'
            def load():
                path.write_text(json.dumps({'schema_version': 1, 'questions': [q]}))
                return render_report.load_interview(run)['questions'][0]
            self.assertEqual(load()['memory_decision'], 'pending')
            self.assertEqual(load()['memory_preview'], [q['belief']])
            q['memory_preview'] = ['A concrete scoped fact', 'An unresolved exception']
            self.assertEqual(load()['memory_preview'], q['memory_preview'])
            q['memory_preview'] = ['']
            with self.assertRaisesRegex(ValueError, 'memory_preview'):
                load()
            q['memory_preview'] = ['A concrete scoped fact']
            for decision, answer, status in [('agree', 'Agree', 'answered'),
                                              ('disagree', 'Disagree', 'answered'),
                                              ('defer', 'Not sure', 'follow-up')]:
                q.update(memory_decision=decision, answer=answer, status=status)
                self.assertEqual(load()['memory_decision'], decision)
            q.update(memory_decision='agree', answer=None, status='pending')
            with self.assertRaises(ValueError):
                load()
            q.update(answer='Agree', status='answered', confirmed_belief=q['belief'])
            with self.assertRaises(ValueError):
                load()
            q.pop('confirmed_belief')
            q['scope'] = ''
            with self.assertRaises(ValueError):
                load()

    def test_change_history_is_embedded_and_linkable(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            (run / 'change-history.md').write_text('# Decisions\n\nPR 42: rejected shared state.')
            (run / 'briefing.md').write_text('[History](change-history.md)')
            page = Page(render_report.render(run))
            self.assertIn('PR 42: rejected shared state.', ''.join(page.text))
            self.assertTrue(any(attrs.get('href') == '#change-history' for _, attrs in page.tags))

    def test_repository_overview_measures_scope_and_safe_diagram(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            repo = {'repository': 'org/project', 'url': 'https://example.com/project', 'revision': 'abc123',
                    'history': {'reachable_commits_total': 10, 'commits_in_window': 3, 'pull_requests': 2},
                    'stats': {'code_lines': 1200, 'code_label': 'Python code lines', 'method': 'Tests excluded',
                              'activity': [{'label': 'January', 'commits': 0}, {'label': 'February', 'commits': 3}]},
                    'architecture': {'nodes': [{'id': 'a', 'label': '<script>bad</script>', 'column': 0, 'row': 0},
                                               {'id': 'b', 'label': 'Results', 'column': 1, 'row': 0}],
                                     'edges': [{'source': 'a', 'target': 'b', 'label': 'records', 'evidence_ids': ['E01']}]}}
            path = run / 'repository-inventory.json'
            path.write_text(json.dumps({'repositories': [repo, {'repository': 'org/unknown', 'url': 'javascript:alert(1)'}]}))
            result = render_report.render(run)
            page = Page(result)
            text = ''.join(page.text)
            self.assertIn('1,200', text)
            self.assertIn('Tests excluded', text)
            self.assertIn('Not measured', text)
            self.assertTrue(any(tag == 'svg' for tag, _ in page.tags))
            self.assertTrue(any(attrs.get('href') == 'https://example.com/project' for _, attrs in page.tags))
            self.assertFalse(any(attrs.get('href', '').startswith('javascript:') for _, attrs in page.tags))
            self.assertEqual(sum(tag == 'script' for tag, _ in page.tags), 3)  # interview data, interview, nodelinkviz
            self.assertLess(result.index('org/project'), result.index('id="our-read"'))
            # nodelinkviz lays the same cards out in the browser; its Wasm is inline, allowed by the page's CSP only.
            holder = next(attrs for tag, attrs in page.tags if attrs.get('data-nodelinkviz'))
            spec = json.loads(holder['data-nodelinkviz'])
            self.assertEqual(spec['nodes'][0]['label'], '<script>bad</script>')
            self.assertIn("'wasm-unsafe-eval'", result)
            self.assertIn('const NODELINKVIZ_WASM = "AGFzbQ', result)
            self.assertFalse(any(tag == 'script' and attrs.get('src') for tag, attrs in page.tags))
            repo['architecture']['edges'][0]['target'] = 'missing'
            path.write_text(json.dumps({'repositories': [repo]}))
            with self.assertRaisesRegex(ValueError, 'unknown node'):
                render_report.render(run)

    def test_workflow_block_tags_basis_and_links_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            (run / 'evidence-index.json').write_text(json.dumps({'evidence': [{'id': 'E44', 'location': 'https://example.com/pull/7', 'summary': 'rules'}, {'id': 'E45', 'location': 'GET /rules', 'summary': 'rules api'}]}))
            repo = {'repository': 'org/project', 'url': 'https://example.com/project', 'revision': 'abc123', 'history': {}, 'stats': {},
                    'workflow': {'review': [{'basis': 'configured', 'statement': 'One approval & 16 checks', 'evidence_ids': ['E44']}],
                                 'checks': [], 'release': [{'basis': 'unknown', 'statement': 'Who deploys', 'evidence_ids': ['E45', 'E99']}]}}
            (run / 'repository-inventory.json').write_text(json.dumps({'repositories': [repo]}))
            result = render_report.render(run)
            self.assertIn('How changes land here', result)
            self.assertIn('<span class="basis basis-configured">configured</span> One approval &amp; 16 checks', result)
            self.assertIn('<a href="https://example.com/pull/7" title="rules">PR #7</a>', result)
            self.assertIn("basis-unknown", result)
            self.assertIn('<span class="evidence-id" title="GET /rules · rules api">E45</span> E99', result)
            self.assertNotIn('Checks and verification', result)
            repo['workflow']['review'][0]['basis'] = 'rumour'
            (run / 'repository-inventory.json').write_text(json.dumps({'repositories': [repo]}))
            with self.assertRaisesRegex(ValueError, 'basis'):
                render_report.render(run)

    def test_cli_preserves_report_on_missing_or_invalid_input(self):
        script = Path(render_report.__file__).resolve()
        with tempfile.TemporaryDirectory() as directory:
            run = self.sources(directory)
            command = [sys.executable, str(script), str(run)]
            completed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            original = (run / 'report.html').read_bytes()
            (run / 'evidence-index.json').write_text('{broken', encoding='utf-8')
            failed = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((run / 'report.html').read_bytes(), original)
            (run / 'evidence-index.json').unlink()
            failed = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((run / 'report.html').read_bytes(), original)
            self.assertEqual(list(run.glob('.report-*')), [])


class TeamHandoffTest(unittest.TestCase):
    def test_fallback_command_names_the_team_as_typed_and_parses_as_yaml(self):
        import yaml
        from test_discovery import fixture
        with tempfile.TemporaryDirectory() as directory:
            report = fixture()
            report['run'].update(team='splendor-ai', team_name='Splendor: "AI" Team')
            path = Path(directory) / 'discovery.json'
            path.write_text(json.dumps(report))
            page = render_report.render(path)
            command = html_unescape(page.split('<textarea id="next-command" rows="12" readonly>')[1].split('</textarea>')[0])
            self.assertEqual(command.splitlines()[0], '$xmemory-prepare-memory')
            document = yaml.safe_load('\n'.join(command.splitlines()[1:]))
            self.assertEqual((document['team'], document['team_name']), ('splendor-ai', 'Splendor: "AI" Team'))
            self.assertIn('xmemory · Analyze repositories · Splendor: &quot;AI&quot; Team', page)
            # A discovery.json without the name takes it from the live session.
            report['run'].pop('team_name')
            report['run'].pop('team')
            path.write_text(json.dumps(report))
            page = render_report.render(path, live={'mode': 'static', 'port': 1, 'run_id': 'run', 'code': 'x',
                                                    'team': 'splendor-ai', 'team_name': 'Splendor AI', 'base': '/t/splendor-ai'})
            self.assertIn('team_name: &quot;Splendor AI&quot;', page)
            self.assertIn('"team_name": "Splendor AI"', page)
            page = render_report.render(path, live={'mode': 'static', 'port': 1, 'run_id': 'run', 'code': 'x', 'team': 't',
                                                    'run_path': 'output/step/xmemory-analyze-repos/t/run', 'scratch_path': 'tmp/x'})
            self.assertIn('run: output/step/xmemory-analyze-repos/t/run', page)


def html_unescape(text):
    import html
    return html.unescape(text)


if __name__ == '__main__':
    unittest.main()
