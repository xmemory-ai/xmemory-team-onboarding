#!/usr/bin/env python3
"""Select up to 12 first-parent snapshots using time, commit index and cumulative source churn.

Reads Git objects; does not check out revisions, run product code or infer architecture.
"""
import argparse
import math
import datetime
import json
from pathlib import Path
import subprocess

SOURCE_SUFFIXES = {'.py', '.pyi', '.js', '.jsx', '.ts', '.tsx', '.go', '.rs', '.java', '.kt', '.kts', '.c',
                   '.h', '.cpp', '.hpp', '.cs', '.rb', '.php', '.swift', '.scala', '.sh', '.sql', '.proto',
                   '.tf', '.yml', '.yaml', '.toml', '.json', '.xml'}
EXCLUDED = {'vendor', 'node_modules', '.venv', 'venv', 'dist', 'build', 'generated', 'third_party'}


def source_path(path):
    p = Path(path)
    return not EXCLUDED.intersection(p.parts) and p.suffix.lower() in SOURCE_SUFFIXES and not p.name.endswith(('.lock', '-lock.json'))


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True)


def choose_snapshots(commits, count=12):
    """Bisect the largest uncovered interval in normalized time/index/churn/log-churn space.

    Normalize each coordinate independently. Time uses a monotone envelope because Git
    commit dates can go backwards. Repeated bisection produces multi-scale spacing without
    assuming repository size grows monotonically. Cumulative churn includes deletions.
    """
    if not commits:
        return []
    if len(commits) <= count:
        return list(range(len(commits)))
    times = []
    for c in commits:
        times.append(max(c['timestamp'], times[-1] if times else c['timestamp']))
    time_span = max(1, times[-1] - times[0])
    churn_span = max(1, commits[-1]['cumulative_churn'] - commits[0]['cumulative_churn'])
    coordinates = [(i / (len(commits)-1), (times[i]-times[0])/time_span,
                    (c['cumulative_churn']-commits[0]['cumulative_churn'])/churn_span,
                    math.log1p(c['cumulative_churn']-commits[0]['cumulative_churn'])/math.log1p(churn_span))
                   for i, c in enumerate(commits)]
    selected = {0, len(commits)-1}
    while len(selected) < count:
        intervals = [(a, b) for a, b in zip(sorted(selected), sorted(selected)[1:]) if b-a > 1]
        a, b = max(intervals, key=lambda pair: (sum(coordinates[pair[1]][k]-coordinates[pair[0]][k] for k in range(4)), -pair[0]))
        midpoint = [(coordinates[a][k]+coordinates[b][k])/2 for k in range(4)]
        candidate = min(range(a+1, b), key=lambda i: (sum(abs(coordinates[i][k]-midpoint[k]) for k in range(4)), i))
        selected.add(candidate)
    return sorted(selected)


def plan(repo, ref='HEAD', count=12):
    revision = git(repo, 'rev-parse', '--verify', ref+'^{commit}').strip()
    shallow = git(repo, 'rev-parse', '--is-shallow-repository').strip() == 'true'
    rows = git(repo, 'log', '--first-parent', '--reverse', '--format=%H\t%ct\t%s', revision).splitlines()
    commits = []
    cumulative = 0
    previous = None
    for index, row in enumerate(rows):
        sha, epoch, subject = row.split('\t', 2)
        # NUL paths retain tabs/newlines; --no-renames makes moved code count as changed volume.
        args = ['diff', '--numstat', '-z', '--no-renames', previous, sha] if previous else ['diff-tree', '--root', '--no-commit-id', '-r', '--numstat', '-z', '--no-renames', sha]
        raw = git(repo, *args)
        churn = 0
        for record in raw.split('\0'):
            if not record:
                continue
            added, deleted, path = record.split('\t', 2)
            if source_path(path) and added.isdigit() and deleted.isdigit():
                churn += int(added) + int(deleted)
        cumulative += churn
        commits.append({'revision': sha, 'timestamp': int(epoch), 'date': datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc).isoformat(),
                        'commit_index': index, 'source_churn': churn, 'cumulative_churn': cumulative, 'subject': subject})
        previous = sha
    selected = []
    for ordinal, index in enumerate(choose_snapshots(commits, count), 1):
        item = dict(commits[index])
        tree = git(repo, 'ls-tree', '-r', '-l', '-z', item['revision'])
        source_bytes = source_files = 0
        for record in tree.split('\0'):
            if not record:
                continue
            metadata, path = record.split('\t', 1)
            mode, kind, object_id, size = metadata.split()
            if kind == 'blob' and mode != '120000' and source_path(path):
                source_files += 1; source_bytes += int(size)
        item.update(id=f'S{ordinal:02}',source_files=source_files,source_bytes=source_bytes,
                    selection_reason='Endpoint' if index in (0, len(commits)-1) else 'Adaptive time/index/churn/log-churn interval midpoint',
                    analysis_status='pending')
        selected.append(item)
    return {'repository_path':str(Path(repo).resolve()), 'revision': revision, 'requested_snapshots': count,
            'first_parent_commits': len(commits), 'shallow':shallow,
            'method':'Repeated bisection of normalized first-parent commit index, monotone committer time, cumulative added+deleted source lines and logarithmic cumulative churn. Endpoint-inclusive. Churn is a sampling proxy, not architectural importance or net LOC.',
            'source_scope':{'suffixes':sorted(SOURCE_SUFFIXES),'excluded_directories':sorted(EXCLUDED),'lockfiles':'excluded','binary_changes':'excluded from churn','tests':'included'},
            'limitations':['Shallow history: deepen before claiming full evolution coverage.'] if shallow else [],
            'snapshots':selected}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository',type=Path);parser.add_argument('--ref',default='HEAD')
    parser.add_argument('--count',type=int,default=12);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.count < 2:
        parser.error('--count must be at least 2')
    result=plan(args.repository,args.ref,args.count)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(f"Selected {len(result['snapshots'])} snapshots; source analysis remains pending. {args.output}")


if __name__=='__main__':
    main()
