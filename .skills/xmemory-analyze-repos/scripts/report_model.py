"""Validate the versioned JSON input and its cross-record references before rendering."""
import json
from pathlib import Path


def unique(records, kind):
    ids = [r['id'] for r in records]
    if len(ids) != len(set(ids)):
        raise ValueError(f'duplicate {kind} IDs')
    return set(ids)


def fill_memory_previews(document):
    """A memory-category question previews exactly its memories' statements, in order, so the preview is derived from
    memory_ids rather than written twice: whatever the input says is replaced. Unknown ids are left for the checks below."""
    if not isinstance(document, dict) or not isinstance(document.get('memories'), list):
        return
    statements = {m.get('id'): m.get('statement') for m in document['memories'] if isinstance(m, dict)}
    interview = document.get('interview')
    for question in (interview.get('questions') if isinstance(interview, dict) else None) or []:
        if not isinstance(question, dict) or question.get('kind') != 'memory-category':
            continue
        ids = question.get('memory_ids')
        if isinstance(ids, list) and ids and all(isinstance(i, str) and isinstance(statements.get(i), str) for i in ids):
            question['memory_preview'] = [statements[i] for i in ids]


def validate_report(document):
    try:
        from jsonschema import Draft202012Validator
    except ImportError as error:
        raise ValueError('JSON rendering requires jsonschema; install scripts/requirements.txt') from error
    schema = json.loads((Path(__file__).resolve().parent.parent/'schemas/discovery-report.schema.json').read_text())
    fill_memory_previews(document)
    errors = sorted(Draft202012Validator(schema).iter_errors(document), key=lambda e: str(list(e.path)))
    if errors:
        error = errors[0]
        raise ValueError(f"discovery JSON at {'.'.join(map(str,error.path)) or '<root>'}: {error.message}")
    repos = unique(document['repositories'], 'repository')
    evidence = unique(document['evidence'], 'evidence')
    decisions = unique(document['decisions'], 'decision')
    memories = unique(document['memories'], 'memory')
    unique(document['interview']['questions'], 'question')
    unique(document['transitions'], 'transition')
    snapshots = [s for r in document['repositories'] for s in r['snapshots']]
    snapshot_ids = unique(snapshots, 'snapshot')
    snapshot_repo = {s['id']:r['id'] for r in document['repositories'] for s in r['snapshots']}
    def links(record, key, known):
        if not set(record.get(key, [])) <= known:
            raise ValueError(f"{record.get('id', 'record')} has dangling {key}")
    for record in document['evidence']+document['decisions']+document['memories']+document['transitions']:
        if record['repository_id'] not in repos:
            raise ValueError('unknown repository_id')
        links(record,'evidence_ids',evidence)
    for record in snapshots+document['interview']['questions']:
        links(record,'evidence_ids',evidence)
    for memory in document['memories']:
        links(memory,'decision_ids',decisions)
        if not memory['evidence_ids']:
            raise ValueError('memory proposals require evidence')
    memory_by_id={m['id']:m for m in document['memories']}
    for question in document['interview']['questions']:
        links(question,'memory_ids',memories)
        if question['kind']=='memory-category':
            selected=[memory_by_id[mid] for mid in question['memory_ids']]
            if any(m['category_id']!=question['category_id'] for m in selected):
                raise ValueError('memory category mismatch')
            if not set(question.get('memory_decisions', {})) <= set(question['memory_ids']):
                raise ValueError('memory_decisions must name the question\'s own memory_ids')
    for d in document['decisions']:
        links(d,'snapshot_ids',snapshot_ids)
        if any(snapshot_repo[s]!=d['repository_id'] for s in d['snapshot_ids']):
            raise ValueError('decision snapshot belongs to another repository')
        if not d['evidence_ids']:
            raise ValueError('decisions require evidence')
    for t in document['transitions']:
        for key in ('before_snapshot_id','after_snapshot_id'):
            if snapshot_repo.get(t[key]) != t['repository_id']:
                raise ValueError('transition snapshot belongs to another repository or is missing')
        if t['before_snapshot_id']==t['after_snapshot_id']:
            raise ValueError('transition endpoints must differ')
    snapshot_index = {s['id']:s['commit_index'] for s in snapshots}
    for t in document['transitions']:
        if snapshot_index[t['before_snapshot_id']] >= snapshot_index[t['after_snapshot_id']]:
            raise ValueError('transition endpoints must follow history order')
        if not t['evidence_ids']:
            raise ValueError('transitions require evidence')
    filenames=[d['filename'] for d in document['documents']]
    if len(set(filenames))!=len(filenames):
        raise ValueError('duplicate document filenames')
    for repo in document['repositories']:
        nodes=unique(repo['architecture']['nodes'],'architecture node')
        for edge in repo['architecture']['edges']:
            if edge['source'] not in nodes or edge['target'] not in nodes:
                raise ValueError('architecture edge references unknown node')
            links(edge,'evidence_ids',evidence)
        indices=[s['commit_index'] for s in repo['snapshots']]
        if indices != sorted(set(indices)):
            raise ValueError('snapshots must have unique increasing commit indices')
        if document['analysis_status']=='complete':
            count=repo['history']['first_parent_commits']
            if count is None or len(repo['snapshots'])<min(12,count):
                raise ValueError('complete report needs up to 12 analyzed snapshots per repository')
            if count < 1 or not indices or indices[0] != 0 or indices[-1] != count-1:
                raise ValueError('complete report needs first and latest snapshots')
            if repo['snapshots'][-1]['revision'] != repo['revision']:
                raise ValueError('latest snapshot must match repository revision')
            if any(s['status']!='analyzed' or not s['architecture_summary'] or not s['evidence_ids'] for s in repo['snapshots']):
                raise ValueError('complete report contains unanalyzed snapshots')
            pairs={(t['before_snapshot_id'],t['after_snapshot_id']) for t in document['transitions'] if t['repository_id']==repo['id']}
            expected=set(zip([s['id'] for s in repo['snapshots']], [s['id'] for s in repo['snapshots']][1:]))
            if not expected<=pairs:
                raise ValueError('complete report needs every adjacent snapshot transition')
    return document


def load_report(path):
    def pairs(items):
        result={}
        for key,value in items:
            if key in result: raise ValueError('duplicate JSON key: '+key)
            result[key]=value
        return result
    return validate_report(json.loads(Path(path).read_text(),object_pairs_hook=pairs))
