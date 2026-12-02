#!/usr/bin/env python3
"""`gh api` for reading, sent from Python, for when gh itself cannot reach GitHub.

In an agent's sandbox (Claude Code's, on macOS) gh cannot verify a TLS certificate: every request fails with
`tls: failed to verify certificate: x509: OSStatus -26276`, while gh is still signed in and Python's TLS works. This
sends the same requests with the token gh holds for the host (`gh auth token`, which needs no network), so the
analysis reads pull requests, reviews and branch rules as it would through `gh api`. It leaves out the
`Connection: close` urllib puts on every request: told to close, the server closes first, and that sandbox's proxy then
delivers only the first 16 KiB of an answer (`IncompleteRead`), which a page of pull requests runs past.

  github_api.py [--hostname HOST] [--paginate] PATH               GET a REST path, as `gh api PATH`
  github_api.py [--hostname HOST] graphql -f query=... [-F n=1]   a GraphQL query, as `gh api graphql`

It prints the JSON answer; with --paginate, the pages of a list are joined into one list. -f sends a string, -F a
number, true, false or null when it reads as one, else a string, as gh does. The token goes to the host's API only and
is never printed. Standard library only.
"""
import argparse
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

DEFAULT_HOST = 'github.com'


def api_base(host):
    """Where the REST API of a GitHub host lives: api.github.com, or /api/v3 on a GitHub Enterprise Server."""
    return 'https://api.github.com' if host == DEFAULT_HOST else f'https://{host}/api/v3'


def graphql_url(host):
    return 'https://api.github.com/graphql' if host == DEFAULT_HOST else f'https://{host}/api/graphql'


def token(host):
    """The token gh would send to host: its environment variables first, as gh reads them, then `gh auth token`."""
    names = ('GH_TOKEN', 'GITHUB_TOKEN') if host == DEFAULT_HOST else ('GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')
    for name in names:
        if (os.environ.get(name) or '').strip():
            return os.environ[name].strip()
    gh = shutil.which('gh')
    if not gh:
        return None
    try:
        result = subprocess.run([gh, 'auth', 'token', '--hostname', host], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


class _KeepAliveHTTPSConnection(http.client.HTTPSConnection):
    """Leave out urllib's `Connection: close`, so the server never closes first and the whole answer arrives."""

    def putheader(self, header, *values):
        if header.lower() != 'connection':
            super().putheader(header, *values)


class _KeepAliveHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_KeepAliveHTTPSConnection, req, context=self._context)


# Proxies and TLS verification stay urllib's defaults; plain http (a test's loopback) never crosses such a proxy.
OPENER = urllib.request.build_opener(_KeepAliveHTTPSHandler)


class ApiError(Exception):
    """GitHub answered with an error, or could not be reached; the message never carries the token."""


def request(url, secret, body=None):
    """(document, Link header) of one request; a body makes it a POST."""
    headers = {'Authorization': f'Bearer {secret}', 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
               'User-Agent': 'xmemory-analyze-repos'}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    try:
        with OPENER.open(urllib.request.Request(url, data=data, headers=headers), timeout=60) as response:
            return json.loads(response.read().decode('utf-8') or 'null'), response.headers.get('Link') or ''
    except urllib.error.HTTPError as error:
        detail = error.read().decode('utf-8', 'replace')[:500]
        raise ApiError(f'HTTP {error.code} from {url.split("?")[0]}: {detail or error.reason}') from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
        raise ApiError(f'{url.split("?")[0]}: {error}') from None


def next_link(header):
    """The rel="next" URL of a Link header, or None."""
    found = re.search(r'<([^>]+)>\s*;\s*rel="next"', header or '')
    return found[1] if found else None


def get(base, path, secret, paginate=False):
    """GET path under base; with paginate, follow rel="next" and join pages that are lists."""
    url = path if path.startswith('https://') else base.rstrip('/') + '/' + path.lstrip('/')
    document, link = request(url, secret)
    if not paginate:
        return document
    pages = [document]
    while next_link(link):
        document, link = request(next_link(link), secret)
        pages.append(document)
    if all(isinstance(page, list) for page in pages):
        return [item for page in pages for item in page]
    return pages


def typed(value):
    """What -F sends: a number, true, false or null when the text reads as one, else the text."""
    if value in ('true', 'false', 'null'):
        return json.loads(value)
    if re.fullmatch(r'-?\d+', value):
        return int(value)
    return value


def fields(raw, typed_fields):
    out = {}
    for pairs, convert in ((raw, str), (typed_fields, typed)):
        for pair in pairs or []:
            name, separator, value = pair.partition('=')
            if not separator:
                raise ApiError(f'expected name=value, got {pair!r}')
            out[name] = convert(value)
    return out


def login(host):
    """{status, login} when gh's token works for host from Python, else {status, detail}."""
    secret = token(host)
    if not secret:
        return {'status': 'unauthenticated', 'detail': f'gh holds no token for {host}; run `gh auth login --hostname {host}` in a terminal.'}
    try:
        user = get(api_base(host), 'user', secret)
    except ApiError as error:
        return {'status': 'unreachable', 'detail': str(error)}
    name = user.get('login') if isinstance(user, dict) else None
    return {'status': 'authenticated', 'login': name} if name else {'status': 'unauthenticated', 'detail': f'{host} did not say whose token this is'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--hostname', default=os.environ.get('GH_HOST') or DEFAULT_HOST, help='GitHub host (default $GH_HOST, else github.com)')
    parser.add_argument('--paginate', action='store_true', help='Follow rel="next" links and join the pages')
    parser.add_argument('-f', '--raw-field', action='append', default=[], metavar='NAME=VALUE', help='GraphQL variable or query, as a string')
    parser.add_argument('-F', '--field', action='append', default=[], metavar='NAME=VALUE', help='GraphQL variable, typed as gh types it')
    parser.add_argument('path', help='A REST path such as repos/OWNER/REPO/pulls, or graphql')
    args = parser.parse_args(argv)
    secret = token(args.hostname)
    if not secret:
        print(f'gh holds no token for {args.hostname}; run `gh auth login --hostname {args.hostname}` in a terminal.', file=sys.stderr)
        return 4
    try:
        if args.path == 'graphql':
            variables = fields(args.raw_field, args.field)
            query = variables.pop('query', None)
            if not query:
                raise ApiError('graphql needs -f query=...')
            document, _ = request(graphql_url(args.hostname), secret, {'query': query, 'variables': variables})
        else:
            if args.raw_field or args.field:
                raise ApiError('fields are for graphql only: this sends GETs, which carry their parameters in the path')
            document = get(api_base(args.hostname), args.path, secret, args.paginate)
    except ApiError as error:
        print(error, file=sys.stderr)
        return 1
    json.dump(document, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
