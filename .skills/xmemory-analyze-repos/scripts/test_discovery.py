#!/usr/bin/env python3
"""Exercise typed provenance, isolated JSON rendering and real Git snapshot planning."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from plan_snapshots import choose_snapshots, plan
from report_model import validate_report
import render_report


def fixture():
    return dict(
        schema_version=2, analysis_status='complete',
        run=dict(id='run',run_path='/output/run',scratch_path='/tmp/run',invocation_prefix='dollar',generated_at='2026-10-27'),
        repositories=[dict(id='r',repository='owner/repo',url='https://github.com/owner/repo',revision='abc',branch='main',role='Example',
            history=dict(**{'from':'2026-01-01','to':'2026-10-27'},reachable_commits_total=1,first_parent_commits=1,commits_in_window=1,pull_requests=0,sampling_method='All revisions',limitations=[]),
            stats=dict(code_lines=3,code_label='Source lines',method='Fixture',activity=[],activity_caption='',milestones=[]),
            architecture=dict(title='Components',caption='',nodes=[],edges=[]),
            snapshots=[dict(id='s',revision='abc',date='2026-01-01',commit_index=0,source_files=1,source_bytes=40,selection_reason='Only revision',status='analyzed',architecture_summary='One application module',changes=[],evidence_ids=['e'])])],
        evidence=[dict(id='e',repository_id='r',kind='code',location='app.py',revision='abc',summary='Application entry point')],
        transitions=[], decisions=[], memories=[dict(id='m',repository_id='r',category_id='architecture',title='Entry point',statement='The entry point is app.py.',scope='Application',rationale='Find the entry point',change_triggers=['Moving the entry point'],evidence_ids=['e'],decision_ids=[],confidence='high',status='proposed')],
        interview=dict(schema_version=1,participants='',date='',updated_at='',overview=dict(headline='One module',points=[]),transcript='',questions=[dict(id='q',kind='memory-category',prompt='Remember the entry point?',belief='One module',required=True,control='textarea',options=[],answer=None,status='pending',speaker='',evidence_ids=['e'],context='Orientation',category_id='architecture',proposal='Remember entry points',scope='Application',memory_preview=['The entry point is app.py.'],memory_ids=['m'],memory_decision='pending',comment='')]),
        coverage_notes=[],documents=[])


class TypedReportTest(unittest.TestCase):
    def test_complete_analysis_does_not_require_inventing_interview_answers(self):
        validate_report(fixture())

    def test_memory_preview_comes_from_the_memories_it_names(self):
        for preview in (['Changed meaning'], None):
            d=fixture()
            if preview is None: d['interview']['questions'][0].pop('memory_preview')
            else: d['interview']['questions'][0]['memory_preview']=preview
            validate_report(d)
            question=d['interview']['questions'][0]
            self.assertEqual(question['memory_preview'],[m['statement'] for m in d['memories'] if m['id'] in question['memory_ids']])

    def test_rejects_wrong_types_unknown_fields_and_broken_provenance(self):
        mutations=[lambda d:d.update(extra=True),
                   lambda d:d['repositories'][0]['stats'].update(code_lines='three'),
                   lambda d:d['memories'][0].update(evidence_ids=['missing']),
                   lambda d:d['repositories'][0]['snapshots'][0].update(status='pending'),
                   lambda d:d['repositories'][0]['snapshots'][0].update(commit_index=1),
                   lambda d:d['repositories'][0]['history'].update(first_parent_commits=40),
                   lambda d:d['interview']['questions'][0].update(memory_decisions={'other':'keep'})]
        for mutate in mutations:
            d=fixture();mutate(d)
            with self.subTest(document=d),self.assertRaises(ValueError):validate_report(d)

    def test_json_alone_renders_and_command_is_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'discovery.json';path.write_text(json.dumps(fixture()))
            html=render_report.render(path)
        self.assertIn('owner/repo',html)
        self.assertIn('Architectural evolution',html)
        self.assertIn('One application module',html)
        self.assertIn('id="copy-command" type="button">Copy</button>',html)
        self.assertNotIn('id="detail-toggle"',html)
        from test_render_report import Page
        page=Page(html)
        ids={attrs.get('id') for _,attrs in page.tags}
        for _,attrs in page.tags:
            if attrs.get('href','').startswith('#'):
                self.assertIn(attrs['href'][1:],ids)

    def test_invalid_input_preserves_existing_html(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'discovery.json';path.write_text('{"schema_version":2,"schema_version":2}')
            (root/'report.html').write_text('prior report')
            result=subprocess.run([sys.executable,str(Path(render_report.__file__)),str(path)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('duplicate JSON key',result.stderr)
            self.assertEqual((root/'report.html').read_text(),'prior report')


class SourceLabelTest(unittest.TestCase):
    def test_links_get_short_human_labels(self):
        sha='3f5918201854368ca94c47b296192e73cd93bbaf'
        self.assertEqual(render_report.source_label(f'https://github.com/o/r/blob/{sha}/pkg/mod.py'),'pkg/mod.py @ 3f59182')
        self.assertEqual(render_report.source_label('https://github.com/o/r/pull/18'),'PR #18')
        self.assertEqual(render_report.source_label('docs/ARCHITECTURE.md'),'docs/ARCHITECTURE.md')
        links=render_report.evidence_links([dict(id='E1',location='https://github.com/o/r/pull/18',summary='Split'),dict(id='E2',location='local.md',summary='')])
        self.assertEqual(links['E1'],{'label':'PR #18','summary':'Split','url':'https://github.com/o/r/pull/18'})
        self.assertEqual(links['E2']['url'],'')


class SnapshotTest(unittest.TestCase):
    def test_sampling_is_unique_deterministic_and_endpoint_inclusive(self):
        for mode in ['flat','linear','burst']:
            commits=[dict(timestamp=100-i if mode=='flat' else i*10,cumulative_churn=0 if mode=='flat' else (i if mode=='linear' else 2**(i//10))) for i in range(100)]
            sample=choose_snapshots(commits)
            self.assertEqual(len(sample),12)
            self.assertEqual(sample,sorted(set(sample)))
            self.assertEqual((sample[0],sample[-1]),(0,99))
            self.assertEqual(sample,choose_snapshots(commits))
        self.assertEqual(choose_snapshots(commits[:3]),[0,1,2])
        self.assertEqual(choose_snapshots([]),[])

    def test_real_git_deletion_and_source_sizes_without_checkout_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            def git(*args):return subprocess.check_output(['git','-C',directory,*args],text=True).strip()
            git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
            (root/'app.py').write_text('a = 1\nb = 2\n');git('add','.');git('commit','-qm','Initial code')
            (root/'app.py').write_text('a = 1\n');git('add','.');git('commit','-qm','Remove unused state')
            before=git('status','--porcelain');result=plan(root)
            self.assertEqual(result['first_parent_commits'],2)
            self.assertEqual(result['snapshots'][1]['source_churn'],1)
            self.assertEqual(result['snapshots'][1]['source_bytes'],6)
            self.assertEqual(result['snapshots'][1]['analysis_status'],'pending')
            self.assertEqual(git('status','--porcelain'),before)


if __name__=='__main__':unittest.main()
