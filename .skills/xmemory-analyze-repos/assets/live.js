'use strict';
(() => {
  // The report's link to its session. Served by the session server it keeps the session's JSON in step with the
  // page and can hand step 2 to the agent; saved as report.html it only checks whether that session still runs.
  const config = JSON.parse(document.getElementById('interview-data').textContent);
  const live = config.live;
  const panel = document.getElementById('live-session');
  const origin = 'http://127.0.0.1:' + live.port;
  const base = live.base || '';
  const command = document.getElementById('next-command');

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function show(className, ...children) {
    panel.className = 'note ' + className;
    panel.replaceChildren(...children);
  }

  if (live.mode !== 'live') {
    const offline = () => show('lost', element('p', 'The session that produced this page is not running. Copy the command under Next step into the agent; to continue onboarding, run xmemory-analyze-repos again for this team.'));
    fetch(origin + '/api/health?team=' + encodeURIComponent(live.team || ''), {cache: 'no-store'}).then(response => response.json()).then(health => {
      if (health.run_id !== live.run_id) return offline();
      const link = element('a', 'open the live page'); link.href = origin + base + '/report';
      const line = element('p', 'This run’s session is running; ');
      line.append(link, document.createTextNode(' to keep your decisions in it.'));
      show('ok', line);
    }).catch(offline);
    return;
  }

  let socket = null;
  let state = null;
  let pending = null;
  let timer = null;
  const status = element('p');
  const feedback = element('p', '', 'meta');
  const back = element('button', 'Back to repositories', 'secondary');
  const finish = element('button', 'Finish', 'secondary');
  for (const button of [back, finish]) button.type = 'button';
  const actions = element('div', undefined, 'actions');
  actions.append(back, finish);

  function send(message) {
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    socket.send(JSON.stringify(message));
    return true;
  }

  function flush() {
    timer = null;
    if (pending && send({type: 'interview', ...pending})) pending = null;
  }

  function draw(connected) {
    const agent = state ? state.agent || {} : {};
    const agents = state ? state.agents || {} : {};
    const elsewhere = (agents.working_on || []).filter(t => state && t.team !== state.team).map(t => t.name);
    const task = (state && state.agent && state.agent.task) || {};
    const agentText = state && state.agent_working ? (task.type === 'step2' ? 'The agent is running step 2 for this team.' : 'The agent is working on this team.') :
      state && state.has_work && elsewhere.length ? 'Queued: the agent is working on ' + elsewhere.join(', ') + ' and takes this team next.' :
      agents.running ? 'The agent is waiting.' : 'No agent is connected. Start xmemory-analyze-repos in your coding assistant from this folder and leave it running to continue.';
    if (!connected) {
      status.textContent = 'Not connected. Your choices stay in this browser; copy the command under Next step into the agent.';
    } else if (state && state.phase === 'finished') {
      status.textContent = 'Finished. ' + agentText + ' Your decisions are saved in the session.';
    } else {
      status.textContent = 'Connected. Every choice is saved in the session. ' + agentText;
    }
    for (const button of [back, finish]) button.disabled = !connected;
    show(connected ? 'ok' : 'lost', status, actions, feedback);
    if (runStep2) {
      const task = (state && state.agent && state.agent.task) || {};
      const running = !!(state && state.agent_working && task.type === 'step2');
      runStep2.disabled = !connected || running;
      runStep2.textContent = running ? 'The agent is running step 2…' : 'Run step 2 in the agent';
    }
  }

  // Step 1 ends by suggesting step 2: copy its command into any agent, or hand it to the agent serving this session,
  // which runs xmemory-prepare-memory in its conversation. Step 2 is what needs xmemcli; it checks that first.
  const runStep2 = document.getElementById('run-step2');
  if (runStep2) runStep2.hidden = false;

  window.addEventListener('interview-saved', event => {
    pending = event.detail;
    if (!timer) timer = setTimeout(flush, 300);
  });
  back.addEventListener('click', () => { if (send({type: 'back'})) location.assign(base + '/'); });
  if (runStep2) runStep2.addEventListener('click', () => {
    flush();
    if (send({type: 'step2', handoff: command.value})) feedback.textContent = 'Sent. The agent runs step 2: it checks that xmemcli is installed and signed in, then prepares and creates the team’s memory.';
  });
  finish.addEventListener('click', () => {
    flush();
    if (send({type: 'finish', handoff: command.value})) feedback.textContent = 'Sent. The agent records your decisions and stops the session.';
  });

  function connect() {
    socket = new WebSocket('ws://' + location.host + base + '/ws?token=' + encodeURIComponent(live.token));
    socket.addEventListener('open', () => { draw(true); flush(); });
    socket.addEventListener('message', event => {
      const message = JSON.parse(event.data);
      if (message.type === 'state' && message.state.server.code !== live.code) location.reload();
      else if (message.type === 'state') { state = message.state; draw(true); }
      else if (message.type === 'error') feedback.textContent = message.message;
    });
    socket.addEventListener('close', () => {
      draw(false);
      setTimeout(async () => {
        try {
          const response = await fetch(base + '/api/state', {cache: 'no-store', headers: {'X-Session-Token': live.token}});
          if (response.status === 403) { location.reload(); return; }
        } catch {} // Keep retrying while the server is down.
        connect();
      }, 3000);
    });
  }
  draw(false);
  connect();
})();
