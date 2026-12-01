#!/usr/bin/env python3
"""Render a step 2 run as one offline HTML page: the seed entries, the proposed schema with a Copy schema button, the xmemcli commands that validate and create an instance from the XMD export, readiness, and the step 1 report as sections of the same page."""
import argparse
import base64
import datetime
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'xmemory-analyze-repos' / 'scripts'))
from render_report import markdown, STYLE, render as render_step1  # noqa: E402  (shared renderer)

SCRIPT = """'use strict';
(() => {
  for (const [button, source, status] of [['copy-schema', 'schema-text', 'copy-status'], ['copy-create', 'create-text', 'create-status']]) {
    const node = document.getElementById(button);
    if (!node) continue;
    node.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(document.getElementById(source).textContent);
        document.getElementById(status).textContent = 'Copied.';
      } catch {
        document.getElementById(status).textContent = 'The browser refused clipboard access; copy the text from the box.';
      }
    });
  }
})();"""


ID_PATTERN = re.compile(r'\b([MQ]\d{2})\b')


def link_ids(rendered_html, known_ids):
    """Turn M01/Q01 identifiers in already-escaped HTML into links to the embedded step 1 report's anchors.

    Browsers refuse to navigate between local files, so the step 1 page is embedded below rather than linked."""
    return ID_PATTERN.sub(lambda m: f'<a href="#{m[1]}">{m[1]}</a>' if m[1] in known_ids else m[1], rendered_html)


def embedded_step1(step1_run):
    """The step 1 report rendered from its discovery.json, taken apart so it can join this page.

    Returns its main content (the sections), its navigation links, its script tags, their hashes, and the
    proposal and question ids it defines. It is rendered by step 1's own renderer, so it is the same interactive
    report (Keep / Skip / Not sure, the copy command, the anchors per proposal), without a second page header."""
    discovery_path = Path(step1_run) / 'discovery.json'
    if not step1_run or not discovery_path.exists():
        return {'main': '', 'nav': '', 'scripts': '', 'hashes': [], 'ids': set()}
    page = render_step1(discovery_path)
    main = re.search(r'<main>(.*)</main>', page, re.S)[1]
    nav = re.search(r'<nav[^>]*>(.*?)</nav>', page, re.S)[1]
    scripts = ''.join(re.findall(r'<script[^>]*>.*?</script>', page[page.index('</main>'):], re.S))
    # Every source the step 1 page allows: its scripts' hashes and, for nodelinkviz's Wasm, 'wasm-unsafe-eval'.
    hashes = re.search(r"script-src ([^;]+);", page)[1].split()
    discovery = json.loads(discovery_path.read_text(encoding='utf-8'))
    ids = {m['id'] for m in discovery.get('memories', [])} | {q['id'] for q in discovery.get('interview', {}).get('questions', [])}
    return {'main': main, 'nav': nav, 'scripts': scripts, 'hashes': hashes, 'ids': ids}


def split_front_matter(text):
    """(metadata dict, body) of a Markdown entry with a YAML front matter block; metadata is {} without one."""
    match = re.match(r'---\n(.*?)\n---\n?(.*)', text, re.S)
    if not match:
        return {}, text
    try:
        import yaml
        metadata = yaml.safe_load(match[1])
    except ImportError:
        metadata = {'front_matter': match[1]}
    return (metadata if isinstance(metadata, dict) else {}), match[2]


def field_value(value):
    """One front-matter value as escaped HTML: evidence records become links, lists stay readable."""
    if isinstance(value, dict) and 'location' in value:
        label = html.escape(str(value.get('id') or value.get('kind') or 'source'))
        location = str(value['location'])
        link = f'<a href="{html.escape(location)}">{label}</a>' if location.startswith(('http://', 'https://')) else f'{label} <code>{html.escape(location)}</code>'
        return link + (f' ({html.escape(str(value["kind"]))})' if value.get('kind') and value.get('id') else '')
    if isinstance(value, dict):
        return ', '.join(f'{html.escape(str(k))}: {field_value(v)}' for k, v in value.items())
    if isinstance(value, list):
        return ', '.join(field_value(v) for v in value) if value else '<span class="meta">none</span>'
    return html.escape(str(value))


HEADLINE_FIELDS = ('id', 'title', 'kind', 'adoption', 'confidence', 'source_proposal', 'source_decision')


def seed_entries(run_dir, model, known_ids):
    """The seed entries under examples/ as cards: the entry text in full, its identity and provenance, and its fields.

    Entries written from kept proposals come first, in the order knowledge-model.yaml proposes them."""
    examples = run_dir / 'examples'
    if not examples.is_dir():
        return '', 0
    proposed_order = [str(e.get('id')) for e in (model.get('entries_proposed') or []) if isinstance(e, dict)]
    cards = []
    for path in sorted(examples.glob('*.md')):
        if path.name.lower() == 'readme.md':
            continue
        metadata, body = split_front_matter(path.read_text(encoding='utf-8'))
        source = str(metadata.get('source_proposal') or metadata.get('source_decision') or '')
        rank = proposed_order.index(source) if source in proposed_order else len(proposed_order)
        facts = [f'<code>{html.escape(str(metadata.get("id", path.stem)))}</code>']
        for key in ('kind', 'adoption', 'confidence'):
            if metadata.get(key):
                facts.append(f'{key} {html.escape(str(metadata[key]))}')
        if source:
            facts.append('from ' + (f'<a href="#{html.escape(source)}">{html.escape(source)}</a>' if source in known_ids else html.escape(source)))
        if metadata.get('synthetic'):
            facts.append('synthetic')
        rows = ''.join(f'<tr><th>{html.escape(str(key))}</th><td>{field_value(value)}</td></tr>' for key, value in metadata.items() if key not in HEADLINE_FIELDS)
        fields = f'<details><summary>Fields</summary><div class="table-wrap"><table class="fields">{rows}</table></div></details>' if rows else ''
        cards.append((rank, path.name, f'<article class="entry" id="entry-{html.escape(path.stem)}"><h3>{html.escape(str(metadata.get("title", path.stem)))}</h3>'
                      f'<p class="entry-facts">{" · ".join(facts)} · <code>examples/{html.escape(path.name)}</code></p>{link_ids(markdown(body.strip()), known_ids)}{fields}</article>'))
    cards.sort(key=lambda card: card[:2])
    return ''.join(card[2] for card in cards), len(cards)


def candidate_rows(candidates, known_ids):
    """The undecided and excluded proposals as one table, each id linking to its card in the step 1 report."""
    rows = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        cid = str(c.get('id', ''))
        rows.append(f'<tr><td>{link_ids(html.escape(cid), known_ids)}</td><td>{html.escape(str(c.get("kind", "")))}</td><td class="wrap">{html.escape(str(c.get("title", "")))}</td>'
                    f'<td>{html.escape(str(c.get("interview_decision", c.get("status", ""))))}</td></tr>')
    return ''.join(rows)


def workspace_relative(run_dir):
    """The run directory relative to the coordinating workspace (the parent of output/), or its name."""
    parts = run_dir.parts
    return '/'.join(parts[parts.index('output'):]) if 'output' in parts else run_dir.name


def target_origin(run_dir):
    """Where the run's instances go, and why: the origin instance.py recorded (the one the maintainer confirmed),
    else what instance.py would suggest (XMEM_API_URL, the .xmemrc.json origin, xmemory-deployment.json)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import xmemory_origin
    try:
        recorded = xmemory_origin.normalize(json.loads((run_dir / 'instance.json').read_text(encoding='utf-8')).get('api_url'))
    except (FileNotFoundError, ValueError, AttributeError):
        recorded = None
    if recorded:
        return {'api_url': recorded, 'source': 'instance.json'}
    return xmemory_origin.suggest(run_dir)


def recorded_instances(run_dir):
    """What instance.py recorded: the instances this run created, their batches and probes, as an HTML table."""
    try:
        state = json.loads((run_dir / 'instance.json').read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return ''
    rows = []
    for role in ('trial', 'final'):
        instance = (state.get('instances') or {}).get(role)
        if not isinstance(instance, dict):
            continue
        batches = instance.get('batches') or []
        probes = instance.get('probes') or []
        sent = sum(b.get('mutations', 0) for b in batches)
        status = 'deleted ' + instance['deleted_at'] if instance.get('deleted_at') else ('seeded' if instance.get('seeded') else 'created')
        console = instance.get('console_url')
        identifier = html.escape(str(instance.get('id')))
        if console:
            identifier = f'<a href="{html.escape(console)}">{identifier}</a>'
        rows.append(f'<tr><td>{role}</td><td>{html.escape(str(instance.get("name")))}</td><td><code>{identifier}</code></td>'
                    f'<td>{html.escape(status)}</td><td>{len(batches)} writes, {sent} mutations'
                    f'{", " + str(instance["dropped"]) + " not stored" if instance.get("dropped") else ""}</td>'
                    f'<td>{sum(1 for p in probes if p.get("ok"))} of {len(probes)} answered</td></tr>')
    validations = state.get('validations') or []
    passed = sum(1 for v in validations if v.get('ok'))
    lead = f'<p>Schema validated {passed} of {len(validations)} attempts (each kept under <code>schema-iterations/</code>).</p>' if validations else ''
    if not rows:
        return lead
    return (lead + '<table><thead><tr><th>Role</th><th>Name</th><th>Instance</th><th>State</th><th>Seed sent</th><th>Probes</th></tr></thead><tbody>'
            + ''.join(rows) + '</tbody></table>')


def instance_name(run_dir, model, manifest):
    """The team's instance name: the one already created, else the team's name as typed, else the model's."""
    try:
        final = json.loads((run_dir / 'instance.json').read_text(encoding='utf-8'))['instances']['final']['name']
        if final:
            return str(final)
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    team = manifest.get('team_name') or manifest.get('team') if isinstance(manifest, dict) else None
    if team:
        return f'{team} memory'
    return str((model.get('proposal') or {}).get('name') or run_dir.name) if isinstance(model, dict) else run_dir.name


def instance_block(run_dir, model, manifest=None):
    """The xmemcli steps that validate the XMD export, test it on a trial instance and create and seed the team's instance."""
    schema = run_dir / 'xmd-schema.yml'
    if not schema.exists():
        return ''
    run = workspace_relative(run_dir)
    name = shlex.quote(instance_name(run_dir, model, manifest or {}))
    seed_dir = run_dir / 'seed'
    batches = sorted(seed_dir.glob('*.json')) if seed_dir.is_dir() else []
    mutations = sum(len(json.loads(b.read_text(encoding='utf-8'))) for b in batches)
    origin = target_origin(run_dir)
    url = shlex.quote(origin['api_url'])
    first = (f'Sign xmemcli in at {origin["api_url"]} with your own account (skip it when check says it is signed in there)',
             f'uvx xmemcli@latest --api-url {url} auth login')
    tool = 'python3 .skills/xmemory-prepare-memory/scripts/instance.py'
    steps = [first,
             ('Check xmemcli and the key; this records the origin for every later command of the run', f'{tool} --api-url {url} check "{run}"'),
             ('Validate the schema', f'{tool} validate "{run}"')]
    if batches:
        steps += [(f'Test it on a trial instance: {mutations} records and links in {len(batches)} writes, objects before relations',
                   f'{tool} create "{run}" --role trial --name {name}\n{tool} seed "{run}" --role trial\n{tool} probe "{run}" --role trial "<a question the seed answers>"'),
                  ("Create and seed the team's instance from the tested schema",
                   f'{tool} create "{run}" --role final --name {name}\n{tool} seed "{run}" --role final\n{tool} probe "{run}" --role final "<a question the seed answers>"'),
                  ('Remove the trial instance (xmemcli asks you to type yes)', f'{tool} delete-trial "{run}"')]
    else:
        steps.append(('Create the instance', f'{tool} create "{run}" --role final --name {name} --untested'))
    command = '\n\n'.join(f'# {title}\n{text}' for title, text in steps)
    why = {'instance.json': 'the origin this run recorded in <code>instance.json</code>, the one confirmed for it',
           '.xmemrc.json': 'where xmemcli in this workspace last signed in (<code>.xmemrc.json</code>)',
           'xmemory-deployment.json': '<code>xmemory-deployment.json</code> in the workspace',
           'XMEM_API_URL': 'the exported <code>XMEM_API_URL</code>'}.get(origin['source'], "xmemcli's default")
    where = f'These commands target <code>{html.escape(origin["api_url"])}</code>: {why}. Another origin is another <code>--api-url</code> in the first two; every later command reuses what <code>check</code> recorded. '
    note = where + ('<code>instance.py</code> runs <code>xmemcli</code> and records every validation, instance, batch and probe in <code>instance.json</code>; '
                    'the final instance is created only from a schema and seed the trial instance took whole and answered from. A failed batch stops the run, and the next <code>seed</code> resumes there. '
                    '<code>XMEMCLI</code> replaces <code>uvx xmemcli@latest</code> when another build should run.')
    return (f'<section id="instance"><h2>Create and seed the instance</h2>'
            f'<p>The schema also exists as <code>xmd-schema.yml</code>, the XMD form that <code>xmemcli</code> validates and creates instances from. '
            f'The agent runs these steps from the workspace root; they are here to rerun or resume by hand.</p>'
            f'{recorded_instances(run_dir)}'
            f'<div class="actions"><button id="copy-create" type="button">Copy commands</button></div><p id="create-status" class="meta" role="status"></p>'
            f'<pre id="create-text">{html.escape(command)}</pre>'
            f'<p class="meta">{note} The XMD file is an export of the neutral model: lists become comma-separated strings and aliases become Term rows.</p></section>')


def section_of(text, heading):
    """The body of one '## heading' section of a Markdown document, or ''."""
    match = re.search(r'^## ' + re.escape(heading) + r'\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    return match[1].strip() if match else ''


def render(run_dir):
    run_dir = Path(run_dir)
    model_path = run_dir / 'knowledge-model.yaml'
    design = (run_dir / 'design.md').read_text(encoding='utf-8')
    readiness = (run_dir / 'readiness.md').read_text(encoding='utf-8')
    validation = (run_dir / 'validation.md').read_text(encoding='utf-8')
    manifest = json.loads((run_dir / 'input-manifest.json').read_text(encoding='utf-8'))
    schema = model_path.read_text(encoding='utf-8')
    try:
        import yaml
        model = yaml.safe_load(schema)
    except ImportError:
        model = {}
    step1 = manifest.get('step1_run', '')
    step1_page = embedded_step1(step1)
    known_ids = step1_page['ids']
    repos = ' · '.join(manifest.get('repository_revisions', {}).keys()) or 'Repository'
    model = model if isinstance(model, dict) else {}
    kinds = [k for k in model.get('entry_kinds', []) if isinstance(k, dict)]
    entries = model.get('entries_proposed', []) or []
    candidates = model.get('candidates', []) or []
    exclusions = model.get('exclusions', []) or []
    verdict = re.search(r'\*\*Verdict: ([^*]+)\*\*', readiness)
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode('utf-8')).digest()).decode('ascii')
    script_src = ' '.join([f"'sha256-{digest}'"] + step1_page['hashes'])
    kind_rows = ''.join(f'<tr><td><code>{html.escape(str(k.get("kind", "")))}</code></td><td class="wrap">{html.escape(str(k.get("purpose", "")))}</td><td><code>{html.escape(str(k.get("identity", "")))}</code></td></tr>' for k in kinds)
    seeds, seed_count = seed_entries(run_dir, model, known_ids)
    instance_html = instance_block(run_dir, model, manifest)
    instance_nav = '<a href="#instance">Create and seed</a>' if instance_html else ''
    readme = run_dir / 'examples' / 'README.md'
    seed_intro = markdown(readme.read_text(encoding='utf-8')) if readme.exists() else ''
    what = section_of(design, 'What this layer adds, and what it does not')
    why_kinds = section_of(design, 'Entry kinds and why five') or section_of(design, 'Entry kinds')
    retrieval = section_of(design, 'Searchable without loading the corpus')
    generated = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    stats = [(seed_count, 'Seed entries'), (len(kinds), 'Entry kinds'), (len(candidates), 'Candidates'), (len(exclusions), 'Never stored')]
    stat_grid = ''.join(f'<div><strong>{n}</strong><span>{html.escape(label)}</span></div>' for n, label in stats)
    candidates_block = ''
    if candidates:
        candidates_block = (f'<details><summary>Candidates not yet in the seed ({len(candidates)}): proposals the interview left undecided or excluded</summary>'
                            f'<div class="table-wrap"><table><tr><th>ID</th><th>Kind</th><th>Title</th><th>Decision</th></tr>{candidate_rows(candidates, known_ids)}</table></div></details>')
    step1_nav = f'<span class="nav-group">Step 1 report</span>{step1_page["nav"]}' if step1_page['main'] else ''
    step1_block = ''
    if step1_page['main']:
        step1_block = (f'<section id="step1" class="step1-divider"><h2>Step 1 report</h2><p>What step 1 found and asked, carried here unchanged from <code>{html.escape(step1)}</code> '
                       'so the proposal and question IDs above resolve. The interview controls still work: decisions made here produce the same command as the step 1 page.</p></section>'
                       + step1_page['main'])
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src {script_src}; base-uri 'none'; form-action 'none'">
<title>{html.escape(repos)} · memory schema · {html.escape(run_dir.name)}</title><style>{STYLE}
#schema-text {{ max-height: 70vh; }}
td.wrap {{ white-space: normal; }}
.entry {{ border:1px solid var(--line); border-radius:10px; padding:18px 22px; margin:18px 0; background:#17222f; }}
.entry h3 {{ margin:0 0 6px; }}
.entry-facts {{ margin:0 0 12px; font-size:14px; color:var(--muted); }}
.entry details {{ margin-top:8px; }}
.entry table.fields th {{ text-align:left; white-space:nowrap; vertical-align:top; font-weight:600; color:var(--muted); }}
.nav-group {{ display:block; margin:16px 12px 4px; font-size:11px; text-transform:uppercase; letter-spacing:.14em; color:var(--muted); }}
.step1-divider {{ background:#1b2734; border-color:#2c3b4d; }}
</style></head>
<body><header><div class="eyebrow">xmemory · Prepare memory{html.escape(" · " + str(manifest.get("team_name") or manifest["team"])) if manifest.get("team") else ""}</div><div class="repository-names">{html.escape(repos)}</div>
<h1>Proposed memory seed and schema</h1>
<p>A proposal for human review, built from <a href="#step1">the step 1 report</a>, which continues below the design. Nothing here is approved.</p></header>
<div class="layout"><nav aria-label="Report sections"><a href="#overview">Overview</a><a href="#seed">Seed entries</a><a href="#schema">The schema</a>{instance_nav}<a href="#readiness">Readiness</a><a href="#details">Details</a>{step1_nav}</nav><main>
<section id="overview"><h2>At a glance</h2>
<p class="meta">Readiness: {html.escape(verdict[1] if verdict else "see readiness.md")} · Step 1 run <code>{html.escape(step1)}</code> · Proposal and question IDs (M01, Q01…) open that card in the step 1 report below.</p>
<div class="stat-grid">{stat_grid}</div>
{markdown(what)}
</section>
<section id="seed"><h2>Seed entries</h2>
<p>What the memory would hold on day one, written out in full. Each entry is one file under <code>examples/</code> in this run, shaped by the schema below.</p>
{seed_intro}{seeds}{candidates_block}</section>
<section id="schema"><h2>The schema</h2>
{markdown(why_kinds)}
<div class="table-wrap"><table><tr><th>Kind</th><th>Purpose</th><th>Identity</th></tr>{kind_rows}</table></div>
{markdown(retrieval)}
<div class="actions"><button id="copy-schema" type="button">Copy schema</button></div>
<p id="copy-status" class="meta" role="status"></p>
<pre id="schema-text">{link_ids(html.escape(schema), known_ids)}</pre>
<p class="meta">The schema is <code>knowledge-model.yaml</code> in this run: a technology-neutral proposal, not a vendor format or an executable service.</p></section>
{instance_html}
<section id="readiness"><h2>Readiness</h2>{link_ids(markdown(readiness.split(chr(10), 1)[1] if readiness.startswith('# ') else readiness), known_ids)}</section>
<details id="details"><summary>Details: the full design and validation</summary>
<p class="meta">Run {html.escape(run_dir.name)} · Rendered {generated}.</p>
<section id="design"><h2>Design</h2>{link_ids(markdown(design), known_ids)}</section>
<section id="validation"><h2>Validation</h2>{link_ids(markdown(validation), known_ids)}</section>
</details>
{step1_block}</main></div>
{step1_page['scripts']}
<script>{SCRIPT}</script></body></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path, help='The step 2 run directory holding knowledge-model.yaml, design.md, readiness.md, validation.md and input-manifest.json.')
    parser.add_argument('--output', type=Path, help='Defaults to report.html inside the run directory.')
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    try:
        page = render(run_dir)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.exit(1, f'Cannot render design report: {error}\n')
    destination = args.output.resolve() if args.output else run_dir / 'report.html'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent, prefix='.report-', suffix='.html', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(page)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(destination)


if __name__ == '__main__':
    main()
