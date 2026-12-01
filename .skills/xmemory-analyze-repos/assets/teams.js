'use strict';
(() => {
  // The team picker: name a new team or continue one; each team opens in a page of its own, so several tabs can
  // onboard several teams at once. Polls the server; nothing here holds state of its own.
  const config = JSON.parse(document.getElementById('session-data').textContent);
  const byId = id => document.getElementById(id);
  const headers = {'X-Session-Token': config.token, 'Content-Type': 'application/json'};
  const phases = {onboarding: 'Adding and analyzing repositories', finalizing: 'Preparing the interview', report: 'Interview ready', finished: 'Finished'};

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function ago(timestamp) {
    const seconds = Math.max(0, Math.round((Date.now() - Date.parse(timestamp)) / 1000));
    if (seconds < 60) return 'just now';
    if (seconds < 3600) return Math.round(seconds / 60) + ' min ago';
    if (seconds < 86400) return Math.round(seconds / 3600) + ' h ago';
    return Math.round(seconds / 86400) + ' d ago';
  }

  function teamCard(team) {
    const card = element('article', undefined, 'team');
    const title = element('h3');
    const link = element('a', team.name); link.href = '/t/' + team.team + '/';
    title.append(link);
    card.append(title);
    const counts = Object.entries(team.counts).map(([status, n]) => n + ' ' + status).join(', ');
    const repositories = team.repositories.length ? team.repositories.join(', ') + ' (' + counts + ')' : 'No repositories yet';
    card.append(element('p', repositories));
    const agent = team.agent_working ? ' · the agent is on it' : team.has_work ? ' · queued' : '';
    card.append(element('p', (phases[team.phase] || team.phase) + agent + ' · updated ' + ago(team.updated_at) + ' · run ' + team.run_id, 'meta'));
    return card;
  }

  async function refresh() {
    const status = byId('connection');
    try {
      const response = await fetch('/api/teams', {cache: 'no-store', headers});
      // A restarted server rotates its token; the reloaded page carries the new one.
      if (response.status === 403) { location.reload(); return; }
      const listing = await response.json();
      status.className = 'connection ok';
      status.textContent = 'Connected';
      const list = byId('team-list');
      list.replaceChildren(...listing.teams.map(teamCard));
      if (!listing.teams.length) list.append(element('p', 'No team has started yet. Name one above.', 'meta'));
      const agents = listing.agents;
      const command = (listing.invocation_prefix === 'slash' ? '/' : '$') + 'xmemory-analyze-repos';
      const busy = agents.working_on.map(t => t.name);
      byId('agents-waiting').textContent = busy.length ? 'The agent is working on ' + busy.join(', ') + '. Teams take turns, a task at a time.' :
        agents.running ? 'The agent is ready; it works through every team, a task at a time.' :
        'No agent is connected. Start ' + command + ' in your coding assistant from this folder and leave it running to process teams.';
    } catch {
      status.className = 'connection';
      status.textContent = 'Not connected';
    }
  }

  async function open() {
    const name = byId('team-name').value.trim();
    if (!name) { byId('team-status').textContent = 'Type the team’s name.'; return; }
    byId('team-status').textContent = 'Opening…';
    try {
      const response = await fetch('/api/teams', {method: 'POST', headers, body: JSON.stringify({name})});
      const result = await response.json();
      if (!response.ok) { byId('team-status').textContent = result.error; return; }
      location.assign(result.url);
    } catch {
      byId('team-status').textContent = 'Not connected; try again in a moment.';
    }
  }

  byId('open-team').addEventListener('click', open);
  byId('team-name').addEventListener('keydown', event => { if (event.key === 'Enter') open(); });
  refresh();
  setInterval(refresh, 3000);
})();
