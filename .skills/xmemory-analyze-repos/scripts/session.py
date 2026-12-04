#!/usr/bin/env python3
"""Interactive discovery sessions, one per team: a local page, a WebSocket to it, and a long poll the agent waits on.

The server runs once per workspace and holds every team's session; each team keeps its own session JSON under
tmp/xmemory-analyze-repos/teams/<team>/, so several teams can be onboarded at once from tabs of the same browser.
A PID lock file under tmp/ keeps a second server from starting (no flock needed); every other command talks to the
running server over HTTP on 127.0.0.1. Only the server writes session JSON, and it writes it atomically: a new file
in the same directory, then a rename over the old name.

  start [SOURCE ...]   check tools, start the server (or reuse the running one), queue sources, open the page
  serve                the server itself; start launches it detached
  wait                 block until the page gives the agent something to do; print it as JSON
                       from any team, in turn; --team releases the team of the task just done
  checkpoint           check that --run-id still names the team's current run
  research -- CMD ...  run a command, stopping it shortly after its run is reset
  progress REPO STEP   report a step of a repository's analysis
  finish REPO          mark a repository analyzed or failed
  prepare STEP         report a step of preparing the interview
  note TEXT            add a line to the page's activity feed
  report               render the run's discovery.json; the page can then show the interview
  teams                list the teams this workspace has started
  status               print the team's session JSON
  stop                 release the team, and stop the server once no other team has work left

Standard library only, so the session runs before any requirement is installed.
"""

import argparse
import base64
import hashlib
import calendar
import html
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import urllib.error
import urllib.request
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_api  # noqa: E402  (beside this script)


SKILL = 'xmemory-analyze-repos'
SKILL_DIR = Path(__file__).resolve().parent.parent

# The fixed analysis steps the page draws a repository's progress bar from; the agent reports against these names.
STEPS = (
    ('access', 'Locate or clone'),
    ('tree', 'Map the current tree'),
    ('snapshots', 'Lifetime snapshots'),
    ('history', 'Recent commits and pull requests'),
    ('decisions', 'Pushbacks and decisions'),
    ('submodules', 'First-party submodules'),
    ('review', 'Review process'),
    ('stats', 'Counts and activity'),
    ('record', 'Write into discovery.json'),
)
STEP_NAMES = tuple(name for name, _ in STEPS)
# The steps of preparing the interview after Next, which the page shows while the maintainer waits. The server reports
# `render` itself whenever the agent runs `report`.
PREPARE_STEPS = (
    ('read', 'Read every repository\'s analysis'),
    ('themes', 'Find the themes across repositories'),
    ('memories', 'Propose the memories'),
    ('questions', 'Write the interview questions'),
    ('write', 'Write discovery.json and the briefing'),
    ('render', 'Check and render the interview'),
)
PREPARE_NAMES = tuple(name for name, _ in PREPARE_STEPS)
STEP_STATUSES = ('running', 'done', 'skipped', 'failed')
MAX_EVENTS = 200
# An agent that has not called in for this long is gone; its team waits for another one.
AGENT_STALE_SECONDS = 900
ACCESS_RECHECK_SECONDS = 15  # How often an open page looks again while neither gh nor ssh is signed in.
TEAM_PATTERN = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$')
MAX_MESSAGE = 8 * 1024 * 1024
WEBSOCKET_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def code_version():
    """A fingerprint of the server's code and the pages it serves, so a server running older code is replaced."""
    digest = hashlib.sha256()
    for path in sorted([*SKILL_DIR.glob('scripts/*.py'), *SKILL_DIR.glob('assets/*'), *SKILL_DIR.glob('schemas/*'),
                       *SKILL_DIR.glob('nodelinkviz/*')]):
        digest.update(path.name.encode('utf-8') + b'\0' + path.read_bytes())
    return digest.hexdigest()[:16]


CODE_VERSION = code_version()


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def looks_like_repository(name):
    """Whether a would-be team name is really a repository: a URL, git@host:..., owner/repo or a path."""
    text = str(name).strip()
    return bool(re.match(r'^[a-z][a-z0-9+.-]*://', text, re.I) or re.match(r'^[\w.-]+@[\w.-]+:', text)
                or text.startswith(('/', '~')) or re.fullmatch(r'[\w.-]+(:\d+)?(/[\w.-]+){1,2}(\.git)?/?', text))


def team_slug(name, new=False):
    """The directory and URL name of a team, from however the maintainer typed it.

    Naming a new team after a repository is refused: the team owns repositories, and its name labels its memory."""
    if new and looks_like_repository(name):
        raise ValueError(f'{str(name).strip()} looks like a repository, not a team. Name the team (for example "Payments"), '
                         'then add its repositories on the team\'s page.')
    slug = re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-')[:48].strip('-')
    if not TEAM_PATTERN.match(slug):
        raise ValueError('a team name needs at least one letter or digit')
    return slug


class Paths:
    """Everything the server keeps lives under the workspace's ignored tmp/; each team has a directory of its own."""

    def __init__(self, workspace):
        self.workspace = Path(workspace).resolve()
        self.home = self.workspace / 'tmp' / SKILL
        self.lock = self.home / 'server.pid'
        self.server = self.home / 'server.json'
        self.log = self.home / 'server.log'
        self.teams = self.home / 'teams'

    def team(self, slug):
        return TeamPaths(self, slug)

    def known_teams(self):
        if not self.teams.is_dir():
            return []
        return sorted(p.name for p in self.teams.iterdir() if TEAM_PATTERN.match(p.name) and (p / 'session.json').exists())


class TeamPaths:
    """One team's session, its archived sessions and its runs' scratch, all under tmp/<skill>/teams/<team>/."""

    def __init__(self, paths, slug):
        if not TEAM_PATTERN.match(slug or ''):
            raise ValueError(f'{slug!r} is not a team name; use lowercase letters, digits and dashes')
        self.workspace = paths.workspace
        self.slug = slug
        self.home = paths.teams / slug
        self.session = self.home / 'session.json'
        self.archive = self.home / 'sessions'
        self.runs = self.workspace / 'output' / 'step' / SKILL / slug


def write_json(path, document):
    """Write beside the target, flush to disk, then rename over it: readers see the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return None


def alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_holder(path):
    try:
        return int(path.read_text(encoding='ascii').strip() or 0)
    except (FileNotFoundError, ValueError):
        return 0


class PidLock:
    """Held while the PID written in the file is alive.

    The file appears with its PID already inside (written to a private name, then hard-linked into place, which fails
    when the lock exists). A stale file is removed only under a second exclusive guard file, and only if it still names
    the dead PID, so two processes breaking the same stale lock cannot remove each other's fresh one.
    """

    def __init__(self, path):
        self.path = path
        self.held = False

    def acquire(self):
        """Return 0 once held, or the PID of the live process holding it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        private = self.path.with_name(f'.{self.path.name}.{os.getpid()}')
        private.write_text(str(os.getpid()), encoding='ascii')
        try:
            for _ in range(100):
                try:
                    os.link(private, self.path)
                except FileExistsError:
                    holder = lock_holder(self.path)
                    if holder == os.getpid() or (holder and alive(holder)):
                        return holder
                    self.break_stale(holder)
                    continue
                self.held = True
                return 0
        finally:
            private.unlink(missing_ok=True)
        raise RuntimeError(f'could not take {self.path}; remove it if no session server is running')

    def break_stale(self, stale):
        guard = self.path.with_name(self.path.name + '.break')
        try:
            os.close(os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            # A breaker that died leaves its guard behind; it expires after a few seconds.
            try:
                if time.time() - guard.stat().st_mtime > 10:
                    guard.unlink()
            except FileNotFoundError:
                pass
            time.sleep(0.05)
            return
        try:
            if lock_holder(self.path) == stale:
                self.path.unlink(missing_ok=True)
        finally:
            guard.unlink(missing_ok=True)

    def release(self):
        if self.held and lock_holder(self.path) == os.getpid():
            self.path.unlink(missing_ok=True)
        self.held = False


DEFAULT_GITHUB_HOST = 'github.com'


def github_host():
    """The GitHub host a plain owner/repo names: $GH_HOST, as for gh (a GitHub Enterprise Server), else github.com."""
    return (os.environ.get('GH_HOST') or DEFAULT_GITHUB_HOST).strip().lower() or DEFAULT_GITHUB_HOST


def first_line(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None, ''
    lines = (result.stdout or result.stderr).strip().splitlines()
    return result.returncode, lines[0] if lines else ''


# How gh says it could not verify a TLS certificate: in the Claude Code sandbox on macOS, every request (x509: OSStatus -26276).
TLS_FAILURE = re.compile(r'x509|failed to verify certificate', re.I)


def github_gh(host=DEFAULT_GITHUB_HOST):
    """Whether the GitHub CLI is signed in to host, and as whom."""
    gh = shutil.which('gh')
    login_command = 'gh auth login' if host == DEFAULT_GITHUB_HOST else f'gh auth login --hostname {host}'
    if not gh:
        return {'status': 'missing', 'detail': f'Install the GitHub CLI (https://cli.github.com) and run `{login_command}`; '
                                               'pull requests and branch rules are read through it.'}
    _, version = first_line([gh, '--version'])
    code, login = first_line([gh, 'api', '--hostname', host, 'user', '--jq', '.login'])
    if code == 0 and login:
        return {'status': 'authenticated', 'version': version, 'login': login}
    if code is not None and TLS_FAILURE.search(login):
        # gh is signed in but cannot verify TLS here (an agent's sandbox on macOS); its token may still work from Python.
        through = github_api.login(host)
        if through['status'] == 'authenticated':
            return {'status': 'authenticated', 'version': version, 'login': through['login'], 'api': 'github_api.py',
                    'note': 'gh cannot verify TLS here; read the API with scripts/github_api.py, which sends gh\'s token from Python.'}
        return {'status': 'unauthenticated', 'version': version,
                'detail': f'gh cannot verify TLS here ({login}), and its token did not work from Python either: {through["detail"]}'}
    return {'status': 'unauthenticated', 'version': version,
            'detail': f'Run `{login_command}` in a terminal to include pull requests and branch rules.'}


def github_ssh(host=DEFAULT_GITHUB_HOST, user='git', port=None):
    """Whether `ssh -T git@host` authenticates, and as whom. Never prompts and never edits known_hosts."""
    ssh = shutil.which('ssh')
    if not ssh:
        return {'status': 'missing', 'detail': 'Optional. Without ssh, clone over HTTPS.'}
    target = f'{user}@{host}'
    try:
        result = subprocess.run([ssh, '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', *(['-p', str(port)] if port else []), target],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {'status': 'unreachable', 'detail': f'{host} did not answer over SSH within 20 seconds.'}
    # GitHub greets an authenticated key by name and then closes with exit status 1, since it offers no shell.
    output = result.stdout + result.stderr
    greeting = re.search(r'Hi ([\w./-]+)! You.ve successfully authenticated', output)
    if greeting:
        return {'status': 'authenticated', 'login': greeting[1]}
    if 'Host key verification failed' in output:
        return {'status': 'unknown-host', 'detail': f'{host} is not in known_hosts yet; run `ssh -T {target}` once in a terminal.'}
    if 'Permission denied' in output:
        keys = 'https://github.com/settings/keys' if host == DEFAULT_GITHUB_HOST else f'https://{host}/settings/keys'
        return {'status': 'unauthenticated', 'detail': f'No SSH key {host} accepts; add one ({keys}) or sign in with gh.'}
    return {'status': 'unreachable', 'detail': (output.strip().splitlines() or [f'ssh to {host} failed'])[-1]}


def host_access(host, user='git', port=None, ssh_host=None):
    """How this machine reaches one GitHub host: {gh, ssh}, each a status with the login it authenticates as.

    SSH is checked at the endpoint the repository named: the ssh host (an alias, when that is what was written), the
    user and the port. A port or alias other than git@host on port 22 is recorded as ssh_target so a later refresh
    probes the same endpoint."""
    ssh_host = ssh_host or host
    entry = {'gh': github_gh(host), 'ssh': github_ssh(ssh_host, user, port)}
    if not (user == 'git' and port is None and ssh_host == host):
        entry['ssh_target'] = {'user': user, 'port': port, 'host': ssh_host}
    return entry


def ssh_rank(host, ssh):
    """How specific an SSH endpoint is. A port or an alias outranks a plain hostname probe."""
    if not isinstance(ssh, dict):
        return 0
    rank = 0
    if ssh.get('port'):
        rank += 4
    if ssh.get('user') not in (None, 'git'):
        rank += 1
    if ssh.get('host') and ssh.get('host') != host:
        rank += 2
    return rank


def iter_targets(hosts):
    """host -> ssh endpoint (or None) from a mix of hostnames and {host, ssh} targets, keeping the most specific."""
    grouped = {}
    for item in hosts or ():
        if isinstance(item, str):
            host, ssh = item, None
        elif isinstance(item, dict):
            host = item.get('host')
            ssh = item.get('ssh') if isinstance(item.get('ssh'), dict) else None
        else:
            continue
        if not isinstance(host, str) or not host:
            continue
        if host not in grouped or ssh_rank(host, ssh) > ssh_rank(host, grouped[host]):
            grouped[host] = ssh
    return grouped


GIT_MISSING_DETAIL = 'Install Git (https://git-scm.com/downloads); discovery reads history through it.'


def checkout_without_git(sources):
    """A local checkout was named, and Git is not installed, so reading its origin would crash instead of explaining."""
    if shutil.which('git'):
        return False
    for source in sources or ():
        try:
            if describe_source(source).get('kind') == 'path':
                return True
        except ValueError:
            continue
    return False


def tool_report(hosts=()):
    """What the analysis runs on. Git is required, and so is a way into each repository's GitHub host: gh or ssh.

    gh and ssh are only looked for here, which needs no network. Signing in is checked per host, and only for the
    `hosts` repositories name (github.com, a GitHub Enterprise Server, an ssh alias): a team whose repositories live
    on its own GitHub server never has github.com checked, and nothing is checked before a repository is named."""
    tools = {'python': {'status': 'ok', 'version': platform.python_version()}}
    git = shutil.which('git')
    code, version = first_line([git, '--version']) if git else (None, '')
    tools['git'] = {'status': 'ok', 'version': version} if code == 0 else {'status': 'missing', 'detail': GIT_MISSING_DETAIL}
    gh = shutil.which('gh')
    code, version = first_line([gh, '--version']) if gh else (None, '')
    tools['gh'] = {'status': 'ok', 'version': version} if code == 0 else {
        'status': 'missing', 'detail': 'Install the GitHub CLI (https://cli.github.com); pull requests and branch rules are read through it.'}
    tools['ssh'] = {'status': 'ok'} if shutil.which('ssh') else {'status': 'missing', 'detail': 'Optional. Without ssh, clone over HTTPS.'}
    tools['github_host'] = github_host()
    grouped = iter_targets(hosts)
    tools['hosts'] = {}
    for host in sorted(grouped):
        ssh = grouped[host] or {}
        tools['hosts'][host] = host_access(host, ssh.get('user') or 'git', ssh.get('port'), ssh.get('host') or host)
    try:
        import jsonschema  # noqa: F401  (the report renderer validates with it)
        tools['jsonschema'] = {'status': 'ok'}
    except ImportError:
        tools['jsonschema'] = {'status': 'missing', 'detail': 'Needed to render the interview: python3 -m pip install -r '
                               + str(SKILL_DIR.relative_to(SKILL_DIR.parents[1]) / 'scripts' / 'requirements.txt')}
    tools['checked_at'] = now()
    return tools


TOOL_NAMES = ('python', 'git', 'gh', 'ssh', 'jsonschema')


def access_entry(tools, host=None):
    """The {gh, ssh} pair the tool report holds for host (the default host when None); {} when it was not checked."""
    tools = tools or {}
    return (tools.get('hosts') or {}).get(host or tools.get('github_host', DEFAULT_GITHUB_HOST)) or {}


def signed_in(entry):
    return [name for name in ('gh', 'ssh') if (entry.get(name) or {}).get('status') == 'authenticated']


def access(tools, host=None, repositories=()):
    """Whether the analysis may start: gh or ssh is signed in to the GitHub host. {ok, host, via, message, fix}.

    Without either, nothing can tell whose repositories these are or read their pull requests, so nothing is
    queued and no analysis is handed out; the page checks again by itself until one of them works. Asked about no
    host in particular, the hosts are those the report checked and those the repositories name; before any is
    named nothing has been checked, and nothing stands in the way of adding the first repository."""
    tools = tools or {}
    named = [r.get('host') for r in repositories or () if r.get('host')]
    candidates = [host] if host else list(dict.fromkeys([*(tools.get('hosts') or {}), *named]))
    if not candidates:
        return {'ok': True, 'host': None, 'via': [], 'message': None, 'fix': []}
    # Any GitHub host this machine is signed in to opens the session.
    for candidate in candidates:
        via = signed_in(access_entry(tools, candidate))
        if via:
            return {'ok': True, 'host': candidate, 'via': via, 'message': None, 'fix': []}
    host = host or candidates[0]
    entry = access_entry(tools, host)
    fix = [entry[name]['detail'] for name in ('gh', 'ssh') if (entry.get(name) or {}).get('detail')]
    if not entry:
        fix = [f'Run `gh auth login --hostname {host}` in a terminal, or load an SSH key {host} accepts.']
    return {'ok': False, 'host': host, 'via': [], 'fix': fix,
            'message': f'Neither gh nor ssh is signed in to {host}, so the analysis does not start. '
                       'Sign in with either one; this page checks again by itself.'}


def slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-') or 'repository'


SOURCE_FORMATS = ('owner/repo, github.com/owner/repo, an https:// or git@ URL on any GitHub host (a GitHub Enterprise Server, '
                  'a port, an ssh alias), or the absolute path of a checkout whose origin is on GitHub')


def ssh_hostname(alias):
    """The host an ssh alias stands for (`Host ghe` in ~/.ssh/config), so links and gh name the real one."""
    ssh = shutil.which('ssh')
    if not ssh:
        return alias
    try:
        result = subprocess.run([ssh, '-G', alias], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return alias
    found = re.search(r'^hostname (\S+)$', result.stdout, re.M)
    return found[1].lower() if result.returncode == 0 and found else alias


def describe_source(text):
    """Parse a repository however it was written; inspect_source then checks it with git.

    An absolute path (or ~/...) is a local checkout. Otherwise: user@host:owner/repo(.git), any scheme://host/owner/repo
    (a web URL inside the repository is fine), host.tld/owner/repo without a scheme, or plain owner/repo for the
    default GitHub host. The host is whatever was written: github.com, a GitHub Enterprise Server, an ssh alias. What
    was written is kept where it matters for cloning: the ssh user and port, the web scheme and port.
    """
    text = text.strip()
    if not text:
        raise ValueError('empty repository')
    expanded = Path(os.path.expanduser(text))
    if expanded.is_absolute():
        return {'kind': 'path', 'source': text, 'path': str(expanded.resolve())}
    if text.startswith('.'):
        raise ValueError(f'{text}: local paths must be absolute, for example ~/src/repo or /Users/me/src/repo')
    ssh_user, ssh_port, web_scheme, web_port, ssh_host = 'git', None, 'https', None, None
    scp = re.match(r'^([\w.-]+)@([\w.-]+):/?(.+)$', text)
    try:
        if scp:
            ssh_user, host, path = scp.groups()
            ssh_host = host
        elif re.match(r'^[a-z][a-z0-9+.-]*://', text, re.I):
            parts = urlsplit(text)
            host, path = parts.hostname or '', parts.path
            if parts.scheme.lower() in ('ssh', 'git+ssh'):
                ssh_user, ssh_port, ssh_host = parts.username or 'git', parts.port, host
            elif parts.scheme.lower() in ('http', 'https'):
                web_scheme, web_port = parts.scheme.lower(), parts.port
        else:
            first, _, rest = text.partition('/')
            if ('.' in first or ':' in first) and rest:
                parts = urlsplit('//' + first)
                host, path, web_port = parts.hostname or '', rest, parts.port
            else:
                host, path = github_host(), text
    except ValueError:
        raise ValueError(f'{text}: not a repository; use {SOURCE_FORMATS}') from None
    host = re.sub(r'^www\.', '', host.lower())
    # Owner and name come first; a web URL may go on into /tree/main/... or /pull/12.
    segments = [s for s in path.strip('/').split('/') if s][:2]
    if len(segments) == 2:
        segments[1] = re.sub(r'\.git$', '', segments[1])
    if len(segments) != 2 or not host or not all(re.fullmatch(r'[\w.-]+', s) for s in segments):
        raise ValueError(f'{text}: not a repository; use {SOURCE_FORMATS}')
    name = '/'.join(segments)
    if ssh_host and '.' not in ssh_host:
        # An ssh alias clones as written; everything else (links, gh, the https fallback) names the host behind it.
        host = ssh_hostname(ssh_host)
    ssh_host = ssh_host or host
    web = f'{web_scheme}://{host}' + (f':{web_port}' if web_port else '')
    ssh_url = f'ssh://{ssh_user}@{ssh_host}:{ssh_port}/{name}.git' if ssh_port else f'{ssh_user}@{ssh_host}:{name}.git'
    described = {'kind': 'url', 'source': text, 'name': name, 'host': host, 'key': f'{host}/{name}'.lower(),
                 'link': f'{web}/{name}', 'https_url': f'{web}/{name}.git', 'ssh_url': ssh_url, 'path': None}
    # Only what departs from git@host on port 22 is recorded, so a plain GitHub repository reads as it always did.
    if (ssh_user, ssh_port, ssh_host) != ('git', None, host):
        described['ssh'] = {'user': ssh_user, 'port': ssh_port, 'host': ssh_host}
    return described


def https_credential_args(location):
    """Git `-c` arguments that offer gh's token to one HTTPS host, or [] when that does not apply.

    `credential.helper=` drops helpers that would answer for every host. The helper that remains is
    `gh auth git-credential` bound to this URL's host, and to its port when that is not 443, so a token gh holds
    (including GH_TOKEN) authenticates this call and is not offered to any other host. Nothing is written into Git's
    config. SSH URLs and local paths get no helper."""
    parts = urlsplit(location or '')
    if (parts.scheme or '').lower() != 'https' or not parts.hostname:
        return []
    gh = shutil.which('gh')
    if not gh:
        return []
    host = parts.hostname.lower()
    if parts.port and parts.port != 443:
        host = f'{host}:{parts.port}'
    helper = f'!{shlex.quote(gh)} auth git-credential'
    return ['-c', 'credential.helper=', '-c', f'credential.https://{host}.helper={helper}']


def git(*args, timeout=30, credential_for=None):
    """(ok, stdout, last stderr line) without ever prompting for a password or a host key."""
    prefix = https_credential_args(credential_for) if credential_for else []
    environment = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes -o ConnectTimeout=10'}
    try:
        result = subprocess.run(['git', *prefix, *args], capture_output=True, text=True, timeout=timeout, env=environment, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, '', 'timed out'
    lines = result.stderr.strip().splitlines()
    return result.returncode == 0, result.stdout.strip(), lines[-1] if lines else ''


def remote_head(location):
    """Whether git can clone from location, and the branch its HEAD names."""
    ok, out, error = git('ls-remote', '--symref', location, 'HEAD', credential_for=location)
    branch = re.search(r'^ref: refs/heads/(\S+)\s+HEAD$', out, re.M) if ok else None
    return ok, branch[1] if branch else None, error


def inspect_source(described, ssh_works):
    """Check with git that the repository can be cloned, and find its default branch."""
    if described['kind'] == 'path':
        directory = described['path']
        if not Path(directory).is_dir():
            raise ValueError(f'{described["source"]}: no such directory')
        ok, top, _ = git('-C', directory, 'rev-parse', '--show-toplevel', timeout=10)
        if not ok:
            raise ValueError(f'{described["source"]}: not a git repository')
        reachable, head, error = remote_head(top)
        if not reachable:
            raise ValueError(f'{described["source"]}: git cannot clone it ({error})')
        # A checkout's default branch is its origin's; HEAD is only what happens to be checked out.
        ok, origin_head, _ = git('-C', top, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', timeout=10)
        _, origin, _ = git('-C', top, 'remote', 'get-url', 'origin', timeout=10)
        default_branch = origin_head.split('/', 1)[1] if ok and '/' in origin_head else None
        if default_branch is None:
            if origin:
                _, default_branch, _ = remote_head(origin)
            else:
                default_branch = head
        return {**described, 'path': top, 'name': Path(top).name, 'key': top, 'link': None, 'origin': origin or None,
                'clone_url': top, 'default_branch': default_branch}
    order = ('ssh_url', 'https_url') if ssh_works else ('https_url', 'ssh_url')
    errors = []
    for key in order:
        reachable, head, error = remote_head(described[key])
        if reachable:
            return {**described, 'clone_url': described[key], 'default_branch': head}
        errors.append(f'{key.split("_")[0]}: {error}')
    raise ValueError(f'{described["source"]}: git cannot reach {described["name"]} ({"; ".join(errors)})')


def ssh_endpoint(described):
    """The SSH user, port and host a described repository is reached by. Defaults are git, port 22 and its GitHub host."""
    ssh = (described or {}).get('ssh') or {}
    host = (described or {}).get('host')
    return {'user': ssh.get('user') or 'git', 'port': ssh.get('port'), 'host': ssh.get('host') or host}


def probe_matches(entry, described):
    """Whether entry was probed at described's SSH endpoint. A generic probe is only the default endpoint."""
    wanted = ssh_endpoint(described)
    recorded = (entry or {}).get('ssh_target')
    if not recorded:
        return wanted['user'] == 'git' and wanted['port'] is None and wanted['host'] == (described or {}).get('host')
    return (recorded.get('user') or 'git', recorded.get('port'), recorded.get('host')) == (
        wanted['user'], wanted['port'], wanted['host'])


def resolve_sources(texts, tools):
    """Parse and check each source; runs git, gh and ssh, so callers keep the session unlocked meanwhile.

    Every repository is a GitHub repository, taken only when gh or ssh is signed in to its host; a local checkout
    is taken as its GitHub origin, read in place. A host the tool report does not
    know yet is checked here, and what was found travels with the repository as its `access`.

    Returns (resolved, problems, fresh). fresh maps a host checked during this call to its access entry, including a
    failed sign-in, so the caller can keep that result even when nothing is queued. A saved probe is trusted only
    when it used this source's SSH user, alias and port; otherwise the endpoint is checked here."""
    tools = tools or {}
    resolved, problems, fresh, cache = [], [], {}, {}

    def signed_in_for(described):
        """The access entry for the repository's GitHub host, or a ValueError saying how to sign in there."""
        host = described['host']
        wanted = ssh_endpoint(described)
        entry = access_entry(tools, host)
        # A generic probe (hostname, port 22) does not answer for an origin on another port or alias.
        if not entry or not probe_matches(entry, described):
            key = (host, wanted['user'], wanted['port'], wanted['host'])
            entry = cache.get(key)
            if entry is None:
                entry = cache[key] = host_access(host, wanted['user'], wanted['port'], wanted['host'])
                fresh[host] = entry
        found = access({'hosts': {host: entry}}, host)
        if not found['ok']:
            raise ValueError(f'{described["source"]}: ' + ' '.join([found['message'].replace(' this page checks again by itself.', ''), *found['fix']]))
        return entry, found

    for text in texts:
        try:
            described = describe_source(text)
            if described['kind'] == 'path':
                # The analysis reads pull requests and reviews, which live on GitHub: a checkout stands in for its
                # GitHub origin, read in place instead of cloned, and is refused without one.
                local = inspect_source(described, False)
                try:
                    github = describe_source(local['origin']) if local.get('origin') else None
                except ValueError:
                    github = None
                if not github or github['kind'] != 'url':
                    why = f'its origin, {local["origin"]}, is not' if local.get('origin') else 'it has no origin, so it is not'
                    raise ValueError(f'{text}: {why} a GitHub repository. The analysis reads pull requests and reviews '
                                     'on GitHub; give a checkout of a GitHub repository, or the repository itself.')
                entry, _ = signed_in_for({**github, 'source': text})
                repository = {**local, **{k: v for k, v in github.items() if k not in ('kind', 'path', 'source')}}
            else:
                entry, found = signed_in_for(described)
                repository = inspect_source(described, 'ssh' in found['via'])
            repository['access'] = {name: {k: v for k, v in (entry.get(name) or {}).items() if k in ('status', 'login')} for name in ('gh', 'ssh')}
            resolved.append(repository)
        except ValueError as error:
            problems.append(str(error))
    return resolved, problems, fresh


def new_session(paths, team_name, invocation_prefix, tools=None):
    run_id = time.strftime('%Y%m%d-%H%M%S')
    taken = {p.name for p in paths.runs.glob('*')} | {p.stem for p in paths.archive.glob('*.json')}
    base, n = run_id, 2
    while run_id in taken:
        run_id, n = f'{base}-{n}', n + 1
    return {'schema_version': 2, 'team': paths.slug, 'team_name': team_name or paths.slug, 'run_id': run_id,
            'run_path': f'output/step/{SKILL}/{paths.slug}/{run_id}', 'scratch_path': f'tmp/{SKILL}/teams/{paths.slug}/{run_id}',
            'invocation_prefix': invocation_prefix, 'created_at': now(), 'updated_at': now(),
            'phase': 'onboarding', 'tools': tools or {}, 'repositories': [], 'events': [], 'commands': [],
            'agent': {'state': 'unknown', 'last_seen': None, 'task': None},
            'report': {'ready': False, 'rendered_at': None, 'error': None}, 'saved': None}


class Conflict(Exception):
    """A request that does not fit the session's current state; the message says why."""


class Session:
    """One team's session JSON and the condition every waiter (agent long poll, page sockets) sleeps on."""

    def __init__(self, paths, team_name=None, invocation_prefix='dollar', tools=None, hub=None):
        self.paths = paths
        self.cond = threading.Condition()
        self.version = 0
        self.port = None
        self.hub = hub
        state = read_json(paths.session)
        if not isinstance(state, dict) or state.get('schema_version') != 2 or state.get('team') != paths.slug:
            state = new_session(paths, team_name, invocation_prefix, tools)
        interrupted = state.pop('in_flight', None)
        if interrupted:
            state['commands'].insert(0, {**interrupted, 'resumed': True})
        state['agent'] = {'state': 'unknown', 'last_seen': None, 'task': None}
        self.state = state
        with self.cond:
            self.save()

    def save(self):
        """Callers hold the condition."""
        self.state['updated_at'] = now()
        write_json(self.paths.session, self.state)
        self.version += 1
        self.cond.notify_all()
        if self.hub is not None:
            self.hub.changed()

    def event(self, message, repository=None):
        # The name travels with the event, so the feed still reads well after the repository is removed.
        name = next((r['name'] for r in self.state['repositories'] if r['id'] == repository), repository)
        self.state['events'].append({'at': now(), 'repository': repository, 'name': name, 'message': message})
        del self.state['events'][:-MAX_EVENTS]

    def repository(self, repository_id):
        for repository in self.state['repositories']:
            if repository['id'] == repository_id:
                return repository
        raise Conflict(f'unknown repository {repository_id!r}; the session may have been started from scratch. Call wait again.')

    def held(self):
        """Whether an agent holds a task of this team now: handed out, and heard from recently."""
        agent = self.state['agent']
        if agent['state'] != 'working' or not agent['last_seen']:
            return False
        # last_seen is UTC; timegm reads it as such whatever the local zone and daylight saving are.
        seen = calendar.timegm(time.strptime(agent['last_seen'], '%Y-%m-%dT%H:%M:%SZ'))
        return time.time() - seen < AGENT_STALE_SECONDS

    def open(self):
        """A team with repositories that is not finished still needs an agent."""
        return bool(self.state['repositories']) and self.state['phase'] != 'finished'

    def summary(self):
        """What the team picker shows about this team."""
        counts = {}
        for repository in self.state['repositories']:
            counts[repository['status']] = counts.get(repository['status'], 0) + 1
        return {'team': self.paths.slug, 'name': self.state['team_name'], 'run_id': self.state['run_id'],
                'phase': self.state['phase'], 'repositories': [r['name'] for r in self.state['repositories']],
                'counts': counts, 'agent_working': self.held(), 'has_work': self.has_work(),
                'updated_at': self.state['updated_at'], 'created_at': self.state['created_at']}

    def check_run(self, run_id):
        """Call under the condition so a reset cannot race a run's updates."""
        if run_id is not None and run_id != self.state['run_id']:
            raise Conflict(f'run {run_id} was cancelled by Start from scratch. Stop its research and call wait again.')

    def access(self):
        """The gate for this team: gh or ssh signed in to a GitHub host its repositories name. Callers hold the condition."""
        return access(self.state['tools'], repositories=self.state['repositories'])

    def public(self):
        """What the page sees: the session plus how to draw it."""
        agents = self.hub.agents(self.paths.slug) if self.hub is not None else {}
        gate = {**self.access(), 'checking': bool(self.hub is not None and self.hub.checking),
                'checked_at': (self.state['tools'] or {}).get('checked_at')}
        return {**self.state, 'steps': [{'name': n, 'label': l} for n, l in STEPS],
                'prepare_steps': [{'name': n, 'label': l} for n, l in PREPARE_STEPS], 'agent_working': self.held(),
                'has_work': self.has_work(), 'agents': agents,
                'access': gate,
                'server': {'port': self.port, 'pid': os.getpid(), 'code': CODE_VERSION}, 'next_ready': self.next_ready()}

    def next_ready(self):
        statuses = [r['status'] for r in self.state['repositories']]
        return 'analyzed' in statuses and not any(s in ('queued', 'analyzing') for s in statuses)

    # Requests from the start command and the page.

    def add(self, resolved, added_from):
        """Queue repositories resolve_sources has already checked."""
        added = []
        known = {r['key']: r for r in self.state['repositories']}
        for described in resolved:
            existing = known.get(described['key'])
            if existing:
                if existing['status'] == 'failed':
                    existing['status'] = 'queued'
                    self.event('Queued again', existing['id'])
                continue
            ids = {r['id'] for r in self.state['repositories']}
            identifier, n = slug(described['name']), 2
            while identifier in ids:
                identifier, n = f'{slug(described["name"])}-{n}', n + 1
            repository = {**described, 'id': identifier, 'added_from': added_from, 'added_at': now(),
                          'status': 'queued', 'handed_out': False, 'steps': {}, 'current_step': None, 'message': '',
                          'revision': None, 'started_at': None, 'finished_at': None}
            if described.get('access') and described.get('host'):
                # What was learned about the repository's GitHub host is kept with the tools, so the page shows who signs in there.
                # The SSH endpoint stays with it, so a refresh probes the same user, alias and port.
                entry = described['access']
                ssh = described.get('ssh')
                if isinstance(ssh, dict):
                    entry = {**entry, 'ssh_target': {'user': ssh.get('user') or 'git', 'port': ssh.get('port'),
                                                     'host': ssh.get('host') or described['host']}}
                self.state['tools'].setdefault('hosts', {})[described['host']] = entry
            self.state['repositories'].append(repository)
            known[described['key']] = repository
            added.append(identifier)
            self.event(f'Queued {described["name"]} from the {added_from.replace("-", " ")}', identifier)
        if added and self.state['phase'] != 'onboarding':
            self.state['phase'] = 'onboarding'
        return added

    def remember_hosts(self, checked):
        """Keep the first access result learned for a host, including a sign-in that failed and queued nothing.

        A host already recorded is left as it was: the first result is what the page rechecks. A later repository
        that does queue overwrites it from add()."""
        if not isinstance(checked, dict):
            return
        hosts = self.state.setdefault('tools', {}).setdefault('hosts', {})
        for host, entry in checked.items():
            if isinstance(host, str) and host and host not in hosts and isinstance(entry, dict):
                hosts[host] = json.loads(json.dumps(entry))

    def command(self, message):
        kind = message.get('type')
        state = self.state
        problem = None
        if kind == 'add':
            # The handler resolved the sources with git before taking the lock; see Handler.resolve_page_sources.
            # A failed sign-in still leaves the host here, so the page shows the gate and can check it again.
            self.remember_hosts(message.get('checked'))
            added = self.add(message['resolved'], 'page')
            # What could be queued is kept and shown; the rest is reported after saving.
            problem = '; '.join(message['problems']) or (None if added else 'Already in this session.')
        elif kind in ('remove', 'retry'):
            repository = self.repository(str(message.get('id')))
            if kind == 'remove':
                if repository['status'] not in ('queued', 'failed'):
                    raise Conflict('Only a queued or failed repository can be removed.')
                state['repositories'].remove(repository)
                self.event(f'Removed {repository["name"]}')
            else:
                if repository['status'] != 'failed':
                    raise Conflict('Only a failed repository can be retried.')
                repository.update(status='queued', handed_out=False, message='')
                self.event('Queued again', repository['id'])
        elif kind == 'next':
            if not self.next_ready():
                raise Conflict('Wait until every repository is analyzed (or remove the failed ones).')
            state['phase'] = 'finalizing'
            state['commands'] = [c for c in state['commands'] if c['type'] != 'finalize']
            state['commands'].append({'type': 'finalize', 'at': now(),
                                      'repositories': [r['id'] for r in state['repositories'] if r['status'] == 'analyzed']})
            self.event('You asked for the interview')
        elif kind == 'back':
            state['phase'] = 'onboarding'
        elif kind == 'reset':
            self.paths.archive.mkdir(parents=True, exist_ok=True)
            write_json(self.paths.archive / (state['run_id'] + '.json'), state)
            fresh = new_session(self.paths, state['team_name'], state['invocation_prefix'], state['tools'])
            # The agent learns on its next wait that its work belongs to the archived run.
            fresh['commands'].append({'type': 'reset', 'at': now(), 'previous_run': state['run_path']})
            fresh['agent'] = state['agent']
            fresh['events'].append({'at': now(), 'repository': None,
                                    'message': f'Started from scratch; the previous session is kept as tmp/{SKILL}/teams/{self.paths.slug}/sessions/{state["run_id"]}.json'})
            self.state = fresh
        elif kind == 'interview':
            saved = {key: message.get(key) for key in ('interview', 'touched', 'invocation_prefix', 'handoff')}
            if not isinstance(saved['interview'], dict) or not isinstance(saved['handoff'], str):
                raise Conflict('interview state is incomplete')
            state['saved'] = {**saved, 'saved_at': now()}
        elif kind in ('step2', 'finish'):
            if not state['report']['ready']:
                raise Conflict('The interview is not ready yet.')
            handoff = message.get('handoff')
            if not isinstance(handoff, str) or not handoff.strip():
                raise Conflict('The step 2 command is missing.')
            if state['saved'] is not None:
                state['saved']['handoff'] = handoff
            state['commands'] = [c for c in state['commands'] if c['type'] not in ('step2', 'finish')]
            state['commands'].append({'type': kind, 'at': now(), 'handoff': handoff})
            if kind == 'finish':
                state['phase'] = 'finished'
                self.event('You finished the interview; the agent is recording your decisions')
            else:
                self.event('You asked the agent to run step 2')
        else:
            raise Conflict(f'unknown command {kind!r}')
        self.save()
        if problem:
            raise Conflict(problem)

    # Requests from the agent.

    def has_work(self):
        """Whether this team has something for an agent: a command, or a repository queued or being analyzed."""
        return bool(self.state['commands'] or self.state.get('in_flight')
                    or any(r['status'] in ('queued', 'analyzing') for r in self.state['repositories']))

    def take(self):
        """The team's next task, marked as held by the agent it goes to; None when there is nothing or it is held.

        Callers hold the condition. A command left in flight by an agent that stopped calling in is handed out again."""
        if self.held():
            return None
        state = self.state
        task = None
        if state.get('in_flight'):
            task = {**state['in_flight'], 'resumed': True}
        elif state['commands']:
            task = state['commands'].pop(0)
            if task['type'] in ('finalize', 'step2', 'finish'):
                state['in_flight'] = task.copy()
            if task['type'] == 'finalize':
                state['preparing'] = {'started_at': now(), 'steps': {}}
                self.event('The agent is preparing the interview')
        elif self.access()['ok']:
            # No analysis is handed out while neither gh nor ssh is signed in; the page says so and checks again.
            for repository in state['repositories']:
                if repository['status'] == 'analyzing':
                    break
            else:
                repository = next((r for r in state['repositories'] if r['status'] == 'queued'), None)
                if repository:
                    repository.update(status='analyzing', started_at=now())
                    self.event('The agent started', repository['id'])
            if repository:
                task = {'type': 'analyze', 'resumed': repository['handed_out'], 'repository': repository}
                repository['handed_out'] = True
        if task is None:
            return None
        task = {**task, 'team': state['team'], 'team_name': state['team_name'], 'run_path': state['run_path'],
                'scratch_path': state['scratch_path'], 'run_id': state['run_id']}
        subject = task['repository']['id'] if task['type'] == 'analyze' else None
        state['agent'].update(state='working', last_seen=now(), task={'type': task['type'], 'repository': subject})
        self.save()
        return task

    def release(self):
        """The agent is done with its task here: returning for another one acknowledges the command it held."""
        with self.cond:
            self.state.pop('in_flight', None)
            self.state['agent'].update(state='idle', last_seen=now(), task=None)
            self.save()

    def progress(self, repository_id, step, status, done, total, message, run_id=None):
        if step not in STEP_NAMES:
            raise Conflict(f'unknown step {step!r}; use one of {", ".join(STEP_NAMES)}')
        if status not in STEP_STATUSES:
            raise Conflict(f'unknown status {status!r}')
        with self.cond:
            self.check_run(run_id)
            repository = self.repository(repository_id)
            if repository['status'] == 'analyzed':
                # Finished means the analysis is in discovery.json and the page may offer the interview; later steps would
                # mean it was not.
                raise Conflict(f'{repository_id} is already finished. Report every step before finish, then call wait.')
            previous = repository['steps'].get(step, {})
            total = previous.get('total') if total is None else total
            done = (total if status == 'done' and total is not None else previous.get('done')) if done is None else done
            for value in (done, total):
                if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                    raise Conflict('Progress counts must be non-negative integers.')
            if total is not None and done is not None and done > total:
                raise Conflict('Progress done cannot exceed total.')
            if status == 'done' and total is not None and done != total:
                raise Conflict('Complete the reported total, or mark the step skipped with the remaining coverage explained.')
            if repository['status'] in ('queued', 'failed'):
                repository.update(status='analyzing', started_at=repository['started_at'] or now())
            repository['steps'][step] = {'status': status, 'done': done, 'total': total, 'message': message, 'updated_at': now()}
            repository['current_step'] = step
            repository['message'] = message
            label = dict(STEPS)[step]
            count = f' ({done}/{total})' if total else ''
            outcome = {'done': 'Complete', 'skipped': 'Skipped', 'failed': 'Failed', 'running': 'In progress'}[status]
            self.event(f'{label}{count}: {outcome}' + (f' · {message}' if message else ''), repository_id)
            self.state['agent'].update(state='working', last_seen=now())
            self.save()

    def finish(self, repository_id, outcome, revision, message, run_id=None):
        with self.cond:
            self.check_run(run_id)
            repository = self.repository(repository_id)
            unfinished = [name for name, entry in repository['steps'].items() if entry['status'] == 'running']
            if outcome == 'analyzed' and unfinished:
                raise Conflict('Close running steps before finishing: ' + ', '.join(unfinished) + '. Report done, skipped or failed with coverage explained.')
            # The page offers the interview once every repository is finished, so finishing means all of it is done,
            # discovery.json included: each step reported done, or skipped or failed with the reason.
            unreported = [name for name in STEP_NAMES if name not in repository['steps']]
            if outcome == 'analyzed' and unreported:
                raise Conflict('Report every step before finishing; not reported yet: ' + ', '.join(unreported) +
                               '. Finish only once the repository is written into discovery.json.')
            repository.update(status=outcome, finished_at=now(), message=message, current_step=None)
            if revision:
                repository['revision'] = revision
            self.event(('Analyzed' if outcome == 'analyzed' else 'Failed') + (f': {message}' if message else ''), repository_id)
            self.state['agent'].update(state='working', last_seen=now(), task=None)
            self.save()

    def prepare(self, step, status, message, run_id=None):
        """A step of preparing the interview, for the page to show while the maintainer waits."""
        if step not in PREPARE_NAMES:
            raise Conflict(f'unknown step {step!r}; use one of {", ".join(PREPARE_NAMES)}')
        if status not in STEP_STATUSES:
            raise Conflict(f'unknown status {status!r}')
        with self.cond:
            self.check_run(run_id)
            self.mark_prepared(step, status, message)
            self.state['agent'].update(state='working', last_seen=now())
            self.save()

    def mark_prepared(self, step, status, message):
        """Callers hold the condition and save."""
        preparing = self.state.setdefault('preparing', {'started_at': now(), 'steps': {}})
        previous = preparing['steps'].get(step) or {}
        preparing['steps'][step] = {'status': status, 'message': message, 'updated_at': now(),
                                    'attempts': previous.get('attempts', 0) + (step == 'render' and status == 'running')}
        preparing['current'] = step
        outcome = {'done': 'Complete', 'skipped': 'Skipped', 'failed': 'Failed', 'running': 'In progress'}[status]
        self.event(f'Interview · {dict(PREPARE_STEPS)[step]}: {outcome}' + (f' · {message}' if message else ''))

    def heartbeat(self):
        """A checkpoint shows the agent is alive; the page says when it last heard from it. Callers hold the condition."""
        self.state['agent']['last_seen'] = now()
        self.save()

    def note(self, message, run_id=None):
        with self.cond:
            self.check_run(run_id)
            self.event(message)
            self.state['agent'].update(state='working', last_seen=now())
            self.save()

    def discovery(self):
        return self.paths.workspace / self.state['run_path'] / 'discovery.json'

    def render(self, mode, token=None):
        """Render the run's report through the skill's renderer; errors are the agent's to fix."""
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            from render_report import render
        except ImportError as error:
            raise Conflict(f'the report renderer cannot load ({error}); install scripts/requirements.txt') from error
        live = {'mode': mode, 'port': self.port, 'run_id': self.state['run_id'], 'code': CODE_VERSION,
                'team': self.paths.slug, 'team_name': self.state['team_name'], 'base': f'/t/{self.paths.slug}',
                'run_path': self.state['run_path'], 'scratch_path': self.state['scratch_path']}
        if token:
            live['token'] = token
        try:
            return render(self.discovery(), live=live, saved=self.state['saved'])
        except (OSError, ValueError) as error:
            raise Conflict(f'cannot render {self.state["run_path"]}/discovery.json: {error}') from error

    def publish_report(self, run_id=None):
        with self.cond:
            self.check_run(run_id)
            self.mark_prepared('render', 'running', '')
            try:
                page = self.render('static')
            except Conflict as error:
                self.state['report'].update(error=str(error))
                self.mark_prepared('render', 'failed', 'the agent is fixing what the check found')
                self.save()
                raise
            target = self.discovery().parent / 'report.html'
            descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix='.report-', suffix='.html')
            try:
                with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                    stream.write(page)
                os.replace(temporary, target)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
            if (self.state.get('in_flight') or {}).get('type') == 'finalize':
                self.state.pop('in_flight', None)
            self.state['report'] = {'ready': True, 'rendered_at': now(), 'error': None}
            self.mark_prepared('render', 'done', '')
            if self.state['phase'] != 'finished':
                self.state['phase'] = 'report'
            self.event('The interview is ready')
            self.save()
            return str(target.relative_to(self.paths.workspace))


class Hub:
    """Every team's session in one server, and the agents that work through them.

    An agent asks for the next task from any team; teams take turns, and a team whose task an agent holds is skipped,
    so one agent serves every team one task at a time and more agents work on different teams at once. The signal
    condition only counts changes: it is never held while a session's condition is taken, so the two cannot deadlock.
    """

    def __init__(self, paths):
        self.paths = paths
        self.table = threading.Lock()
        self.sessions = {}
        self.signal = threading.Condition()
        self.version = 0
        self.waiting = 0
        self.last_served = None
        self.port = None
        self.invocation_prefix = 'dollar'
        self.tools = {}
        self.checking = False
        self.checked = -1e9

    def changed(self):
        with self.signal:
            self.version += 1
            self.signal.notify_all()

    def recheck(self, older_than=0.0):
        """Look at gh, ssh and the rest again, in the background, and give every team what was found.

        The page asks for this, and asks by itself while access is missing, so signing in with `gh auth login` in a
        terminal opens the session without restarting anything. older_than skips a check made that recently."""
        with self.table:
            if self.checking or time.monotonic() - self.checked < older_than:
                return False
            self.checking = True

        def work():
            try:
                sessions = list(self.sessions.values())
                targets = []

                def take(host, ssh):
                    if not host:
                        return
                    targets.append({'host': host, 'ssh': ssh} if isinstance(ssh, dict) else host)

                for host, entry in ((self.tools or {}).get('hosts') or {}).items():
                    take(host, entry.get('ssh_target') if isinstance(entry, dict) else None)
                for session in sessions:
                    for repository in session.state.get('repositories') or []:
                        take(repository.get('host'), repository.get('ssh'))
                    for host, entry in ((session.state.get('tools') or {}).get('hosts') or {}).items():
                        take(host, entry.get('ssh_target') if isinstance(entry, dict) else None)
                tools = tool_report(targets)
                self.tools = tools
                for session in sessions:
                    with session.cond:
                        before = session.access()['ok']
                        session.state['tools'] = json.loads(json.dumps(tools))
                        after = session.access()
                        if after['ok'] != before:
                            session.event(f'GitHub access works now ({", ".join(after["via"])}); repositories can be added' if after['ok']
                                          else 'GitHub access was lost: neither gh nor ssh is signed in')
                        session.save()
            finally:
                with self.table:
                    self.checking = False
                    self.checked = time.monotonic()
                self.changed()

        self.changed()
        threading.Thread(target=work, daemon=True).start()
        return True

    def session(self, slug, name=None, create=False):
        """The team's session, loaded on first use; created only when asked."""
        team = self.paths.team(slug)
        with self.table:
            session = self.sessions.get(slug)
            if session is None:
                if not create and not team.session.exists():
                    raise Conflict(f'no team {slug!r} in this workspace; pick or name it on the page, or start with --team.')
                session = Session(team, name, self.invocation_prefix, self.tools, hub=self)
                session.port = self.port
                self.sessions[slug] = session
        if session.hub is None:
            session.hub = self
        return session

    def has_team(self, name):
        """Whether a team by this name already exists here; one named after a repository before the check can continue."""
        try:
            slug = team_slug(name)
        except ValueError:
            return False
        return slug in self.sessions or self.paths.team(slug).session.exists()

    def all_sessions(self):
        for slug in sorted(set(self.paths.known_teams()) | set(self.sessions)):
            yield self.session(slug)

    def agents(self, viewer=None):
        """What any team's page says about the agents: who is waiting, which teams they are working on.

        Reads other teams' state without their locks; a page refresh is not worth a lock order."""
        working = [{'team': s.paths.slug, 'name': s.state['team_name']} for s in list(self.sessions.values()) if s.held()]
        return {'waiting': self.waiting, 'working_on': working, 'running': bool(self.waiting or working)}

    def teams(self):
        summaries = []
        for session in self.all_sessions():
            with session.cond:
                summaries.append(session.summary())
        summaries.sort(key=lambda team: team['updated_at'], reverse=True)
        return {'teams': summaries, 'agents': self.agents(), 'invocation_prefix': self.invocation_prefix}

    def take_any(self):
        """The next task from the team after the one served last, round robin by creation."""
        sessions = sorted(self.all_sessions(), key=lambda s: (s.state['created_at'], s.paths.slug))
        slugs = [s.paths.slug for s in sessions]
        start = slugs.index(self.last_served) + 1 if self.last_served in slugs else 0
        for session in sessions[start:] + sessions[:start]:
            with session.cond:
                task = session.take()
            if task:
                self.last_served = session.paths.slug
                return task
        return None

    def wait(self, timeout, release=None):
        """Release the team the agent just worked for, then block until any team has a task for it."""
        if release:
            self.session(release).release()
        deadline = time.monotonic() + timeout
        with self.signal:
            self.waiting += 1
            self.version += 1
            self.signal.notify_all()
        try:
            while True:
                with self.signal:
                    seen = self.version
                task = self.take_any()
                if task:
                    return task
                with self.signal:
                    while self.version == seen:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return {'type': 'idle', 'team': None}
                        self.signal.wait(remaining)
        finally:
            with self.signal:
                self.waiting -= 1
                self.version += 1
                self.signal.notify_all()


# WebSocket framing (RFC 6455), enough for one page talking JSON text messages.

def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode('ascii')).digest()).decode('ascii')


def encode_frame(payload, opcode=1):
    length = len(payload)
    if length < 126:
        header = struct.pack('!BB', 0x80 | opcode, length)
    elif length < 65536:
        header = struct.pack('!BBH', 0x80 | opcode, 126, length)
    else:
        header = struct.pack('!BBQ', 0x80 | opcode, 127, length)
    return header + payload


def read_exact(stream, count):
    data = b''
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def read_frame(stream, require_mask=True):
    """(fin, opcode, payload), or None when the peer went away."""
    head = read_exact(stream, 2)
    if head is None:
        return None
    fin, opcode, masked, length = bool(head[0] & 0x80), head[0] & 0x0F, bool(head[1] & 0x80), head[1] & 0x7F
    if require_mask and not masked:
        raise ValueError('client frames must be masked')
    if length == 126:
        extra = read_exact(stream, 2)
        length = struct.unpack('!H', extra)[0] if extra else None
    elif length == 127:
        extra = read_exact(stream, 8)
        length = struct.unpack('!Q', extra)[0] if extra else None
    if length is None:
        return None
    if length > MAX_MESSAGE:
        raise ValueError('message too large')
    mask = read_exact(stream, 4) if masked else b''
    payload = read_exact(stream, length) if length else b''
    if mask is None or payload is None:
        return None
    if masked and length:
        key = (mask * (length // 4 + 1))[:length]
        payload = (int.from_bytes(payload, 'big') ^ int.from_bytes(key, 'big')).to_bytes(length, 'big')
    return fin, opcode, payload


def read_message(stream, send):
    """The next text message, answering pings on the way; None once the connection closes."""
    parts = []
    while True:
        frame = read_frame(stream)
        if frame is None:
            return None
        fin, opcode, payload = frame
        if opcode == 8:
            send(encode_frame(payload[:2], 8))
            return None
        if opcode == 9:
            send(encode_frame(payload, 10))
            continue
        if opcode == 10:
            continue
        parts.append(payload)
        if fin:
            return b''.join(parts).decode('utf-8')


# The page the user onboards repositories from.

def page_shell(port, script_name, config, title, body):
    """A page of the session server: the report's look, one inline script pinned by hash, connections only home."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from render_report import FAVICON, STYLE  # the report's look; the renderer itself needs jsonschema only when called
    script = (SKILL_DIR / 'assets' / script_name).read_text(encoding='utf-8')
    digest = base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode('ascii')
    data = json.dumps({**config, 'port': port, 'code': CODE_VERSION}).replace('<', '\\u003c')
    origins = f'http://127.0.0.1:{port} http://localhost:{port} ws://127.0.0.1:{port} ws://localhost:{port}'
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; script-src 'sha256-{digest}'; connect-src {origins}; base-uri 'none'; form-action 'none'">
{FAVICON}<title>{html.escape(title)}</title><style>{STYLE}{SESSION_STYLE}</style></head>
<body>{body}
<script id="session-data" type="application/json">{data}</script>
<script>{script}</script></body></html>'''


def teams_page(port, token):
    body = '''<header><div class="eyebrow">xmemory · Analyze repositories</div><h1>Which team are you onboarding?</h1>
<p>Each team keeps its own repositories, analysis and interview. Several teams can be onboarded at once: open each in its own tab.</p></header>
<div class="layout"><nav aria-label="Sections"><a href="#new-team">New team</a><a href="#existing-teams">Continue</a></nav><main>
<p id="connection" class="connection" role="status">Not connected</p>
<section id="new-team"><h2>Start a team</h2>
<div class="add-row"><input id="team-name" type="text" autocomplete="off" spellcheck="false" aria-label="Team name" placeholder="Team name, for example Payments Platform">
<button id="open-team" type="button">Start</button></div>
<p class="meta">Typing the name of a team that already exists continues it.</p>
<p id="team-status" class="meta" role="status"></p><p id="agents-waiting" class="meta" role="status"></p></section>
<section id="existing-teams"><h2>Continue onboarding</h2><div id="team-list"><p class="meta">Loading…</p></div></section>
</main></div>'''
    return page_shell(port, 'teams.js', {'token': token}, 'xmemory · choose a team', body)


def session_page(port, token, team, team_name):
    base = f'/t/{team}'
    body = f'''<header><div class="eyebrow">xmemory · Analyze repositories · live session</div><h1>Onboard repositories for {html.escape(team_name)}</h1>
<p>Add the repositories to analyze. The agent works through them one at a time and reports each step here. When they are done, go on to the interview.</p>
<p class="meta run"><a class="team-switch" href="/">Switch team</a> · team <code>{html.escape(team)}</code> · <span id="run-path"></span></p></header>
<div class="layout"><nav aria-label="Session sections"><a href="#add">Add</a><a class="gated" href="#repositories">Repositories</a><a class="gated" href="#activity">Activity</a><a class="gated" href="#next">Next</a><a class="gated" href="#setup">Access</a></nav><main>
<p id="connection" class="connection" role="status">Not connected</p>
<p id="agent-status" class="note" role="status"></p>
<section id="access-gate" class="note lost" role="alert" hidden><h2>GitHub access is needed before anything starts</h2>
<p id="access-message"></p><ul id="access-fix"></ul>
<div class="actions"><button id="access-check" type="button">Check again</button></div>
<p id="access-state" class="meta" role="status"></p></section>
<section id="add"><h2>Add repositories</h2>
<div class="add-row"><input id="sources" type="text" autocomplete="off" spellcheck="false" aria-label="GitHub repositories, separated by spaces" aria-describedby="formats" placeholder="owner/repo github.com/owner/repo ~/src/checkout">
<button id="onboard" type="button">Onboard</button></div>
<p id="formats" class="meta">GitHub repositories only: the analysis reads their commits, pull requests and reviews, so gh or ssh must be signed in to each repository&rsquo;s host. Write owner/repo (on github.com), host/owner/repo (a GitHub Enterprise Server), or an https:// or git@ URL, with a port or an ssh alias if you use one. A local checkout (~/src/repo, or any absolute path) stands for its GitHub origin and is read in place instead of cloned. Separate several with spaces; quote a path that contains spaces.</p>
<p id="add-status" class="meta" role="status"></p><p id="identity" class="meta"></p></section>
<div id="gated" hidden>
<section id="repositories"><h2>Repositories</h2><div id="repository-list"></div></section>
<section id="activity"><h2>Activity</h2><ol id="events" class="events"></ol></section>
<section id="next"><h2>Next</h2><p id="next-state"></p>
<div id="preparing" class="preparing" hidden role="status"><p class="wait"><span class="spinner" aria-hidden="true"></span><strong>Please wait.</strong> <span id="preparing-clock"></span></p>
<ul id="preparing-steps" class="steps"></ul><p id="preparing-heard" class="meta"></p><p id="preparing-problem" class="meta"></p></div>
<div class="actions"><button id="next-button" type="button">Next: prepare the interview</button><a id="report-link" href="{base}/report" hidden>Open the interview</a></div>
<details><summary>Start from scratch</summary><p>This team's current session is kept under <code>tmp/</code>; the new one starts with no repositories and a new run. Other teams are not affected.</p>
<div class="actions"><button id="reset" type="button" class="secondary">Start from scratch</button></div></details></section>
<section id="setup"><h2>Tools and access</h2><ul id="tools" class="tools"></ul></section>
</div></main></div>'''
    return page_shell(port, 'session.js', {'token': token, 'team': team, 'team_name': team_name, 'base': base},
                      f'{team_name} · onboard repositories', body)


SESSION_STYLE = """
.repository { border-top:1px solid var(--line); padding:14px 0 18px; }
.repository h3 { margin:0 0 4px; }
.status { display:inline-block; font-size:11px; text-transform:uppercase; letter-spacing:.08em; padding:1px 6px; border-radius:4px; margin-left:8px; color:#0c1520; background:#788ca4; vertical-align:middle; }
.status-analyzing { background:#56b5db; } .status-analyzed { background:#66bf45; } .status-failed { background:#f97316; }
.progress { display:grid; grid-template-columns:minmax(0,1fr) 48px; gap:12px; align-items:center; margin:10px 0 4px; }
.progress .bar { transition:width .4s; min-width:2px; }
.steps { list-style:none; padding:0; margin:8px 0 0; font-size:14px; }
.steps li { margin:3px 0; }
.steps .mark { display:inline-block; width:22px; color:var(--muted); }
.steps .done .mark, .steps .skipped .mark { color:var(--accent); } .steps .failed .mark { color:#f97316; } .steps .running { font-weight:600; }
.events { list-style:none; padding:0; margin:0; font-size:14px; max-height:340px; overflow:auto; }
.events li { border-top:1px solid var(--line); padding:6px 0; }
.tools li { margin:4px 0; }
button:disabled { background:#2c3b4d; color:#788ca4; cursor:not-allowed; }
.preparing { border:1px solid var(--line); border-radius:8px; padding:12px 16px; margin:0 0 14px; }
.preparing .wait { margin:0 0 6px; display:flex; gap:10px; align-items:center; }
.spinner { width:16px; height:16px; border-radius:50%; border:2px solid var(--line); border-top-color:var(--accent); animation:spin .9s linear infinite; flex:none; }
@keyframes spin { to { transform:rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .spinner { animation-duration:3s; } }
a.button { display:inline-block; background:var(--accent); color:#0c1520; font-weight:600; border-radius:7px; padding:10px 16px; text-decoration:none; }
a.button:hover { background:#82b732; }
.note.ok { border-color:#66bf45; background:#17222f; } .note.lost { border-color:#f97316; background:#17222f; }
.connection { margin:0 0 16px; font-size:14px; font-weight:600; color:#f97316; }
.connection::before { content:'●'; margin-right:6px; }
.connection.ok { color:var(--accent); }
nav a[hidden] { display:none; }
.add-row { display:flex; gap:10px; align-items:center; }
.add-row input { flex:1; min-width:0; }
.team { border-top:1px solid var(--line); padding:12px 0 14px; }
.team h3 { margin:0 0 4px; }
.team-switch { color:inherit; }
"""


class Handler(BaseHTTPRequestHandler):
    server_version = 'discovery-session'
    protocol_version = 'HTTP/1.1'

    def log_message(self, format, *args):
        sys.stderr.write('%s %s\n' % (now(), format % args))

    @property
    def hub(self):
        return self.server.hub

    def team_route(self):
        """(team, rest) for /t/<team>/rest, else (None, path)."""
        route = urlsplit(self.path).path
        match = re.match(r'^/t/([^/]+)(/.*)?$', route)
        if not match:
            return None, route
        return match[1], match[2] or ''

    def allowed_host(self):
        # A fixed Host guards against DNS rebinding: other names resolving to 127.0.0.1 are refused.
        return self.headers.get('Host') in (f'127.0.0.1:{self.server.port}', f'localhost:{self.server.port}')

    def local_post(self):
        """A POST the page or the agent's own commands sent: JSON, and from this server's origin when one is named.

        SECURITY-REVIEW: browsers always name the Origin on a POST, so a page elsewhere is refused here; the agent's
        commands (urllib) name none and are let through by the session token, which only they and our pages hold."""
        media = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        origin = self.headers.get('Origin')
        return media == 'application/json' and origin in (None, f'http://127.0.0.1:{self.server.port}', f'http://localhost:{self.server.port}')

    def authorized(self):
        token = self.headers.get('X-Session-Token') or parse_qs(urlsplit(self.path).query).get('token', [''])[0]
        return secrets.compare_digest(token, self.server.token)

    def reply(self, status, body, content_type='application/json', extra=()):
        data = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False) if content_type == 'application/json' else body).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type + '; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # SECURITY-REVIEW: every route, /api/health included, answers only under its own Host (DNS rebinding).
        if not self.allowed_host():
            return self.reply(403, {'error': 'unexpected Host'})
        team, route = self.team_route()
        if team is None and route == '/api/health':
            # Readable from any page, the saved report.html included, to tell whether its team's session is still up.
            health = {'ok': True, 'pid': os.getpid()}
            asked = parse_qs(urlsplit(self.path).query).get('team', [''])[0]
            if asked:
                try:
                    session = self.hub.session(asked)
                    health.update(team=asked, run_id=session.state['run_id'], phase=session.state['phase'])
                except (Conflict, ValueError):
                    health.update(team=asked, run_id=None)
            return self.reply(200, health, extra=[('Access-Control-Allow-Origin', '*')])
        if team is None:
            if route == '/':
                return self.reply(200, teams_page(self.server.port, self.server.token), 'text/html')
            if route == '/api/teams':
                if not self.authorized():
                    return self.reply(403, {'error': 'missing session token'})
                return self.reply(200, self.hub.teams())
            return self.reply(404, {'error': 'not found'})
        try:
            session = self.hub.session(team)
        except (Conflict, ValueError):
            # An unknown team is named on the picker, which creates it; a bookmark to one goes there.
            return self.reply(303, b'', extra=[('Location', '/')])
        if route == '':
            return self.reply(301, b'', extra=[('Location', f'/t/{team}/')])
        if route == '/':
            with session.cond:
                name = session.state['team_name']
            return self.reply(200, session_page(self.server.port, self.server.token, team, name), 'text/html')
        if route == '/report':
            with session.cond:
                if not session.state['report']['ready']:
                    return self.reply(303, b'', extra=[('Location', f'/t/{team}/')])
                try:
                    page = session.render('live', self.server.token)
                except Conflict as error:
                    return self.reply(500, '<!doctype html><meta charset="utf-8"><title>Report error</title><pre>' + html.escape(str(error)) + f'</pre><p><a href="/t/{team}/">Back</a></p>', 'text/html')
            return self.reply(200, page, 'text/html')
        if route == '/ws':
            return self.websocket(team, session)
        if route == '/api/state':
            if not self.authorized():
                return self.reply(403, {'error': 'missing session token'})
            with session.cond:
                return self.reply(200, session.public())
        self.reply(404, {'error': 'not found'})

    def team_session(self, body, create=False):
        team = body.get('team')
        if not isinstance(team, str) or not team:
            raise Conflict('this command needs --team, the team from the task')
        try:
            return self.hub.session(team, create=create)
        except ValueError as error:
            raise Conflict(str(error)) from error

    def do_POST(self):
        if not self.allowed_host():
            return self.reply(403, {'error': 'unexpected Host'})
        if not self.local_post():
            return self.reply(403, {'error': 'only JSON from this page or the agent'})
        if not self.authorized():
            return self.reply(403, {'error': 'missing session token'})
        try:
            length = int(self.headers.get('Content-Length') or 0)
            if length > MAX_MESSAGE:
                return self.reply(413, {'error': 'request too large'})
            body = json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(body, dict):
                raise ValueError('a JSON object is required')
        except ValueError as error:
            return self.reply(400, {'error': str(error)})
        route = urlsplit(self.path).path
        hub = self.hub
        try:
            if route == '/api/teams':
                # The picker names a team: a new one is created, an existing one continues.
                try:
                    slug = team_slug(body.get('name') or '', new=not hub.has_team(body.get('name') or ''))
                except ValueError as error:
                    raise Conflict(str(error)) from error
                hub.session(slug, name=str(body.get('name')).strip(), create=True)
                return self.reply(200, {'team': slug, 'url': f'/t/{slug}/'})
            if route == '/api/start':
                tools = body.get('tools') if isinstance(body.get('tools'), dict) else None
                if body.get('invocation_prefix') in ('slash', 'dollar'):
                    hub.invocation_prefix = body['invocation_prefix']
                if tools:
                    hub.tools = tools
                if not body.get('team'):
                    return self.reply(200, {'team': None, **hub.teams()})
                try:
                    slug = team_slug(body['team'], new=not hub.has_team(body['team']))
                except ValueError as error:
                    raise Conflict(str(error)) from error
                session = hub.session(slug, name=str(body['team']).strip(), create=True)
                sources = [str(s) for s in body.get('sources', [])]
                # Nothing is queued without a way into GitHub; the team and its page exist so the maintainer sees why.
                resolved, problems, fresh = resolve_sources(sources, tools if tools else json.loads(json.dumps(session.state['tools'])))
                with session.cond:
                    if body.get('invocation_prefix') in ('slash', 'dollar'):
                        session.state['invocation_prefix'] = body['invocation_prefix']
                    if tools:
                        session.state['tools'] = json.loads(json.dumps(tools))
                    # A host checked here and not already in the report is kept, including when sign-in failed.
                    session.remember_hosts(fresh)
                    added = session.add(resolved, 'command-line')
                    session.save()
                    return self.reply(200, {'team': slug, 'added': added, 'problems': problems, 'session': session.public()})
            if route == '/api/wait':
                timeout = max(1.0, min(float(body.get('timeout', 540)), 3600.0))
                release = None
                if body.get('team'):
                    release = self.team_session(body).paths.slug
                return self.reply(200, hub.wait(timeout, release))
            if route == '/api/stop':
                if body.get('team'):
                    session = self.team_session(body)
                    with session.cond:
                        session.check_run(body.get('run_id'))
                    session.release()
                    # One agent serves every team: the server stays while another team still has work in it.
                    others = [s.state['team_name'] for s in hub.all_sessions() if s is not session and s.open()]
                    if others:
                        return self.reply(200, {'stopped': False, 'still_open': others})
                for session in list(hub.sessions.values()):
                    with session.cond:
                        session.event('The session server stopped')
                        session.save()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return self.reply(200, {'stopped': True})
            session = self.team_session(body)
            if route == '/api/checkpoint':
                if not isinstance(body.get('run_id'), str) or not body['run_id']:
                    raise Conflict('checkpoint needs the task run_id')
                with session.cond:
                    session.check_run(body['run_id'])
                    session.heartbeat()
                    return self.reply(200, {'type': 'continue', 'run_id': body['run_id']})
            if route == '/api/progress':
                session.progress(str(body.get('repository')), str(body.get('step')), str(body.get('status', 'running')),
                                 body.get('done'), body.get('total'), str(body.get('message') or ''), body.get('run_id'))
                return self.reply(200, {'ok': True})
            if route == '/api/finish':
                outcome = body.get('outcome')
                if outcome not in ('analyzed', 'failed'):
                    raise Conflict('outcome must be analyzed or failed')
                session.finish(str(body.get('repository')), outcome, body.get('revision'), str(body.get('message') or ''), body.get('run_id'))
                return self.reply(200, {'ok': True})
            if route == '/api/prepare':
                session.prepare(str(body.get('step')), str(body.get('status', 'running')), str(body.get('message') or ''),
                                body.get('run_id'))
                return self.reply(200, {'ok': True})
            if route == '/api/note':
                session.note(str(body.get('message') or ''), body.get('run_id'))
                return self.reply(200, {'ok': True})
            if route == '/api/report':
                return self.reply(200, {'report': session.publish_report(body.get('run_id')),
                                        'url': f'http://127.0.0.1:{self.server.port}/t/{session.paths.slug}/report'})
        except Conflict as error:
            return self.reply(409, {'error': str(error)})
        self.reply(404, {'error': 'not found'})

    def resolve_page_sources(self, session, message):
        """Check the page's sources with git outside the lock; only these results reach the session."""
        sources = message.get('sources')
        if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
            raise Conflict('add needs a list of repositories')
        with session.cond:
            tools = json.loads(json.dumps(session.state['tools']))
        resolved, problems, fresh = resolve_sources([s for s in sources if s.strip()], tools)
        if not access(tools)['ok']:
            # The answer may have changed since the last look: the next state the page gets is a fresh one.
            self.hub.recheck(older_than=5)
        return {'type': 'add', 'resolved': resolved, 'problems': problems, 'checked': fresh}

    def websocket(self, team, session):
        origin = self.headers.get('Origin', '')
        if not self.authorized() or origin not in (f'http://127.0.0.1:{self.server.port}', f'http://localhost:{self.server.port}'):
            return self.reply(403, {'error': 'this socket belongs to the session page'})
        key = self.headers.get('Sec-WebSocket-Key')
        if not key or self.headers.get('Upgrade', '').lower() != 'websocket':
            return self.reply(400, {'error': 'WebSocket upgrade expected'})
        self.send_response(101, 'Switching Protocols')
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', accept_key(key))
        self.end_headers()
        self.close_connection = True
        write_lock = threading.Lock()
        closed = threading.Event()

        def send(frame):
            with write_lock:
                try:
                    self.wfile.write(frame)
                except OSError:
                    closed.set()

        def send_json(document):
            send(encode_frame(json.dumps(document, ensure_ascii=False).encode('utf-8')))

        hub = self.hub

        def push_state():
            # Every change, to this team or to where the agents are, reaches the page as one full state message;
            # pings keep idle sockets open.
            sent = -1
            while not closed.is_set():
                with hub.signal:
                    if hub.version == sent:
                        hub.signal.wait(20)
                    version = hub.version
                if closed.is_set():
                    return
                document = None
                with session.cond:
                    blocked = not session.access()['ok']
                if blocked:
                    # An open page keeps looking while access is missing, so signing in elsewhere shows up here.
                    hub.recheck(older_than=ACCESS_RECHECK_SECONDS)
                if version != sent:
                    with session.cond:
                        sent, document = version, {'type': 'state', 'state': session.public()}
                if document is None:
                    send(encode_frame(b'', 9))
                else:
                    send_json(document)

        pusher = threading.Thread(target=push_state, daemon=True)
        pusher.start()
        try:
            while not closed.is_set():
                text = read_message(self.rfile, send)
                if text is None:
                    break
                try:
                    message = json.loads(text)
                    if not isinstance(message, dict):
                        raise Conflict('a JSON object is required')
                    if message.get('type') == 'access-check':
                        hub.recheck()
                        send_json({'type': 'done', 'command': 'access-check'})
                        continue
                    if message.get('type') == 'add':
                        message = self.resolve_page_sources(session, message)
                    with session.cond:
                        session.command(message)
                    if message.get('type') != 'interview':
                        send_json({'type': 'done', 'command': message.get('type')})
                except (ValueError, Conflict) as error:
                    send_json({'type': 'error', 'command': message.get('type') if isinstance(message, dict) else None, 'message': str(error)})
        except (OSError, ValueError):
            pass
        finally:
            closed.set()
            with hub.signal:
                hub.signal.notify_all()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(paths):
    lock = PidLock(paths.lock)
    holder = lock.acquire()
    if holder:
        print(f'A session server is already running as PID {holder}.', file=sys.stderr)
        return 3
    httpd = None
    try:
        previous = read_json(paths.server) or {}
        # Keep the previous port when it is free, so a saved report.html still finds its session.
        for port in ([previous['port']] if isinstance(previous.get('port'), int) else []) + [0]:
            try:
                httpd = Server(('127.0.0.1', port), Handler)
                break
            except OSError:
                continue
        httpd.port = httpd.server_address[1]
        httpd.token = secrets.token_urlsafe(24)
        httpd.hub = Hub(paths)
        httpd.hub.port = httpd.port
        write_json(paths.server, {'pid': os.getpid(), 'port': httpd.port, 'token': httpd.token, 'code': CODE_VERSION,
                                  'url': f'http://127.0.0.1:{httpd.port}/', 'started_at': now(),
                                  'workspace': str(paths.workspace)})
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        print(f'{now()} serving {paths.workspace} on http://127.0.0.1:{httpd.port}/', file=sys.stderr, flush=True)
        httpd.serve_forever()
        return 0
    finally:
        if httpd is not None:
            httpd.server_close()
        lock.release()


# The agent's side.

def running_server(paths, wait_seconds=0.0):
    """The live server's details, or None. A starting server gets a moment to write its port."""
    deadline = time.monotonic() + wait_seconds
    while True:
        holder = lock_holder(paths.lock)
        info = read_json(paths.server) or {}
        if holder and alive(holder) and info.get('pid') == holder:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{info["port"]}/api/health', timeout=3) as response:
                    if json.loads(response.read()).get('pid') == holder:
                        return info
            except (OSError, ValueError):
                pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def call(info, route, body=None, timeout=30):
    request = urllib.request.Request(f'http://127.0.0.1:{info["port"]}{route}', data=json.dumps(body or {}).encode('utf-8'),
                                     headers={'Content-Type': 'application/json', 'X-Session-Token': info['token']}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read()).get('error', str(error))
        except ValueError:
            message = str(error)
        raise SystemExit(f'session: {message}')


def require_server(paths):
    info = running_server(paths, 2.0)
    if info is None:
        raise SystemExit(f'session: no session server is running for {paths.workspace}; run the start command first.')
    return info


def launch(paths):
    """Start the server detached from this command, so it outlives the agent's tool call."""
    paths.home.mkdir(parents=True, exist_ok=True)
    with open(paths.log, 'a', encoding='utf-8') as log:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--workspace', str(paths.workspace), 'serve'],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        info = running_server(paths)
        if info:
            return info
        if child.poll() is not None:
            # Exit code 3: another start won the lock in the meantime; use that server.
            info = running_server(paths, 5.0)
            if info:
                return info
            raise SystemExit(f'session: the server exited ({child.returncode}); see {paths.log.relative_to(paths.workspace)}')
        time.sleep(0.1)
    raise SystemExit(f'session: the server did not answer; see {paths.log.relative_to(paths.workspace)}')


def stop_server(paths, info, team=None, run_id=None):
    """Stop the server; with a team, release that team and stop only when no other team has an agent working."""
    result = call(info, '/api/stop', {'team': team, 'run_id': run_id})
    if not result.get('stopped'):
        return result
    deadline = time.monotonic() + 10
    while lock_holder(paths.lock) == info['pid'] and alive(info['pid']) and time.monotonic() < deadline:
        time.sleep(0.05)
    if lock_holder(paths.lock) == info['pid'] and alive(info['pid']):
        raise SystemExit(f'session: PID {info["pid"]} did not stop; stop it yourself and run the command again.')
    return result


def research(paths, run_id, command):
    """Run one owned research command, checking the team's atomic session file every five seconds for reset."""
    def current():
        state = read_json(paths.session)
        return state is not None and state.get('run_id') == run_id

    def terminate(child):
        if child.poll() is not None:
            return
        try:
            if os.name == 'posix':
                os.killpg(child.pid, signal.SIGTERM)
                # The leader may exit before its children. Give the entire group
                # its grace period, then stop any descendants still running.
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    child.poll()
                    try:
                        os.killpg(child.pid, 0)
                    except ProcessLookupError:
                        return
                    time.sleep(0.05)
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
                return
            else:
                child.terminate()
        except ProcessLookupError:
            return
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

    if not current():
        print('session: run cancelled; call wait again.', file=sys.stderr)
        return 3
    child = subprocess.Popen(command, start_new_session=True)
    try:
        while True:
            try:
                return child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if not current():
                    print('session: run cancelled by Start from scratch; stopping research. Call wait again.', file=sys.stderr)
                    return 3
    finally:
        terminate(child)


EXIT_NO_ACCESS = 3


def source_target(text):
    """{host, ssh?} a source names, or None. A local checkout contributes its origin's SSH user, alias and port.

    Reads no network. The hostname alone is not enough: an origin on a non-default SSH port has to be checked there."""
    try:
        described = describe_source(text)
        if described['kind'] == 'path':
            ok, origin, _ = git('-C', described['path'], 'remote', 'get-url', 'origin', timeout=10)
            if not (ok and origin):
                return None
            described = describe_source(origin)
        if described.get('kind') != 'url' or not described.get('host'):
            return None
    except ValueError:
        return None  # reported with the other problems once the server looks at it
    target = {'host': described['host']}
    if described.get('ssh'):
        target['ssh'] = described['ssh']
    return target


def resume_targets(paths, team_name):
    """Hosts already saved for the team, with the SSH endpoint a checkout or a failed sign-in recorded.

    A start with no new sources refreshes these instead of replacing the report with an empty one."""
    if not team_name:
        return []
    try:
        slug = team_slug(team_name)
    except ValueError:
        return []
    state = read_json(paths.team(slug).session) or {}
    targets = []
    for repository in state.get('repositories') or []:
        if isinstance(repository, dict) and repository.get('host'):
            target = {'host': repository['host']}
            if isinstance(repository.get('ssh'), dict):
                target['ssh'] = repository['ssh']
            targets.append(target)
    for host, entry in ((state.get('tools') or {}).get('hosts') or {}).items():
        target = {'host': host}
        if isinstance(entry, dict) and isinstance(entry.get('ssh_target'), dict):
            target['ssh'] = entry['ssh_target']
        targets.append(target)
    return targets


def command_start(paths, args):
    if checkout_without_git(args.sources):
        print('Git is required and was not found. ' + GIT_MISSING_DETAIL, file=sys.stderr)
        return 2
    targets = [target for target in (source_target(source) for source in args.sources) if target]
    if not args.sources:
        # Resume: re-check the hosts the saved repositories and the saved report already name.
        targets = resume_targets(paths, args.team)
    tools = tool_report(targets)
    for name in TOOL_NAMES:
        tool = tools[name]
        who = f'as {tool["login"]}' if tool.get('login') else ''
        print(' '.join(filter(None, [f'{name}:', tool['status'], who, tool.get('version'), tool.get('detail')])), file=sys.stderr)
    for host, entry in tools['hosts'].items():  # only the hosts the repositories named
        print(f'{host}: ' + ', '.join(f'{name} {entry[name]["status"]}' + (f' as {entry[name]["login"]}' if entry[name].get('login') else '')
                                      for name in ('gh', 'ssh')), file=sys.stderr)
    if tools['git']['status'] != 'ok':
        print('Git is required and was not found. ' + GIT_MISSING_DETAIL, file=sys.stderr)
        return 2
    if args.sources and not args.team:
        print('Repositories belong to a team: pass --team NAME with them, or start without them and pick the team on the page.', file=sys.stderr)
        return 2
    gate = access(tools)
    if not gate['ok']:
        # The page still opens: it says what is missing and checks again by itself, so signing in is all it takes.
        print('\n'.join([gate['message'].replace('this page checks', 'the page checks'), *gate['fix'],
                         'Nothing is queued and no analysis starts until then. Tell the maintainer, then call wait: '
                         'repositories they add once access works arrive as tasks.']), file=sys.stderr)
    info = running_server(paths)
    if info is not None and info.get('code') != code_version():
        # The skill changed since this server started; every team's session carries over through its session.json.
        print(f'Restarting the session server (PID {info["pid"]}): its code is older than the skill.', file=sys.stderr)
        stop_server(paths, info)
        info = None
    reused = info is not None
    if not reused:
        info = launch(paths)
    result = call(info, '/api/start', {'team': args.team, 'sources': args.sources, 'tools': tools,
                                       'invocation_prefix': args.invocation_prefix})
    if result['team'] is None:
        url = info['url']
        summary = {'url': url, 'reused_running_server': reused, 'team': None,
                   'teams': [{k: t[k] for k in ('team', 'name', 'phase', 'repositories', 'agent_working')} for t in result['teams']]}
    else:
        state = result['session']
        url = info['url'] + f't/{result["team"]}/'
        summary = {'url': url, 'reused_running_server': reused, 'team': state['team'], 'team_name': state['team_name'],
                   'run_id': state['run_id'], 'run_path': state['run_path'], 'scratch_path': state['scratch_path'],
                   'phase': state['phase'], 'added': result['added'], 'problems': result['problems'],
                   'repositories': [{k: r[k] for k in ('id', 'name', 'status')} for r in state['repositories']]}
    if not args.no_open:
        webbrowser.open(url)
    through = [entry['gh'] for entry in tools['hosts'].values() if (entry.get('gh') or {}).get('api')]
    if through:
        # gh is signed in but cannot reach GitHub here: say how the analysis reads the API instead.
        summary['github_api'] = through[0]['note']
    # The session's access, after the saved hosts were refreshed, is what wait will honor.
    reported = gate
    live = result.get('session') if isinstance(result.get('session'), dict) else None
    if isinstance((live or {}).get('access'), dict) and 'ok' in live['access']:
        reported = live['access']
    print(json.dumps({**summary, 'tools': {name: tools[name]['status'] for name in TOOL_NAMES},
                      'access': {k: reported[k] for k in ('ok', 'host', 'via', 'message', 'fix')}}, indent=2))
    if not reported['ok']:
        return EXIT_NO_ACCESS
    return 1 if result.get('problems') and not result.get('added') and args.sources else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--workspace', type=Path, default=Path.cwd(), help='The coordinating workspace (default: the current directory).')
    parser.add_argument('--team', help="The team: its name for start, the task's team for every other command.")
    parser.add_argument('--run-id', help='The run_id from the current task; reject updates after Start from scratch.')
    commands = parser.add_subparsers(dest='command', required=True)
    start = commands.add_parser('start', help="Start or reuse the session server, queue the team's repositories and open the page.")
    start.add_argument('sources', nargs='*', help='Repository URLs or local paths (with --team).')
    start.add_argument('--invocation-prefix', choices=('slash', 'dollar'), default='dollar',
                       help='How the harness running this skill invokes skills (slash: Claude Code, Cursor, OpenCode; dollar: Codex).')
    start.add_argument('--no-open', action='store_true', help='Do not open the page in a browser.')
    # start.sh passes its arguments after `start`, so the team is accepted there too.
    start.add_argument('--team', dest='start_team', help='The team to start, as before the command.')
    commands.add_parser('serve', help='Run the server in the foreground (start does this for you).')
    wait = commands.add_parser('wait', help="Block until any team has something to do; print it as JSON. --team releases that team's task.")
    wait.add_argument('--timeout', type=float, default=540, help='Seconds before returning {"type": "idle"} (default 540).')
    commands.add_parser('checkpoint', help='Check whether the current research run was cancelled.')
    work = commands.add_parser('research', help='Run a research command and stop it shortly after Start from scratch.')
    work.add_argument('args', nargs=argparse.REMAINDER, help='Command and arguments after -- (no shell expansion).')
    progress = commands.add_parser('progress', help="Report a step of a repository's analysis.")
    progress.add_argument('repository')
    progress.add_argument('step', choices=STEP_NAMES)
    progress.add_argument('--status', choices=STEP_STATUSES, default='running')
    progress.add_argument('--done', type=int)
    progress.add_argument('--total', type=int)
    progress.add_argument('--message', default='')
    finish = commands.add_parser('finish', help='Mark a repository analyzed or failed.')
    finish.add_argument('repository')
    finish.add_argument('--outcome', choices=('analyzed', 'failed'), default='analyzed')
    finish.add_argument('--revision')
    finish.add_argument('--message', default='')
    prepare = commands.add_parser('prepare', help='Report a step of preparing the interview.')
    prepare.add_argument('step', choices=PREPARE_NAMES)
    prepare.add_argument('--status', choices=STEP_STATUSES, default='running')
    prepare.add_argument('--message', default='')
    note = commands.add_parser('note', help="Add a line to the page's activity feed.")
    note.add_argument('message')
    commands.add_parser('report', help="Render the run's discovery.json and show the interview on the page.")
    commands.add_parser('teams', help='List the teams this workspace has started.')
    commands.add_parser('status', help="Print the team's session JSON.")
    commands.add_parser('stop', help='With --team: release the team, stopping the server when no other team has work left. Without: stop the server.')
    args = parser.parse_args()
    if getattr(args, 'start_team', None):
        if args.team and args.team != args.start_team:
            parser.error('--team is given twice with different teams')
        args.team = args.start_team
    paths = Paths(args.workspace)
    team = None
    if args.team:
        try:
            team = team_slug(args.team)
        except ValueError as error:
            parser.error(str(error))

    needs_team = ('wait', 'start', 'serve', 'stop', 'teams')
    if args.command not in needs_team and not team:
        parser.error(f'{args.command} requires --team, the team from the task')
    if args.command in ('checkpoint', 'research') and not args.run_id:
        parser.error(f'{args.command} requires --run-id from the current task')
    if args.command == 'research':
        command = args.args[1:] if args.args[:1] == ['--'] else args.args
        if not command:
            parser.error('research requires a command after --')
        return research(paths.team(team), args.run_id, command)

    if args.command == 'serve':
        return serve(paths)
    if args.command == 'start':
        args.team = args.team.strip() if args.team else None
        return command_start(paths, args)
    if args.command == 'status':
        info = running_server(paths)
        state = read_json(paths.team(team).session)
        print(json.dumps({'server': {k: info[k] for k in ('pid', 'url')} if info else None, 'session': state}, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'stop':
        info = running_server(paths)
        if info is None:
            print('No session server is running.')
            return 0
        result = stop_server(paths, info, team, args.run_id)
        if result.get('stopped'):
            print(f'Stopped the session server (PID {info["pid"]}).')
        else:
            print('Released the team; the server keeps running for ' + ', '.join(result['still_open']) + '. Call wait again.')
        return 0
    info = require_server(paths)
    if args.command == 'teams':
        result = call(info, '/api/start', {})
        print(json.dumps({k: result[k] for k in ('teams', 'agents')}, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'wait':
        try:
            print(json.dumps(call(info, '/api/wait', {'team': team, 'timeout': args.timeout}, timeout=args.timeout + 30), ensure_ascii=False, indent=2))
        except (OSError, socket.timeout):
            print(json.dumps({'type': 'stopped'}))
            return 1
        return 0
    if args.command == 'checkpoint':
        print(json.dumps(call(info, '/api/checkpoint', {'team': team, 'run_id': args.run_id})))
        return 0
    if args.command == 'progress':
        call(info, '/api/progress', {'team': team, 'repository': args.repository, 'step': args.step, 'status': args.status,
                                     'done': args.done, 'total': args.total, 'message': args.message, 'run_id': args.run_id})
    elif args.command == 'finish':
        call(info, '/api/finish', {'team': team, 'repository': args.repository, 'outcome': args.outcome, 'revision': args.revision,
                                   'message': args.message, 'run_id': args.run_id})
    elif args.command == 'prepare':
        call(info, '/api/prepare', {'team': team, 'step': args.step, 'status': args.status, 'message': args.message,
                                    'run_id': args.run_id})
    elif args.command == 'note':
        call(info, '/api/note', {'team': team, 'message': args.message, 'run_id': args.run_id})
    elif args.command == 'report':
        result = call(info, '/api/report', {'team': team, 'run_id': args.run_id}, timeout=120)
        print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
