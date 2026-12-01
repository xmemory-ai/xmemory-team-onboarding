"""Offline repository identity, measured activity and a small evidence-linked map."""

import html
import json
from urllib.parse import urlsplit


def esc(value):
    return html.escape(str(value), quote=True)


def number(value):
    return f'{value:,}' if type(value) is int and value >= 0 else 'Not measured'


def repository_header(repositories):
    titles = []
    for repo in repositories:
        name = esc(repo.get('repository', 'Repository'))
        url = repo.get('url', '')
        if isinstance(url, str) and urlsplit(url).scheme in ('http', 'https'):
            name = f'<a href="{esc(url)}">{name} ↗</a>'
        titles.append(name)
    return '<div class="repository-names">' + '<br>'.join(titles) + '</div>' if titles else ''


def architecture_map(graph, key):
    """Render a small layered component sketch, not an inferred call graph."""
    nodes, edges = graph.get('nodes', []), graph.get('edges', [])
    if not nodes:
        return ''
    if len(nodes) > 12 or len(edges) > 20:
        raise ValueError('overview map needs at most 12 nodes and 20 edges; put detail in the briefing')
    positions = {}
    slots = set()
    for node in nodes:
        node_id = node.get('id')
        col, row = node.get('column'), node.get('row')
        if not isinstance(node_id, str) or not node_id or node_id in positions:
            raise ValueError('architecture nodes need unique IDs')
        if type(col) is not int or type(row) is not int or not 0 <= col <= 3 or not 0 <= row <= 3 or (col, row) in slots:
            raise ValueError('architecture nodes need unique grid slots, columns/rows 0–3')
        slots.add((col, row))
        positions[node_id] = (20 + col * 280, 20 + row * 130)
    width = max(x for x, y in positions.values()) + 240
    height = max(y for x, y in positions.values()) + 95
    title_id = f'map-title-{key}'
    # The sketch below is what a page without Wasm shows; nodelinkviz lays the same cards out cleanly in the browser
    # from this attribute (see assets/diagram.js).
    spec = {'title': graph.get('title', 'Component map'),
            'nodes': [{'id': n['id'], 'label': n.get('label', n['id']), 'detail': n.get('detail', '')} for n in nodes],
            'edges': [{'source': e.get('source'), 'target': e.get('target'), 'label': str(e.get('label', 'relates to'))} for e in edges]}
    out = [f'<div class="map-scroll" data-nodelinkviz="{esc(json.dumps(spec, ensure_ascii=False))}"><svg class="architecture-map" viewBox="0 0 {width} {height}" role="img" aria-labelledby="{title_id}">',
           f'<title id="{title_id}">{esc(graph.get("title", "Component map"))}. Arrows are explained in the relationship list below.</title>',
           f'<defs><marker id="arrow-{key}" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="#66bf45"/></marker></defs>']
    descriptions = []
    labels = {n['id']: n.get('label', n['id']) for n in nodes}
    for edge in edges:
        source, target = edge.get('source'), edge.get('target')
        if source not in positions or target not in positions:
            raise ValueError('architecture edge references an unknown node')
        x, y = positions[source]; tx, ty = positions[target]
        if tx > x:
            x += 220; y += 35; ty += 35
        elif tx < x:
            tx += 220; y += 35; ty += 35
        else:
            x += 110; tx += 110
            if ty > y: y += 70
            else: ty += 70
        label = str(edge.get('label', 'relates to'))
        out.append(f'<path d="M{x},{y} L{tx},{ty}" stroke="#66bf45" stroke-width="2" fill="none" marker-end="url(#arrow-{key})"><title>{esc(label)}</title></path>')
        descriptions.append(f'<li>{esc(labels[source])} → <strong>{esc(label)}</strong> → {esc(labels[target])} <span class="meta">{esc(", ".join(edge.get("evidence_ids", [])))}</span></li>')
    for node in nodes:
        x, y = positions[node['id']]
        out.append(f'<rect x="{x}" y="{y}" width="220" height="70" rx="10" fill="#17222f" stroke="#56b5db"/>')
        out.append(f'<text x="{x+110}" y="{y+29}" text-anchor="middle" font-size="16" fill="#d6deeb">{esc(node.get("label", node["id"]))}</text>')
        out.append(f'<text x="{x+110}" y="{y+51}" text-anchor="middle" font-size="12" fill="#788ca4">{esc(node.get("detail", ""))}</text>')
    out += ['</svg></div>', '<details><summary>Read the connections and evidence</summary><ul>' + ''.join(descriptions) + '</ul></details>']
    return ''.join(out)


WORKFLOW_GROUPS = (('review', 'Review and merge'), ('checks', 'Checks and verification'), ('release', 'Release and rollout'))
BASIS_LABEL = {'configured': 'configured', 'documented': 'documented', 'observed': 'observed', 'unknown': 'unknown'}


def workflow_block(workflow, evidence_html):
    """How changes land: each statement with its basis (configured, documented, observed, unknown) and evidence."""
    if not isinstance(workflow, dict) or not any(workflow.get(key) for key, _ in WORKFLOW_GROUPS):
        return ''
    out = ['<h3>How changes land here</h3><p class="meta">What the rulesets, the contribution docs and the sampled pull requests say. Each line is labelled by where it comes from; the interview below asks whether this is how it really works.</p><div class="workflow">']
    for key, title in WORKFLOW_GROUPS:
        items = workflow.get(key) or []
        if not items:
            continue
        out.append(f'<div class="workflow-group"><h4>{esc(title)}</h4><ul>')
        for item in items:
            basis = str(item.get('basis', 'unknown'))
            if basis not in BASIS_LABEL:
                raise ValueError('workflow basis must be configured, documented, observed or unknown')
            refs = ' '.join(evidence_html(e) for e in item.get('evidence_ids', []))
            out.append(f'<li><span class="basis basis-{basis}">{BASIS_LABEL[basis]}</span> {esc(item.get("statement", ""))}' + (f' <span class="meta">{refs}</span>' if refs else '') + '</li>')
        out.append('</ul></div>')
    out.append('</div>')
    return ''.join(out)


def repository_summary(repositories, evidence_html=None):
    if not repositories:
        return ''
    out = ['<section id="repository-overview"><h2>The repository, at a glance</h2>']
    for index, repo in enumerate(repositories):
        history = repo.get('history', {})
        stats = repo.get('stats', {})
        out.append('<article>')
        if len(repositories) > 1:
            name = esc(repo.get('repository', 'Repository'))
            url = repo.get('url', '')
            if isinstance(url, str) and urlsplit(url).scheme in ('http', 'https'):
                name = f'<a href="{esc(url)}">{name} ↗</a>'
            out.append('<h3>' + name + '</h3>')
        revision = str(repo.get('revision', 'Unknown'))
        out.append('<p class="meta">Snapshot ' + esc(revision[:12]) + ' · ' + esc(repo.get('branch', 'branch unspecified')) + '</p>')
        values = [(stats.get('code_lines'), stats.get('code_label', 'Code lines')),
                  (history.get('reachable_commits_total'), 'Commits in snapshot history'),
                  (history.get('commits_in_window'), 'Commits in analysis window'),
                  (history.get('pull_requests'), 'PRs examined')]
        out.append('<div class="stat-grid">' + ''.join(f'<div><strong>{number(v)}</strong><span>{esc(label)}</span></div>' for v, label in values) + '</div>')
        out.append('<details class="count-method"><summary>How we counted</summary><p class="meta">' + esc(stats.get('method', 'Code size was not measured for this run.')) + '</p></details>')
        activity = stats.get('activity', [])
        if activity:
            if any(type(item.get('commits')) is not int or item['commits'] < 0 for item in activity):
                raise ValueError('activity counts must be nonnegative integers')
            maximum = max(1, max(item['commits'] for item in activity))
            out.append('<h3>When the work landed</h3><p class="meta">' + esc(stats.get('activity_caption', 'Commits by period; activity is not a productivity score.')) + '</p><div class="activity-chart">')
            for item in activity:
                out.append(f'<div class="activity-row"><span>{esc(item["label"])}</span><div class="bar-track"><div class="bar" style="width:{item["commits"] / maximum * 100:.2f}%"></div></div><strong>{item["commits"]}</strong></div>')
            out.append('</div>')
        milestones = stats.get('milestones', [])
        if milestones:
            out.append('<p class="meta">' + ' · '.join(esc(m) for m in milestones) + '</p>')
        if repo.get('architecture'):
            graph = repo['architecture']
            out.append('<h3>' + esc(graph.get('title', 'How the pieces fit')) + '</h3>')
            out.append('<p class="meta">' + esc(graph.get('caption', 'Evidence-backed component sketch, not a complete call graph.')) + '</p>')
            out.append(architecture_map(graph, index))
        out.append(workflow_block(repo.get('workflow'), evidence_html or esc))
        out.append('</article>')
    out.append('</section>')
    return ''.join(out)
