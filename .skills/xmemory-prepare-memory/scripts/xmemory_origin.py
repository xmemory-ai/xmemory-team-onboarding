"""Which xmemory origin step 2 suggests to the maintainer before it creates anything there.

instance.py and the step 2 page use it; step 2 asks the maintainer to confirm the suggestion before its first check.

The suggestion, first that applies:
  1. $XMEM_API_URL, when exported;
  2. the api_url of the .xmemrc.json xmemcli would use from the workspace: where it last signed in;
  3. the api_url of an optional xmemory-deployment.json in the workspace;
  4. xmemcli's own default, https://api.xmemory.ai.
Nothing here reads, stores or prints a key: .xmemrc.json is read for its api_url only.
"""
import json
import os
import re
from pathlib import Path

DEFAULT_API_URL = 'https://api.xmemory.ai'
DEPLOYMENT_FILE = 'xmemory-deployment.json'
RC_FILE = '.xmemrc.json'


def normalize(url):
    """An http(s) origin without a trailing slash, or None when it is not one."""
    url = (url or '').strip()
    if not re.fullmatch(r'https?://[^\s/?#]+(/[^\s?#]*)?', url):
        return None
    return url.rstrip('/')


def rc_path(start):
    """The .xmemrc.json xmemcli reads from `start`: $XMEM_RC_DIR or `start` walking up to $HOME, then ~/.xmemrc.json."""
    home = Path.home().resolve()
    start = Path(os.environ.get('XMEM_RC_DIR') or start).resolve()
    for folder in [start, *start.parents]:
        if (folder / RC_FILE).is_file():
            return folder / RC_FILE
        if folder == home:
            break
    fallback = home / RC_FILE
    return fallback if fallback.is_file() else None


def rc_origin(start):
    """The origin xmemcli last signed in to from `start`, or None. Only api_url is read."""
    path = rc_path(start)
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path else None
    except (OSError, ValueError):
        return None
    return normalize(data.get('api_url')) if isinstance(data, dict) else None


def deployment(start):
    """The xmemory-deployment.json at or above `start` (stopping at the repository root), or {}."""
    start = Path(start).resolve()
    for folder in [start, *start.parents]:
        candidate = folder / DEPLOYMENT_FILE
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}
        if (folder / '.git').exists():
            break
    return {}


def suggest(start):
    """{api_url, source, name?, console_url?}: the origin to offer the maintainer, and why."""
    explicit = normalize(os.environ.get('XMEM_API_URL'))
    if explicit:
        return {'api_url': explicit, 'source': 'XMEM_API_URL'}
    signed = rc_origin(start)
    configured = deployment(start)
    if signed:
        found = {'api_url': signed, 'source': RC_FILE}
    elif normalize(configured.get('api_url')):
        found = {'api_url': normalize(configured['api_url']), 'source': DEPLOYMENT_FILE}
    else:
        found = {'api_url': DEFAULT_API_URL, 'source': 'xmemcli default'}
    if normalize(configured.get('api_url')) == found['api_url']:
        found.update({k: configured[k] for k in ('name', 'console_url') if configured.get(k)})
    return found


def console_for(start, api_url):
    """The console to sign in through, when the deployment file names one for this origin; xmemcli infers the rest."""
    configured = deployment(start)
    if normalize(configured.get('api_url')) == api_url and normalize(configured.get('console_url')):
        return normalize(configured['console_url'])
    return None
