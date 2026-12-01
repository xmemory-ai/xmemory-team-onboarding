'use strict';
(() => {
  // One team's onboarding page: one WebSocket to the session server; every change arrives as the team's full state.
  const config = JSON.parse(document.getElementById('session-data').textContent);
  const base = config.base;
  const byId = id => document.getElementById(id);
  let socket = null;
  let state = null;
  let previousPhase = null;
  let wasBlocked = false;
  let retryDelay = 500;

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function send(message) {
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      byId('add-status').textContent = 'Not connected; reconnecting…';
      return false;
    }
    socket.send(JSON.stringify(message));
    return true;
  }

  function ago(timestamp) {
    if (!timestamp) return '';
    const seconds = Math.max(0, Math.round((Date.now() - Date.parse(timestamp)) / 1000));
    if (seconds < 60) return seconds + 's ago';
    if (seconds < 3600) return Math.round(seconds / 60) + ' min ago';
    return Math.round(seconds / 3600) + ' h ago';
  }

  function elapsed(timestamp) {
    const seconds = Math.max(0, Math.round((Date.now() - Date.parse(timestamp)) / 1000));
    const minutes = Math.floor(seconds / 60);
    return minutes ? minutes + 'm ' + String(seconds % 60).padStart(2, '0') + 's' : seconds + 's';
  }

  // While the interview is prepared: a spinner, how long it has taken, each step, and when the agent was last heard from.
  function tickPreparing() {
    const panel = byId('preparing');
    if (!state || panel.hidden) return;
    const asked = (state.in_flight || {}).at || ((state.commands || []).find(c => c.type === 'finalize') || {}).at;
    byId('preparing-clock').textContent = asked ? 'Preparing the interview · ' + elapsed(asked) : 'Preparing the interview';
    const seen = (state.agent || {}).last_seen;
    byId('preparing-heard').textContent = seen ? 'Last heard from the agent ' + ago(seen) + '.' : '';
  }

  function renderPreparing(show) {
    const panel = byId('preparing');
    panel.hidden = !show;
    if (!show) return;
    const taken = (state.in_flight || {}).type === 'finalize';
    const preparing = (taken && state.preparing) || {steps: {}};
    byId('preparing-steps').replaceChildren(...(state.prepare_steps || []).map(step => {
      const entry = preparing.steps[step.name];
      const status = entry ? entry.status : 'pending';
      const item = element('li', undefined, status);
      const mark = {done: '✓', skipped: '–', failed: '✗', running: '…', pending: '○'}[status];
      item.append(element('span', mark, 'mark'), element('span', step.label));
      if (entry && entry.attempts > 1) item.append(element('span', ' · attempt ' + entry.attempts, 'meta'));
      if (entry && entry.message) item.append(element('span', ' · ' + entry.message, 'meta'));
      return item;
    }));
    // A failed check goes back to the agent, which fixes discovery.json and renders again; say so rather than alarm.
    const problem = state.report.error;
    byId('preparing-problem').textContent = problem ? 'The last check found a problem, and the agent is fixing it: ' +
      problem.replace(/^cannot render \S+: /, '') : '';
    tickPreparing();
  }

  function percent(repository) {
    if (repository.status === 'analyzed') return 100;
    const steps = state.steps;
    let total = 0;
    for (const step of steps) {
      const entry = repository.steps[step.name];
      if (!entry) continue;
      if (entry.status === 'done' || entry.status === 'skipped') total += 1;
      else if (entry.status === 'running' && entry.total) total += Math.min(1, (entry.done || 0) / entry.total);
    }
    return Math.round(100 * total / steps.length);
  }

  function repositoryCard(repository) {
    const card = element('article', undefined, 'repository');
    const title = element('h3');
    if (repository.link) {
      const link = element('a', repository.name); link.href = repository.link; title.append(link);
    } else title.append(element('span', repository.name));
    const label = repository.status;
    title.append(element('span', label, 'status status-' + repository.status));
    card.append(title);
    const origin = repository.kind === 'path' ? repository.path : repository.source;
    const branch = repository.default_branch ? ' · default branch ' + repository.default_branch : '';
    card.append(element('p', origin + branch + ' · added from the ' + repository.added_from.replace('-', ' ') + (repository.revision ? ' · ' + repository.revision.slice(0, 12) : ''), 'meta run'));
    const value = percent(repository);
    const progress = element('div', undefined, 'progress');
    const track = element('div', undefined, 'bar-track');
    const bar = element('div', undefined, 'bar');
    bar.style.width = value + '%';
    track.append(bar);
    track.setAttribute('role', 'progressbar');
    track.setAttribute('aria-valuenow', String(value));
    track.setAttribute('aria-valuemin', '0');
    track.setAttribute('aria-valuemax', '100');
    track.setAttribute('aria-label', repository.name + ' analysis');
    progress.append(track, element('span', value + '%', 'meta'));
    card.append(progress);
    if (repository.message) card.append(element('p', repository.message));
    const details = element('details');
    details.open = repository.status === 'analyzing';
    details.append(element('summary', 'Steps'));
    const list = element('ul', undefined, 'steps');
    for (const step of state.steps) {
      const entry = repository.steps[step.name];
      const status = entry ? entry.status : 'pending';
      const item = element('li', undefined, status);
      const mark = {done: '✓', skipped: '–', failed: '✗', running: '…', pending: '○'}[status];
      item.append(element('span', mark, 'mark'), element('span', step.label));
      if (entry && entry.total) item.append(element('span', ' · ' + (entry.done || 0) + '/' + entry.total, 'meta'));
      if (entry && entry.message) item.append(element('span', ' · ' + entry.message, 'meta'));
      list.append(item);
    }
    details.append(list);
    card.append(details);
    const actions = element('div', undefined, 'actions');
    if (repository.status === 'failed') {
      const retry = element('button', 'Retry'); retry.type = 'button';
      retry.addEventListener('click', () => send({type: 'retry', id: repository.id}));
      actions.append(retry);
    }
    if (repository.status === 'queued' || repository.status === 'failed') {
      const remove = element('button', 'Remove', 'secondary'); remove.type = 'button';
      remove.addEventListener('click', () => send({type: 'remove', id: repository.id}));
      actions.append(remove);
    }
    if (actions.childElementCount) card.append(actions);
    return card;
  }

  function agentLine() {
    // One plain sentence about the agent: one agent serves every team, a task at a time, so other teams queue.
    const agent = state.agent || {};
    const task = agent.task || {};
    const agents = state.agents || {};
    const name = id => (state.repositories.find(r => r.id === id) || {}).name || id;
    const command = (state.invocation_prefix === 'slash' ? '/' : '$') + 'xmemory-analyze-repos';
    if (state.agent_working) {
      if (task.type === 'analyze') return 'The agent is analyzing ' + name(task.repository) + '.';
      if (task.type === 'finalize') return 'The agent is preparing the interview.';
      if (task.type === 'step2') return 'The agent is running step 2 for this team.';
      if (task.type === 'finish') return 'The agent is recording your decisions.';
      return 'The agent is working on this team.';
    }
    const elsewhere = (agents.working_on || []).filter(t => t.team !== state.team).map(t => t.name);
    if (state.has_work) {
      if (agents.waiting) return 'Starting…';
      if (elsewhere.length) return 'Queued. The agent is working on ' + elsewhere.join(', ') + ' and takes this team next.';
      return 'Queued. No agent is connected. Start ' + command + ' in your coding assistant from this folder and leave it running to process teams.';
    }
    if (!state.repositories.length) return 'Add a repository to begin.';
    if (agents.running) return 'The agent is waiting for you.';
    return 'No agent is connected. Start ' + command + ' in your coding assistant from this folder and leave it running to continue.';
  }

  function render() {
    byId('run-path').textContent = 'run ' + state.run_path + ' · scratch ' + state.scratch_path;
    byId('agent-status').textContent = agentLine();
    // Who GitHub sees, shown beside the input so it is known before anything is added.
    const access = state.tools || {};
    const who = (label, tool) => !tool || !tool.status ? null : label + ': ' + (tool.login ? tool.login : tool.status === 'missing' ? 'not installed' : tool.status === 'unauthenticated' ? 'not signed in' : tool.status.replace('-', ' '));
    const defaultHost = access.github_host || 'github.com';
    const lines = [[defaultHost, access], ...Object.entries(access.hosts || {})].map(([host, entry]) => {
      const identity = [who('gh', entry.gh), who('ssh', entry.ssh)].filter(Boolean);
      return identity.length ? (host === 'github.com' ? 'GitHub user' : host) + ' · ' + identity.join(' · ') : null;
    }).filter(Boolean);
    byId('identity').textContent = lines.join('  |  ');
    // Nothing starts without a way into GitHub. The server looks again by itself while this is shown, so signing
    // in from a terminal opens the page without a reload.
    const gate = state.access || {ok: true};
    byId('access-gate').hidden = gate.ok;
    byId('sources').disabled = byId('onboard').disabled = !gate.ok;
    if (!gate.ok) {
      byId('access-message').textContent = gate.message || '';
      byId('access-fix').replaceChildren(...(gate.fix || []).map(text => element('li', text)));
      byId('access-check').disabled = !!gate.checking;
      byId('access-state').textContent = gate.checking ? 'Checking gh and ssh…' :
        'Last checked ' + (gate.checked_at ? ago(gate.checked_at) : 'never') + '. This page checks again every few seconds; no reload is needed.';
    } else if (wasBlocked) {
      byId('add-status').textContent = 'GitHub access works now (' + (gate.via || []).join(', ') + '). Add the repositories.';
    }
    wasBlocked = !gate.ok;
    const list = byId('repository-list');
    list.replaceChildren(...state.repositories.map(repositoryCard));
    // Everything past adding stays out of the way until there is a repository to talk about.
    const empty = !state.repositories.length;
    byId('gated').hidden = empty;
    for (const link of document.querySelectorAll('nav .gated')) link.hidden = empty;
    const events = byId('events');
    const names = Object.fromEntries(state.repositories.map(r => [r.id, r.name]));
    events.replaceChildren(...state.events.slice().reverse().slice(0, 60).map(event => {
      const item = element('li');
      item.append(element('span', ago(event.at) + ' · ', 'meta'));
      if (event.repository) item.append(element('strong', (event.name || names[event.repository] || event.repository) + ': '));
      item.append(element('span', event.message));
      return item;
    }));
    if (!state.events.length) events.append(element('li', 'Nothing yet.', 'meta'));
    const tools = byId('tools');
    const toolNames = {python: 'Python', git: 'Git', gh: 'GitHub CLI at ' + defaultHost, ssh: 'SSH to ' + defaultHost, jsonschema: 'jsonschema (renders the interview)'};
    const listed = Object.keys(toolNames).filter(name => access[name] && access[name].status).map(name => [toolNames[name], access[name]]);
    for (const [host, entry] of Object.entries(access.hosts || {})) {
      for (const [name, label] of [['gh', 'GitHub CLI at '], ['ssh', 'SSH to ']]) {
        if (entry[name] && entry[name].status) listed.push([label + host, entry[name]]);
      }
    }
    tools.replaceChildren(...listed.map(([name, tool]) => {
      const item = element('li');
      const good = tool.status === 'ok' || tool.status === 'authenticated';
      const outcome = tool.login ? 'signed in as ' + tool.login : tool.status;
      item.append(element('span', (good ? '✓ ' : '✗ ') + (toolNames[name] || name) + ': ' + outcome + (tool.version ? ' · ' + tool.version : '')));
      if (tool.detail) item.append(element('span', ' · ' + tool.detail, 'meta'));
      return item;
    }));
    const nextButton = byId('next-button');
    const reportLink = byId('report-link');
    const nextState = byId('next-state');
    reportLink.hidden = !state.report.ready;
    reportLink.className = '';
    nextButton.hidden = false;
    if (state.phase === 'finalizing') {
      nextButton.disabled = true;
      nextButton.textContent = 'Next: prepare the interview';
      // Say what is really happening: the agent has the request, is still on earlier work, or is not connected at all.
      const taken = (state.in_flight || {}).type === 'finalize';
      nextState.textContent = taken ? 'The agent is preparing the interview. This page opens it when it is ready.' :
        state.agent_working ? 'Asked. The agent is finishing earlier work and prepares the interview next; this page opens it when it is ready.' :
        (state.agents || {}).running ? 'Asked. The agent picks this up on its next check-in; this page opens the interview when it is ready.' :
        'Asked, but no agent is connected. Start the analyze skill in your coding agent, and it prepares the interview.';
    } else if (state.phase === 'report' || state.phase === 'finished') {
      // The interview is ready and nothing was added since: going there is the next step, not preparing it again.
      nextButton.hidden = true;
      reportLink.className = 'button';
      nextState.textContent = state.phase === 'finished' ? 'Finished. The agent is recording your decisions.' :
        'The interview is ready. Add more repositories above to prepare it again with them.';
    } else {
      nextButton.disabled = !state.next_ready;
      nextButton.textContent = state.report.ready ? 'Next: prepare the interview again' : 'Next: prepare the interview';
      const busy = state.repositories.filter(r => r.status === 'queued' || r.status === 'analyzing').length;
      nextState.textContent = state.next_ready ? (state.report.ready ? 'Every repository is analyzed. Prepare the interview again to include the new ones.' :
        'Every repository is analyzed. Add more, or go on to the interview.') :
        busy ? busy + ' still to analyze. Next becomes available when they are done.' : 'Add a repository to begin.';
    }
    renderPreparing(state.phase === 'finalizing');
    // Opening the interview follows the agent finishing it, not a page reload.
    if (previousPhase === 'finalizing' && state.phase === 'report') location.assign(base + '/report');
    previousPhase = state.phase;
  }

  setInterval(tickPreparing, 1000);

  function connect() {
    const status = byId('connection');
    socket = new WebSocket('ws://' + location.host + base + '/ws?token=' + encodeURIComponent(config.token));
    socket.addEventListener('open', () => {
      retryDelay = 500;
      status.className = 'connection ok';
      status.textContent = 'Connected';
    });
    socket.addEventListener('message', event => {
      const message = JSON.parse(event.data);
      // A newer server serves a newer page; reload rather than mix this page with it.
      if (message.type === 'state' && message.state.server.code !== config.code) location.reload();
      else if (message.type === 'state') { state = message.state; render(); }
      else if (message.type === 'error') byId('add-status').textContent = message.message;
      else if (message.type === 'done' && message.command === 'add') { byId('sources').value = ''; byId('add-status').textContent = 'Added.'; }
    });
    socket.addEventListener('close', () => {
      status.className = 'connection';
      status.textContent = 'Not connected';
      setTimeout(async () => {
        // A restarted server rotates its token. A rejected socket cannot receive
        // the code-version message, so check HTTP before retrying the old token.
        try {
          const response = await fetch(base + '/api/state', {cache: 'no-store', headers: {'X-Session-Token': config.token}});
          if (response.status === 403) { location.reload(); return; }
        } catch {} // The server may still be starting; keep retrying.
        connect();
      }, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 10000);
    });
  }

  function onboard() {
    // Several sources on one line, separated by spaces; quote a path that contains spaces.
    const sources = Array.from(byId('sources').value.matchAll(/"([^"]+)"|'([^']+)'|(\S+)/g), m => m[1] || m[2] || m[3]);
    if (!sources.length) { byId('add-status').textContent = 'Enter at least one URL or path.'; return; }
    if (send({type: 'add', sources})) byId('add-status').textContent = 'Checking with git…';
  }
  byId('access-check').addEventListener('click', () => {
    if (send({type: 'access-check'})) byId('access-state').textContent = 'Checking gh and ssh…';
  });
  byId('onboard').addEventListener('click', onboard);
  byId('sources').addEventListener('keydown', event => { if (event.key === 'Enter') onboard(); });
  byId('next-button').addEventListener('click', () => send({type: 'next'}));
  byId('reset').addEventListener('click', () => {
    if (confirm('Start this team from scratch? Its current session is kept under tmp/, and the new one starts empty.')) send({type: 'reset'});
  });
  connect();
})();
