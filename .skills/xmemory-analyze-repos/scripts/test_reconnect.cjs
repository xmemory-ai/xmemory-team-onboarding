// Run from any directory: PLAYWRIGHT_MODULE=/path/to/playwright node test_reconnect.cjs
// With Playwright installed locally, the environment variable is unnecessary. PLAYWRIGHT_BROWSER picks the engine
// (chromium by default; webkit or firefox when that is the one installed).
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const engine = playwright[process.env.PLAYWRIGHT_BROWSER || 'chromium'];
const {execFileSync} = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const assert = require('assert');
const skill = path.resolve(__dirname, '..');
const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'session-reconnect-'));
const script = path.join(skill, 'scripts/session.py');
// A typed name with a colon and quotes: its slug names the directories, the name itself must reach step 2 intact.
const teamName = 'Product: "Core" Team';
const run = (...args) => execFileSync('python3', [script, '--workspace', workspace, '--team', 'product-core-team', ...args], {encoding:'utf8', stdio:['ignore','pipe','pipe']});
const teamUrl = base => base + 't/product-core-team/';
const info = () => JSON.parse(fs.readFileSync(path.join(workspace, 'tmp/xmemory-analyze-repos/server.json')));
(async () => {
 let browser;
 try {
  const repository = path.join(workspace, 'product');
  fs.mkdirSync(repository);
  const git = (...args) => execFileSync('git', ['-C', repository, ...args]);
  git('init', '-q', '-b', 'main');
  git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'Initial');
  // A checkout of a GitHub repository: the session takes it as its origin and reads it in place.
  git('remote', 'add', 'origin', 'https://github.com/acme/product.git');
  git('update-ref', 'refs/remotes/origin/main', 'HEAD');
  git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main');
  const started = JSON.parse(execFileSync('python3', [script, '--workspace', workspace, '--team', teamName, 'start', '--no-open', repository], {encoding:'utf8', stdio:['ignore','pipe','pipe']}));
  assert.equal(started.team, 'product-core-team');
  const runDir = path.join(workspace, started.run_path);
  fs.mkdirSync(runDir, {recursive:true});
  execFileSync('python3', ['-c', 'import json,sys; sys.path.insert(0,sys.argv[1]); from test_discovery import fixture; open(sys.argv[2],"w").write(json.dumps(fixture()))', path.join(skill,'scripts'),path.join(runDir,'discovery.json')]);
  browser = await engine.launch();
  const context = await browser.newContext();
  const onboarding = await context.newPage();
  const report = await context.newPage();
  const errors = [];
  for (const page of [onboarding, report]) {
   page.on('pageerror', error => errors.push(error.message));
   page.on('console', message => {if(message.text().includes('Content Security Policy')) errors.push(message.text());});
  }
  const original = info();
  let closes = 0;
  onboarding.on('websocket', socket => socket.on('close', () => closes++));
  await onboarding.goto(teamUrl(original.url).replace('127.0.0.1', 'localhost'));
  await onboarding.waitForFunction(() => document.querySelector('#connection').textContent === 'Connected');
  // Queued with no agent running: one plain sentence says so and how to start one.
  assert.match(await onboarding.textContent('#agent-status'), /^Queued\. No agent is connected\. Start \$xmemory-analyze-repos in your coding assistant/);
  // The picker lists the team and opens a second one in its own tab, which says how to bring it an agent.
  const picker = await context.newPage();
  picker.on('pageerror', error => errors.push(error.message));
  picker.on('console', message => {if(message.text().includes('Content Security Policy')) errors.push(message.text());});
  await picker.goto(original.url);
  await picker.waitForSelector('#team-list a[href="/t/product-core-team/"]');
  await picker.fill('#team-name', 'Search Squad');
  await picker.click('#open-team');
  await picker.waitForURL(/\/t\/search-squad\/$/);
  await picker.waitForFunction(() => document.querySelector('#connection').textContent === 'Connected');
  assert.equal(await picker.textContent('#agent-status'), 'Add a repository to begin.');
  await picker.close();
  const task = JSON.parse(run('wait', '--timeout', '1'));
  assert.equal(task.type, 'analyze');
  run('progress', task.repository.id, 'tree', '--message', 'Reading the single repository');
  await onboarding.waitForFunction(() => document.querySelector('#agent-status').textContent === 'The agent is analyzing acme/product.');
  // Cross the server's 20-second heartbeat interval while analysis is quiet.
  await onboarding.waitForTimeout(22000);
  assert.equal(await onboarding.textContent('#connection'), 'Connected');
  assert.equal(closes, 0);
  run('progress', task.repository.id, 'tree', '--status', 'done');
  for (const step of ['access', 'snapshots', 'history', 'decisions', 'submodules', 'review', 'stats', 'record']) run('progress', task.repository.id, step, '--status', 'done');
  run('finish', task.repository.id, '--revision', 'fixture');
  await onboarding.waitForFunction(() => !document.querySelector('#next-button').disabled);
  assert.equal(JSON.parse(run('wait', '--timeout', '1')).type, 'idle');
  assert.equal(await onboarding.textContent('#connection'), 'Connected');
  await onboarding.click('#next-button');
  assert.equal(JSON.parse(run('wait', '--timeout', '1')).type, 'finalize');
  run('report');
  await onboarding.waitForURL(/\/report$/);
  // Keep a dedicated onboarding tab open for the restart check.
  await onboarding.goto(teamUrl(original.url).replace('127.0.0.1', 'localhost'));
  await report.goto(teamUrl(original.url) + 'report');
  await report.waitForFunction(() => document.querySelector('#live-session p').textContent.startsWith('Connected.'));
  const handoff = await report.inputValue('#next-command');
  assert.equal(handoff.split('\n')[0], '$xmemory-prepare-memory');
  const parsed = JSON.parse(execFileSync('python3', ['-c', 'import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin.read().split("\\n",1)[1])))'], {input: handoff, encoding:'utf8'}));
  assert.equal(parsed.team, 'product-core-team');
  assert.equal(parsed.team_name, teamName);
  assert.equal(parsed.run, started.run_path);
  assert.equal(parsed.defaults, 'keep');
  assert.equal(parsed.xmemory, undefined);
  // Step 1 needs no xmemcli: the command can be copied at once, and the agent can be handed step 2.
  assert.equal(await report.isDisabled('#copy-command'), false);
  assert.equal(await report.isVisible('#run-step2'), true);
  assert.equal(await report.$('#xmemory-origin'), null);
  await report.click('#m button:has-text("Skip")');
  await report.waitForTimeout(600);
  run('stop');
  run('start', '--no-open');
  const restarted = info();
  assert.notEqual(restarted.token, original.token);
  assert.equal(restarted.port, original.port);
  await onboarding.waitForFunction(token => JSON.parse(document.querySelector('#session-data').textContent).token !== token && document.querySelector('#connection').textContent === 'Connected', original.token, {timeout:20000});
  await report.waitForFunction(token => JSON.parse(document.querySelector('#interview-data').textContent).live.token !== token && document.querySelector('#live-session p').textContent.startsWith('Connected.'), original.token, {timeout:20000});
  assert.equal(await report.getAttribute('#m button:has-text("Skip")','aria-pressed'), 'true');
  assert.deepEqual(errors, []);
  console.log('PASS: the picker lists and opens teams; single-repository onboarding stays connected through heartbeat and idle wait; localhost onboarding and live report reconnect after token rotation; decisions preserved; no page or CSP errors.');
 } finally {
  try {
   if(browser) await browser.close();
  } finally {
   try {run('stop');} finally {fs.rmSync(workspace,{recursive:true,force:true});}
  }
 }
})().catch(error => {console.error(error);process.exitCode=1;});
