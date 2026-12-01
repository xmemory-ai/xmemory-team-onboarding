#!/usr/bin/env python3
"""Render a discovery run as one offline HTML file from a validated discovery JSON document (legacy run directories are also readable).

The interactive session server also renders through here, adding its live bridge and the decisions it has saved."""

import argparse
import base64
import datetime
import hashlib
import html
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from report_summary import repository_header, repository_summary
from report_model import load_report
from evolution_view import evolution_markdown


DOCUMENTS = (
    ('briefing.md', 'Briefing'),
    ('interview-guide.md', 'Interview guide'),
    ('interview-notes.md', 'Interview notes'),
    ('team-vocabulary.md', 'Vocabulary'),
    ('repository-inventory.json', 'Repository inventory'),
    ('evidence-index.json', 'Evidence index'),
)

OPTIONAL_DOCUMENTS = (
    ('analysis-method.md', 'Research notes'),
    ('evolution.md', 'Architectural evolution'),
    ('change-history.md', 'Changes and decisions'),
    ('interview-results.json', 'Interview results source'),
    ('interview-transcript.md', 'Transcript source'),
)


def load_interview(run_dir, document=None):
    if document is None:
        path = run_dir / 'interview-results.json'
        if path.exists():
            document = json.loads(path.read_text(encoding='utf-8'))
        else:
            # Older runs retain their original guide; extract its questions without inventing answers.
            guide = (run_dir / 'interview-guide.md').read_text(encoding='utf-8')
            questions = []
            for match in re.finditer(r'^#{1,6}\s+(Q[\w-]+)[^\n]*\n(.*?)(?=^#{1,6}\s|\Z)', guide, re.M | re.S):
                content = match[2].strip()
                prompt = re.search(r'Ask exactly:\s*[“\"](.*?)[”\"](?:\n|$)', content)
                questions.append({'id': match[1], 'prompt': prompt[1] if prompt else content,
                                  'context': content, 'required': True})
            document = {'schema_version': 1, 'questions': questions}
    if not isinstance(document, dict) or document.get('schema_version') != 1 or not isinstance(document.get('questions'), list):
        raise ValueError('interview-results.json requires schema_version 1 and a questions list')
    for key in ('participants', 'date', 'transcript', 'updated_at'):
        document.setdefault(key, '')
        if not isinstance(document[key], str):
            raise ValueError(f'interview {key} must be text')
    transcript_path = run_dir / 'interview-transcript.md' if run_dir is not None else None
    if transcript_path is not None and transcript_path.exists():
        transcript = transcript_path.read_text(encoding='utf-8')
        if document['transcript'] and transcript != document['transcript']:
            raise ValueError('interview transcript differs between JSON and Markdown; reconcile the actual source first')
        document['transcript'] = transcript
    overview = document.setdefault('overview', {'headline': 'Here’s our read.', 'points': []})
    if not isinstance(overview, dict) or not isinstance(overview.get('headline'), str) or not isinstance(overview.get('points'), list) or not all(isinstance(point, str) for point in overview['points']):
        raise ValueError('overview needs a headline and text points')
    seen = set()
    for question in document['questions']:
        if not isinstance(question, dict):
            raise ValueError('interview questions must be objects')
        for key, default in (('required', True), ('control', 'textarea'), ('options', []), ('answer', None),
                             ('kind', 'fact-check'), ('status', 'pending'), ('speaker', ''), ('evidence_ids', []), ('context', ''), ('belief', '')):
            question.setdefault(key, default)
        if not isinstance(question.get('id'), str) or not question['id'] or question['id'] in seen:
            raise ValueError('interview question IDs must be nonempty and unique')
        seen.add(question['id'])
        if not isinstance(question.get('prompt'), str) or not question['prompt'].strip():
            raise ValueError('interview question prompt is required')
        if type(question['required']) is not bool or question['control'] not in ('textarea', 'select', 'multiselect'):
            raise ValueError('question requires a boolean required flag and a supported control')
        for key in ('options', 'evidence_ids'):
            if not isinstance(question[key], list) or not all(isinstance(value, str) for value in question[key]):
                raise ValueError(f'question {key} must be a list of strings')
        if question['control'] != 'textarea' and (not question['options'] or len(set(question['options'])) != len(question['options']) or any(not value.strip() for value in question['options'])):
            raise ValueError('choice controls need unique, nonempty options')
        if question['kind'] not in ('fact-check', 'memory-category'):
            raise ValueError('unknown question kind')
        if question['kind'] == 'memory-category':
            for key in ('category_id', 'proposal', 'scope'):
                if not isinstance(question.get(key), str) or not question[key].strip():
                    raise ValueError(f'memory category requires {key}')
            category_id = 'category:' + question['category_id']
            if category_id in seen:
                raise ValueError('memory category IDs must be unique')
            seen.add(category_id)
            preview = question.setdefault('memory_preview', [text for text in
                [question.get('essential_answer') or question.get('belief')] if text])
            if not isinstance(preview, list) or not all(isinstance(text, str) and text.strip() for text in preview):
                raise ValueError('memory_preview must be a list of nonempty statements')
            question.setdefault('memory_decision', 'pending')
            question.setdefault('comment', '')
            additions = question.setdefault('additions', [])
            if isinstance(additions, str):
                question['additions'] = [additions] if additions.strip() else []
            if not isinstance(question['additions'], list) or any(not isinstance(a, str) or not a.strip() for a in question['additions']):
                raise ValueError('additions must be a list of nonempty strings')
            decisions = question.setdefault('memory_decisions', {})
            if not isinstance(decisions, dict) or any(v not in ('keep', 'skip', 'unsure') for v in decisions.values()):
                raise ValueError('memory_decisions must map memory IDs to keep, skip or unsure')
            if not isinstance(question['comment'], str):
                raise ValueError('category comment must be text')
            decision = question['memory_decision']
            expected = {'pending': (None, 'pending'), 'agree': ('Agree', 'answered'),
                        'disagree': ('Disagree', 'answered'), 'defer': ('Not sure', 'follow-up')}
            if decision not in expected or (question['answer'], question['status']) != expected[decision]:
                raise ValueError('category decision must match explicit answer and status')
            if question['control'] != 'textarea' or question.get('confirmed_belief') or question.get('confirmation'):
                raise ValueError('category retention is separate from factual confirmation')
        answer = question['answer']
        if question['control'] == 'multiselect':
            if answer is not None and (not isinstance(answer, list) or any(value not in question['options'] for value in answer)):
                raise ValueError('multiselect answer must be a list of declared options or null')
        elif answer is not None and not isinstance(answer, str):
            raise ValueError('answer must be text or null')
        elif question['control'] == 'select' and answer not in (None, '') and answer not in question['options']:
            raise ValueError('select answer must be a declared option or null')
        if question['status'] not in ('pending', 'answered', 'follow-up'):
            raise ValueError('unknown interview answer status')
        if question['status'] == 'answered' and not (answer.strip() if isinstance(answer, str) else answer):
            raise ValueError('answered questions must contain an actual answer')
        if not all(isinstance(question[key], str) for key in ('speaker', 'context', 'belief')):
            raise ValueError('question speaker and context must be text')
    return document


def workspace_relative(path):
    """A path relative to the current workspace when it lies inside it; otherwise unchanged."""
    resolved = Path(path).resolve()
    try:
        return str(resolved.relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(resolved)


def evidence_links(records):
    """Map evidence IDs to a short label, summary and an HTTP(S) link when the location is one."""
    links = {}
    for item in records:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        location = str(item.get('location', ''))
        url = str(item.get('url', '')) or location
        if urlsplit(url).scheme.lower() not in ('https', 'http'):
            url = ''
        links[item['id']] = {'label': source_label(location), 'summary': str(item.get('summary') or item.get('source_statement') or ''), 'url': url}
    return links


def evidence_anchor(links):
    """A callable turning an evidence ID into a short link (or label) using the same labels the interview cards use."""
    def render(evidence_id):
        source = links.get(evidence_id)
        if not source:
            return html.escape(str(evidence_id))
        if source['url']:
            return f'<a href="{html.escape(source["url"])}" title="{html.escape(source["summary"])}">{html.escape(source["label"] or evidence_id)}</a>'
        title = html.escape(' · '.join(part for part in (source['label'], source['summary']) if part))
        return f'<span class="evidence-id" title="{title}">{html.escape(str(evidence_id))}</span>'
    return render


def source_label(location):
    """A short human label: 'path @ sha' for a file at a revision, 'PR #n' for a pull request, else the location."""
    if urlsplit(location).scheme.lower() not in ('https', 'http'):
        return location
    path = urlsplit(location).path
    if (match := re.search(r'/pull/(\d+)', path)):
        return 'PR #' + match[1]
    if (match := re.search(r'/blob/([0-9a-f]{7,40})/(.+)', path)):
        return match[2] + ' @ ' + match[1][:7]
    if (match := re.search(r'/commit/([0-9a-f]{7,40})', path)):
        return 'commit ' + match[1][:7]
    return path.lstrip('/') or location


def anchor(filename):
    return filename.rsplit('.', 1)[0]


def inline(text):
    """Render a small Markdown subset; source HTML stays text, never markup."""
    pattern = r'(`[^`\n]+`|\[[^\]\n]+\]\([^\s)]+\)|\*\*[^*\n]+\*\*)'
    pieces = []
    for part in re.split(pattern, text):
        if part.startswith('`') and part.endswith('`'):
            pieces.append('<code>' + html.escape(part[1:-1]) + '</code>')
        elif part.startswith('**') and part.endswith('**'):
            pieces.append('<strong>' + html.escape(part[2:-2]) + '</strong>')
        elif (match := re.fullmatch(r'\[([^\]]+)\]\(([^)]+)\)', part)):
            label, target = match.groups()
            local = next((name for name, _ in DOCUMENTS + OPTIONAL_DOCUMENTS if target == name), None)
            if local:
                target = '#' + anchor(local)
            elif urlsplit(target).scheme.lower() not in ('https', 'http'):
                pieces.append(html.escape(part))
                continue
            pieces.append('<a href="' + html.escape(target, quote=True) + '">' + html.escape(label) + '</a>')
        else:
            pieces.append(html.escape(part))
    return ''.join(pieces)


def markdown(text):
    """Readable headings, tables, lists and code; unsupported syntax remains visible."""
    lines = text.splitlines()
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.startswith('```'):
            code = []
            index += 1
            while index < len(lines) and not lines[index].startswith('```'):
                code.append(lines[index])
                index += 1
            result.append('<pre><code>' + html.escape('\n'.join(code)) + '</code></pre>')
            index += 1
            continue
        if (match := re.match(r'^(#{1,6})\s+(.+)', line)):
            level = min(len(match[1]) + 1, 6)
            result.append(f'<h{level}>' + inline(match[2]) + f'</h{level}>')
            index += 1
            continue
        if line.lstrip().startswith('|') and index + 1 < len(lines) and re.fullmatch(r'[\s|:\-]+', lines[index + 1]):
            rows = []
            while index < len(lines) and lines[index].lstrip().startswith('|'):
                cells = lines[index].strip().strip('|').split('|')
                if not all(re.fullmatch(r'\s*:?-+:?\s*', cell) for cell in cells):
                    tag = 'th' if not rows else 'td'
                    rows.append('<tr>' + ''.join(f'<{tag}>' + inline(cell.strip()) + f'</{tag}>' for cell in cells) + '</tr>')
                index += 1
            result.append('<div class="table-wrap"><table>' + ''.join(rows) + '</table></div>')
            continue
        if (match := re.match(r'^\s*(?:[-*]|\d+\.)\s+(.+)', line)):
            result.append('<p class="list-item"><span aria-hidden="true">•</span> ' + inline(match[1]) + '</p>')
            index += 1
            continue
        paragraph = [line]
        index += 1
        while index < len(lines) and lines[index].strip() and not re.match(r'^(?:#|```|\s*[-*] |\s*\d+\. |\s*\|)', lines[index]):
            paragraph.append(lines[index])
            index += 1
        result.append('<p>' + inline('\n'.join(paragraph)) + '</p>')
    return '\n'.join(result)


def structured(filename, document):
    if isinstance(document, dict) and filename == 'evidence-index.json' and isinstance(document.get('evidence'), list):
        cards = []
        for item in document['evidence']:
            if not isinstance(item, dict):
                break
            title = str(item.get('id', 'Evidence')) + ' · ' + str(item.get('location', item.get('kind', 'Source')))
            provenance = ' · '.join(str(item[key]) for key in ('repository', 'revision', 'date') if item.get(key))
            content = '<h3>' + html.escape(title) + '</h3><p class="meta">' + html.escape(provenance) + '</p>'
            for key in ('source_statement', 'interpretation'):
                if item.get(key):
                    content += '<p>' + html.escape(str(item[key])) + '</p>'
            url = str(item.get('url', ''))
            if urlsplit(url).scheme.lower() in ('https', 'http'):
                content += '<p><a href="' + html.escape(url, quote=True) + '">Open evidence source</a></p>'
            cards.append('<article class="evidence">' + content + '</article>')
        else:
            return ''.join(cards)
    if isinstance(document, dict) and filename == 'repository-inventory.json' and isinstance(document.get('repositories'), list):
        cards = []
        for item in document['repositories']:
            if not isinstance(item, dict):
                break
            content = '<h3>' + html.escape(str(item.get('repository', 'Repository'))) + '</h3>'
            content += '<p>' + html.escape(str(item.get('role', ''))) + '</p>'
            for key in ('revision', 'default_branch', 'visibility'):
                if item.get(key):
                    content += '<p class="meta">' + key.replace('_', ' ').title() + ': ' + html.escape(str(item[key])) + '</p>'
            content += '<details><summary>Coverage and repository details</summary><pre>' + html.escape(json.dumps(item, ensure_ascii=False, indent=2)) + '</pre></details>'
            cards.append('<article class="evidence">' + content + '</article>')
        else:
            return ''.join(cards)
    return '<pre>' + html.escape(json.dumps(document, ensure_ascii=False, indent=2)) + '</pre>'


# xmemory.ai's own marks: its logo (favicon.svg there) beside the header's eyebrow, and its favicon.ico, the same
# mark cropped tight for a browser tab, as each page's icon. Both are kept as the site serves them.
ASSETS = Path(__file__).resolve().parent.parent / 'assets'
LOGO_SVG = ' '.join((ASSETS / 'xmemory-logo.svg').read_text(encoding='utf-8').split())
LOGO_DATA = 'data:image/svg+xml,' + ''.join(f'%{ord(c):02X}' if c in '<>#"% ' else c for c in LOGO_SVG)
FAVICON = f'<link rel="icon" href="data:image/x-icon;base64,{base64.b64encode((ASSETS / "favicon.ico").read_bytes()).decode("ascii")}">'


STYLE = """
:root { color-scheme: dark; --ink:#d6deeb; --muted:#788ca4; --accent:#66bf45; --line:#223041; }
* { box-sizing:border-box; }
body { margin:0; color:var(--ink); background:#0c1520; font:16px/1.65 Inter,system-ui,-apple-system,sans-serif; }
a { color:var(--accent); text-underline-offset:3px; overflow-wrap:anywhere; }
a:focus-visible { outline:3px solid #f97316; outline-offset:4px; }
header { background:#000000; color:#fff; border-bottom:1px solid #223041; padding:32px max(24px,calc((100vw - 1160px)/2)); }
header p { max-width:760px; color:#b7c3d2; }
.eyebrow { display:flex; align-items:center; gap:10px; color:#66bf45; text-transform:uppercase; letter-spacing:.16em; font-size:12px; font-weight:700; }
.eyebrow::before { content:''; width:22px; height:22px; flex:none; background:url("{LOGO_DATA}") center/contain no-repeat; }
h1 { font-size:clamp(24px,3vw,34px); line-height:1.15; margin:14px 0; letter-spacing:-.03em; }
.repository-names { font-size:clamp(22px,3vw,34px); font-weight:750; overflow-wrap:anywhere; }
.repository-names a { color:#66bf45; }
.count-method { margin-top:8px; padding-top:8px; font-size:13px; }
.stat-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:14px; margin:20px 0; }
.stat-grid strong { display:block; font-size:30px; color:var(--accent); }
.stat-grid span { display:block; font-size:13px; line-height:1.4; }
.activity-row { display:grid; grid-template-columns:100px minmax(0,1fr) 36px; gap:12px; align-items:center; margin:8px 0; font-size:13px; }
.bar-track { background:#1b2734; border-radius:5px; overflow:hidden; }
.bar { height:20px; background:#66bf45; border-radius:5px; }
.map-scroll { overflow-x:auto; }
.architecture-map { min-width:620px; width:100%; height:auto; display:block; }
.architecture-map.laid-out { min-width:0; width:auto; max-width:100%; margin:8px auto; }
@media(max-width:600px) { .stat-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.run { font-family:'Fira Code',ui-monospace,monospace; overflow-wrap:anywhere; }
.layout { display:grid; grid-template-columns:165px minmax(0,1fr); gap:32px; max-width:1208px; margin:auto; padding:32px 24px; }
nav { position:sticky; top:24px; align-self:start; }
nav a { display:block; padding:8px 12px; text-decoration:none; border-left:2px solid var(--line); }
nav a:hover { background:#1b2734; border-color:var(--accent); }
main { min-width:0; }
section { scroll-margin-top:24px; background:#121b26; border:1px solid var(--line); border-radius:14px; padding:clamp(20px,3vw,40px); margin-bottom:28px; box-shadow:0 6px 24px #00000059; }
h2 { color:#fff; margin-top:0; font-size:28px; letter-spacing:-.02em; }
h3 { font-size:18px; margin-top:32px; line-height:1.3; }
h4 { font-size:19px; margin-top:28px; }
p { margin:12px 0; overflow-wrap:anywhere; }
.note { border-left:4px solid #66bf45; padding:12px 18px; background:#17222f; margin-bottom:28px; }
.meta { color:var(--muted); font-size:13px; }
header .meta { color:#788ca4; }
.evidence { border-top:1px solid var(--line); padding:8px 0 20px; }
code { font: .88em/1.5 'Fira Code',ui-monospace,SFMono-Regular,monospace; background:#0c1520; padding:2px 5px; border-radius:4px; overflow-wrap:anywhere; }
pre { background:#0c1520; padding:18px; overflow:auto; border-radius:8px; font:13px/1.6 'Fira Code',ui-monospace,monospace; white-space:pre-wrap; overflow-wrap:anywhere; }
pre code { padding:0; }
.table-wrap { overflow:auto; }
table { border-collapse:collapse; width:100%; font-size:14px; }
th,td { border-bottom:1px solid var(--line); padding:12px; text-align:left; vertical-align:top; min-width:100px; }
th { background:#17222f; }
.list-item { padding-left:18px; }
.list-item span { color:var(--accent); margin-left:-16px; }
details { border-top:1px solid var(--line); margin-top:24px; padding-top:12px; }
summary { cursor:pointer; color:var(--accent); font-weight:600; }
label { display:block; font-weight:600; margin:14px 0 6px; }
.question-card details { border-top:0; margin-top:8px; padding-top:0; }
.question-card details textarea { margin-top:8px; }
textarea,input[type="text"],input:not([type]),input[type="date"],select { width:100%; border:1px solid #2c3b4d; border-radius:7px; padding:10px 12px; background:#0c1520; color:var(--ink); font:inherit; }
textarea { resize:vertical; }
textarea:focus,input:focus,select:focus { outline:2px solid var(--accent); outline-offset:2px; }
button { cursor:pointer; background:var(--accent); color:#0c1520; font-weight:600; border:0; border-radius:7px; font:inherit; padding:10px 16px; }
button:hover { background:#82b732; }
button:disabled, button:disabled:hover { background:#2c3b4d; color:#788ca4; cursor:not-allowed; }
.actions { display:flex; flex-wrap:wrap; gap:10px; margin:18px 0; }
.question-card { border-top:1px solid var(--line); padding:8px 0 26px; }
.switcher { border:0; padding:0; margin:12px 0; }
.switcher legend { font-size:13px; color:var(--muted); }
.quick-check button { border:1px solid var(--line); color:var(--accent); background:transparent; padding:7px 12px; }
.quick-check button[aria-pressed="true"] { background:var(--accent); color:#0c1520; }
.quick-check button[aria-pressed="true"].defaulted { background:#1b2734; color:var(--ink); border-color:#505c6a; }
.memory-preview { background:#17222f; border-radius:10px; padding:14px 18px; margin:16px 0; }
.evidence-links { padding-left:22px; }
.workflow-group { margin:14px 0 0; }
.workflow h4 { margin:0 0 4px; font-size:15px; }
.workflow ul { margin:0; padding-left:0; list-style:none; }
.workflow li { margin:8px 0; font-size:15px; line-height:1.55; max-width:72ch; }
.basis { display:inline-block; font-size:11px; text-transform:uppercase; letter-spacing:.08em; padding:1px 6px; border-radius:4px; margin-right:4px; color:#0c1520; background:#788ca4; }
.basis-configured { background:#66bf45; }
.basis-documented { background:#56b5db; }
.basis-observed { background:#cbb92b; }
.basis-unknown { background:#505c6a; }
.evidence-id { border-bottom:1px dotted var(--muted); cursor:help; }
.memory-items { margin:8px 0 0; padding-left:22px; }
.linked { outline:3px solid #66bf45; outline-offset:6px; border-radius:6px; }
table code, table a { white-space:nowrap; overflow-wrap:normal; }
td:first-child, th:first-child { white-space:nowrap; }
.memory-items li { margin:10px 0; }
.item-actions { margin:6px 0 0; gap:6px; }
.contribution { list-style:none; margin-left:-22px; padding:10px 14px; background:#17222f; border-left:4px solid #56b5db; border-radius:6px; }
.contributions:empty { display:none; }
.editor textarea { margin-top:8px; }
button.secondary { background:transparent; color:var(--accent); border:1px solid var(--line); }
.item-actions button { padding:4px 10px; font-size:13px; }
.evidence-links li { margin:4px 0; }
.memory-preview p { margin:0; }
.memory-preview ul { margin:8px 0 0; padding-left:22px; }
.memory-preview details { margin-top:10px; }
.takeaway { padding:12px 16px; background:#17222f; border-radius:8px; }
#deep-dive { margin-bottom:32px; }
.switcher label { display:inline-block; padding:8px 16px; margin:0; }
#next-command { font:13px/1.6 'Fira Code',ui-monospace,monospace; background:#0c1520; }
@media(max-width:800px) { .layout { display:block; } nav { position:static; display:flex; flex-wrap:wrap; margin-bottom:24px; } nav a { font-size:14px; } }
@media print { body { background:white; } header { background:white; color:black; padding:20px; } header p { color:black; } .layout { display:block; padding:0; } nav { display:none; } section { box-shadow:none; break-inside:auto; background:white; color:black; } a { color:inherit; } }
"""
STYLE = STYLE.replace('{LOGO_DATA}', LOGO_DATA)


def interview_panel(config):
    trigger = '/' if config['invocation_prefix'] == 'slash' else '$'
    fallback = trigger + 'xmemory-prepare-memory\n'
    if config.get('team'):
        # JSON strings are YAML strings, so any name the maintainer typed survives the round trip.
        fallback += 'team: ' + config['team'] + '\nteam_name: ' + json.dumps(config.get('team_name') or config['team'], ensure_ascii=False) + '\n'
    fallback += 'run: ' + config['run_path'] + '\n'
    fallback += 'scratch: ' + config['scratch_path'] + '\n'
    fallback += '# enable JavaScript to carry the decisions from this page\n'
    return f'''
<section id="interview-workspace"><h2>What is worth remembering</h2>
<p>Each card is a kind of knowledge. Under it, every concrete thing we propose to remember has its own Keep / Skip / Not sure. The kind’s own buttons set all of them at once. Add what we missed in the note.</p>
<p id="interview-progress" class="meta" role="status"></p>
<div id="question-controls"></div>
<details id="fact-checks"><summary>Things the code could not tell us</summary><div id="fact-check-controls"></div></details>
<details><summary>Transcript and attribution (optional)</summary>
<label for="participants">Who answered? (optional)</label><input id="participants" type="text">
<label for="date">When? (optional)</label><input id="date" type="date">
<label for="transcript">Transcript (optional)</label><textarea id="transcript" rows="6" placeholder="Paste the real conversation here, whenever you have it."></textarea>
<p id="transcript-state" class="meta"></p>
<div class="actions"><button id="download-results" type="button">Download answers</button>
<button id="download-transcript" type="button">Download transcript</button><button id="download-report" type="button">Save this page</button></div>
</details>
<p id="save-status" class="meta" role="status"></p>
<noscript>Enable JavaScript to record choices and copy the command. The report remains readable below.</noscript></section>
<section id="next-step"><h2>Next step</h2>
<p>Step 2 turns these decisions into the team’s memory in xmemory. Copy the command below into your coding agent{', or hand it to the agent serving this session' if config.get('live') else ''}. Step 2 needs xmemcli installed and signed in; it checks that first and says how.</p>
<details><summary>Running step 2 in a different agent?</summary>
<fieldset class="switcher"><legend>Command style</legend>
<label><input type="radio" name="invocation-prefix" value="slash"> /skill</label>
<label><input type="radio" name="invocation-prefix" value="dollar"> $skill</label></fieldset></details>
<div class="actions"><button id="copy-command" type="button">Copy</button>{'<button id="run-step2" type="button" class="secondary" hidden>Run step 2 in the agent</button>' if config.get('live') else ''}</div>
<p id="copy-status" class="meta" role="status"></p>
<label for="next-command">Step 2 command</label>
<textarea id="next-command" rows="12" readonly>{html.escape(fallback)}</textarea>
<p class="meta">Only what you decided or wrote is listed; everything else is pending by default. Nothing is written to the repository from this page.</p></section>'''


def diagram_script():
    """The module that lays component maps out with nodelinkviz: its Wasm inlined as base64, its loader, the drawing.

    nodelinkviz/ holds the two files nodelinkviz's build writes (nodelinkviz.wasm and its wasm-bindgen loader,
    nodelinkviz.js); assets/diagram.js draws. Inlined, the page needs no server and no other file."""
    folder = Path(__file__).resolve().parent.parent
    wasm = base64.b64encode((folder / 'nodelinkviz' / 'nodelinkviz.wasm').read_bytes()).decode('ascii')
    loader = (folder / 'nodelinkviz' / 'nodelinkviz.js').read_text(encoding='utf-8')
    drawing = (folder / 'assets' / 'diagram.js').read_text(encoding='utf-8')
    if '</script' in loader or '</script' in drawing:
        raise ValueError('refusing to inline a script that contains a closing script tag')
    code = f'const NODELINKVIZ_WASM = "{wasm}";\n{loader}\n{drawing}'
    return {'code': code, 'hash': base64.b64encode(hashlib.sha256(code.encode('utf-8')).digest()).decode('ascii')}


def same_questions(left, right):
    """Saved answers apply only to the same question definitions; a regenerated interview starts from its source."""
    fields = ('id', 'prompt', 'belief', 'control', 'options', 'kind', 'category_id', 'proposal',
              'scope', 'context', 'evidence_ids', 'memory_preview', 'memory_ids', 'required')
    shape = lambda interview: [[q.get(key) for key in fields] for q in interview.get('questions', [])]
    return isinstance(left, dict) and isinstance(right, dict) and shape(left) == shape(right)


def render(run_dir, invocation_prefix='dollar', scratch_dir=None, live=None, saved=None):
    """`live` is the session bridge ({mode, port, run_id, token?}); `saved` holds the decisions the session kept."""
    canonical = load_report(run_dir) if run_dir.is_file() else None
    if canonical is not None:
        interview = load_interview(None, canonical['interview'])
        config = {'team': canonical['run'].get('team'), 'team_name': canonical['run'].get('team_name'), 'run_path': canonical['run']['run_path'], 'scratch_path': canonical['run']['scratch_path'],
                  'invocation_prefix': canonical['run']['invocation_prefix'], 'interview': interview,
                  'report_path': str(run_dir.resolve()), 'evidence': evidence_links(canonical['evidence'])}
        inventory = {'repositories': canonical['repositories']}
        source_text = {doc['filename']: doc['content'] for doc in canonical['documents']}
        source_text['evolution.md'] = evolution_markdown(canonical)
        source_text['repository-inventory.json'] = json.dumps(inventory, ensure_ascii=False, indent=2)
        source_text['evidence-index.json'] = json.dumps({'evidence': canonical['evidence']}, ensure_ascii=False, indent=2)
        source_text['interview-results.json'] = json.dumps(interview, ensure_ascii=False, indent=2)
        source_text['interview-transcript.md'] = interview['transcript']
        titles = {doc['filename']: doc['title'] for doc in canonical['documents']}
        titles.update({'evolution.md': 'Architectural evolution', 'repository-inventory.json': 'Repository inventory',
                       'evidence-index.json': 'Evidence index', 'interview-results.json': 'Interview results source',
                       'interview-transcript.md': 'Transcript source'})
        documents = list(titles.items())
        report_directory = run_dir.parent
    else:
        interview = load_interview(run_dir)
        config = {'run_path': workspace_relative(run_dir), 'scratch_path': workspace_relative(scratch_dir or Path('tmp')),
                  'invocation_prefix': invocation_prefix, 'interview': interview}
        inventory = json.loads((run_dir / 'repository-inventory.json').read_text(encoding='utf-8'))
        index = json.loads((run_dir / 'evidence-index.json').read_text(encoding='utf-8'))
        config['evidence'] = evidence_links(index.get('evidence', []) if isinstance(index, dict) else [])
        documents = DOCUMENTS + tuple((name, label) for name, label in OPTIONAL_DOCUMENTS if (run_dir / name).exists())
        source_text = {filename: (run_dir / filename).read_text(encoding='utf-8') for filename, _ in documents}
        report_directory = run_dir
    if saved and same_questions(saved.get('interview'), interview):
        interview = config['interview'] = load_interview(None, saved['interview'])
        config['touched'] = saved.get('touched') or {}
        if saved.get('invocation_prefix') in ('slash', 'dollar'):
            config['invocation_prefix'] = saved['invocation_prefix']
    assets = Path(__file__).resolve().parent.parent / 'assets'
    script = (assets / 'interview.js').read_text(encoding='utf-8')
    digest = base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode('ascii')
    hashes, connect, bridge = f"'sha256-{digest}'", "'none'", ''
    if live:
        config['live'] = live
        # The session knows the team even when discovery.json predates teams.
        config['team'] = config.get('team') or live.get('team')
        config['team_name'] = config.get('team_name') or live.get('team_name')
        # The session is the authority on where its run lives; a slip in discovery.json must not send step 2 elsewhere.
        for key in ('run_path', 'scratch_path'):
            if live.get(key):
                config[key] = live[key]
        bridge_script = (assets / 'live.js').read_text(encoding='utf-8')
        hashes += " 'sha256-" + base64.b64encode(hashlib.sha256(bridge_script.encode('utf-8')).digest()).decode('ascii') + "'"
        port = int(live['port'])
        connect = f'http://127.0.0.1:{port} http://localhost:{port} ws://127.0.0.1:{port} ws://localhost:{port}'
        bridge = f'<script>{bridge_script}</script>'
    sources = []
    for filename, label in documents:
        text = source_text[filename]
        if filename.endswith('.json'):
            parsed = json.loads(text)
            body = structured(filename, parsed)
        else:
            body = markdown(text)
        # Preserve the exact source as well as the readable view, including unsupported Markdown.
        body += '<details><summary>Original source: ' + filename + '</summary><pre>' + html.escape(text) + '</pre></details>'
        sources.append(f'<section id="{anchor(filename)}"><h2>{label}</h2>{body}</section>')
    navigation = '<a href="#our-read">What we found</a><a href="#interview-workspace">Worth remembering</a><a href="#next-step">Next step</a><a href="#deep-dive">Sources</a>'
    repositories = inventory.get('repositories', []) if isinstance(inventory, dict) else []
    repositories = [repo for repo in repositories if isinstance(repo, dict)]
    if repositories:
        navigation = '<a href="#repository-overview">Repository</a>' + navigation
    overview = interview['overview']
    points = overview['points']
    if not points:
        repositories = inventory.get('repositories', []) if isinstance(inventory, dict) else []
        points = [str(repo.get('repository', 'Repository')) + ': ' + str(repo.get('role', 'See the briefing for what we found.')) for repo in repositories if isinstance(repo, dict)][:4]
    intro = '<section id="our-read"><h2>What we found</h2>'
    intro += ''.join('<p class="takeaway">' + html.escape(point) + '</p>' for point in points) + '</section>'
    headline = html.escape(overview['headline'])
    summary = repository_summary(repositories, evidence_anchor(config['evidence']))
    diagram_tag = ''
    if 'data-nodelinkviz=' in summary:
        # Only a page with a component map carries nodelinkviz, and only its CSP allows Wasm.
        diagram = diagram_script()
        hashes += f" 'sha256-{diagram['hash']}' 'wasm-unsafe-eval'"
        diagram_tag = f'<script type="module">{diagram["code"]}</script>'
    run_name = html.escape(report_directory.name)
    generated = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; script-src {hashes}; connect-src {connect}; base-uri 'none'; form-action 'none'">
{FAVICON}<title>{html.escape(" · ".join(str(repo.get("repository", "Repository")) for repo in repositories)) or "Repository discovery"} · {run_name}</title><style>{STYLE}</style></head>
<body><header><div class="eyebrow">xmemory · Analyze repositories{html.escape(" · " + (config.get("team_name") or config["team"])) if config.get("team") else ""}</div>{repository_header(repositories)}<h1>{headline}</h1>
<p>Our reading of the code and pull requests. Nothing below is approved until you say so.</p></header>
<div class="layout"><nav aria-label="Report sections">{navigation}</nav><main>
{'<section id="live-session" class="note" role="status"></section>' if live else ''}{summary}{intro}{interview_panel(config)}
<details id="deep-dive"><summary>Sources, reasoning and the full interview guide</summary>
<p class="meta">Run {run_name} · Rendered {generated}.</p>
{''.join(sources)}</details></main></div>
<script id="interview-data" type="application/json">{json.dumps(config, ensure_ascii=False).replace('<', chr(92) + 'u003c')}</script>
<script>{script}</script>{bridge}{diagram_tag}</body></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Validated discovery.json; legacy run directory accepted for migration.')
    parser.add_argument('--output', type=Path, help='Defaults to report.html beside the JSON input.')
    parser.add_argument('--invocation-prefix', choices=('slash', 'dollar'), default='dollar',
                        help='Match the prefix used to invoke step 1; dollar is the fallback if unknown.')
    parser.add_argument('--scratch-dir', type=Path, default=Path('tmp'),
                        help='Actual ignored scratch directory used for this run (shown in the handoff).')
    args = parser.parse_args()
    run_dir = args.input.resolve()
    try:
        report = render(run_dir, args.invocation_prefix, args.scratch_dir)
    except (OSError, ValueError) as error:
        parser.exit(1, f'Cannot render discovery report: {error}\n')
    output_dir = run_dir.parent if run_dir.is_file() else run_dir
    destination = args.output.resolve() if args.output else output_dir / 'report.html'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent, prefix='.report-', suffix='.html', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(report)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(destination)


if __name__ == '__main__':
    main()
