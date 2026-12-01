"""Readable projections of typed historical findings; no analysis happens here."""


def evolution_markdown(report):
    lines=['# Architectural evolution', '', 'Analysis status: '+report['analysis_status']+'.', '']
    lines += ['- '+note for note in report['coverage_notes']]
    for repo in report['repositories']:
        lines += ['', '## '+repo['repository'], '', repo['history']['sampling_method'], '',
                  '| Snapshot | Date | Commit | Source files / bytes | Analysis |',
                  '| --- | --- | --- | --- | --- |']
        for s in repo['snapshots']:
            lines.append(f"| {s['id']} | {s['date']} | {s['revision'][:12]} | {s['source_files']} / {s['source_bytes']} | {s['status']} |")
        for s in repo['snapshots']:
            if s['architecture_summary']:
                lines += ['',s['id']+': '+s['architecture_summary']]
        for t in report['transitions']:
            if t['repository_id']==repo['id']:
                lines += ['',f"### {t['before_snapshot_id']} → {t['after_snapshot_id']}"]+['- '+c for c in t['changes']]+['Evidence: '+', '.join(t['evidence_ids'])]
    lines += ['', '## Decisions and future-change constraints']
    for d in report['decisions']:
        lines += ['', '### '+d['id']+' — '+d['title'], 'Status: '+d['status']+'; confidence: '+d['confidence']+'.',
                  'Before: '+d['before'],'After: '+d['after'],'Why: '+d['rationale'],
                  'Alternatives: '+'; '.join(d['alternatives']), 'Future change: '+d['future_change_rule'],
                  'Exceptions: '+'; '.join(d['exceptions']),'Evidence: '+', '.join(d['evidence_ids'])]
    return '\n'.join(lines)+'\n'
