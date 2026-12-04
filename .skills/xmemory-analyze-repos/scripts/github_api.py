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

It prints the JSON answer; with --paginate, the pages of a REST list are joined into one list. --paginate is refused
for graphql, which pages with its own cursor. -f sends a string, -F a number, true, false or null when it reads as
one, else a string, as gh does. The bearer token is sent only to the configured API origin (scheme, host and port).
A redirect, a pagination link or an absolute path on any other origin goes out with no credential. github.com and a
*.ghe.com tenant (Enterprise Cloud) use GH_TOKEN; their APIs are api.github.com and https://api.<host>. Any other
host is Enterprise Server, https://<host>/api/v3, with GH_ENTERPRISE_TOKEN. An error names the HTTP status and
redacts a token the body echoes. The token is never printed. Standard library only.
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
from urllib.parse import urljoin, urlsplit

DEFAULT_HOST = 'github.com'


def _hostname(host):
    return (host or '').strip().lower()


def ghe_cloud(host):
    """A GitHub Enterprise Cloud data-residency tenant, such as octocorp.ghe.com."""
    return _hostname(host).endswith('.ghe.com')


def api_base(host):
    """Where the REST API of a GitHub host lives.

    github.com is api.github.com. A *.ghe.com tenant is Enterprise Cloud, at api.<host>. Anything else is Enterprise
    Server, at https://<host>/api/v3."""
    host = _hostname(host)
    if host == DEFAULT_HOST:
        return 'https://api.github.com'
    if ghe_cloud(host):
        return f'https://api.{host}'
    return f'https://{host}/api/v3'


def graphql_url(host):
    host = _hostname(host)
    if host == DEFAULT_HOST:
        return 'https://api.github.com/graphql'
    if ghe_cloud(host):
        return f'https://api.{host}/graphql'
    return f'https://{host}/api/graphql'


def token(host):
    """The token gh would send to host: its environment variables first, as gh reads them, then `gh auth token`.

    github.com and *.ghe.com take GH_TOKEN, then GITHUB_TOKEN. Enterprise Server takes GH_ENTERPRISE_TOKEN, then
    GITHUB_ENTERPRISE_TOKEN."""
    names = ('GH_TOKEN', 'GITHUB_TOKEN') if _hostname(host) == DEFAULT_HOST or ghe_cloud(host) else (
        'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')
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


class _RedirectsVisible(urllib.request.HTTPErrorProcessor):
    """Leave 3xx responses to request(), which checks the origin again before the next hop.

    https_response is assigned on this class: the base class binds that name to its own http_response, so overriding
    only http_response would still follow HTTPS redirects with the header copied onto them."""

    def http_response(self, request, response):
        code = response.code or 0
        if 300 <= code < 400:
            return response
        return super().http_response(request, response)

    https_response = http_response


# Proxies and TLS verification stay urllib's defaults; plain http (a test's loopback) never crosses such a proxy.
OPENER = urllib.request.build_opener(_KeepAliveHTTPSHandler, _RedirectsVisible)


class ApiError(Exception):
    """GitHub answered with an error, or could not be reached; the message never carries the token."""


def redact(text, secret=None):
    """Drop a bearer token, and GitHub token shapes, from text an upstream body might echo."""
    if not text:
        return ''
    if secret:
        text = text.replace(secret, '[redacted]')
    text = re.sub(r'(?i)bearer\s+\S+', 'Bearer [redacted]', text)
    return re.sub(r'\b(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]+\b', '[redacted]', text)


def origin_of(url):
    """The http(s) origin of url, `scheme://host` with a non-default port kept, or None.

    The host is urlsplit's hostname, so a lookalike such as api.github.com.evil.test does not match api.github.com,
    and a different scheme or port is a different origin."""
    parts = urlsplit(url or '')
    scheme = (parts.scheme or '').lower()
    if scheme not in ('http', 'https') or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if ':' in host:  # an IPv6 hostname, written without the brackets urlsplit removes
        host = f'[{host}]'
    try:
        port = parts.port
    except ValueError:
        return None
    if port and port != (443 if scheme == 'https' else 80):
        return f'{scheme}://{host}:{port}'
    return f'{scheme}://{host}'


def _authorized(url, secret, origin):
    """The bearer header when url is the configured origin, else none. Never derived from the URL itself."""
    if secret and origin and origin_of(url) == origin:
        return f'Bearer {secret}'
    return None


def request(url, secret, body=None, origin=None):
    """(document, Link header) of one request; a body makes it a POST.

    `origin` is the API origin the token is bound to (from api_base or graphql_url, not from this URL). Every hop is
    checked again: a redirect onto any other origin is followed with no Authorization header."""
    if not origin:
        raise ApiError(f'{str(url).split("?")[0]}: no API origin to bind the token to')
    current, payload = url, body
    for _hop in range(10):
        parts = urlsplit(current)
        if (parts.scheme or '').lower() not in ('http', 'https'):
            raise ApiError(f'{current.split("?")[0]}: unsupported URL')
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'xmemory-analyze-repos'}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers['Content-Type'] = 'application/json'
        authorization = _authorized(current, secret, origin)
        if authorization:
            headers['Authorization'] = authorization
        try:
            response = OPENER.open(urllib.request.Request(current, data=data, headers=headers), timeout=60)
        except urllib.error.HTTPError as error:
            detail = redact(error.read().decode('utf-8', 'replace')[:500], secret)
            reason = redact(str(error.reason or ''), secret)
            raise ApiError(f'HTTP {error.code} from {current.split("?")[0]}: {detail or reason}') from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
            raise ApiError(redact(f'{current.split("?")[0]}: {error}', secret)) from None
        code = response.code or 0
        if 300 <= code < 400:
            location = response.headers.get('Location')
            try:
                response.read()
            finally:
                response.close()
            if not location:
                raise ApiError(f'{current.split("?")[0]}: redirect with no Location')
            nxt = urljoin(current, location)
            # 301/302/303 become GET. A 307/308 keeps the body only while it stays on the configured origin.
            if code in (301, 302, 303) or origin_of(nxt) != origin:
                payload = None
            current = nxt
            continue
        try:
            raw = response.read().decode('utf-8') or 'null'
            link = response.headers.get('Link') or ''
        finally:
            response.close()
        try:
            return json.loads(raw), link
        except ValueError as error:
            raise ApiError(f'{current.split("?")[0]}: {error}') from None
    raise ApiError(f'{url.split("?")[0]}: too many redirects')


def next_link(header):
    """The rel="next" URL of a Link header, or None."""
    found = re.search(r'<([^>]+)>\s*;\s*rel="next"', header or '')
    return found[1] if found else None


def get(base, path, secret, paginate=False):
    """GET path under base; with paginate, follow rel="next" and join pages that are lists.

    The token stays bound to base's origin. An absolute path or a next link on any other origin is requested with no
    credential."""
    origin = origin_of(base)
    if not origin:
        raise ApiError(f'{base}: not an HTTP API origin')
    url = path if path.startswith(('https://', 'http://')) else base.rstrip('/') + '/' + path.lstrip('/')
    document, link = request(url, secret, origin=origin)
    if not paginate:
        return document
    pages = [document]
    while next_link(link):
        document, link = request(next_link(link), secret, origin=origin)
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
    parser.add_argument('--paginate', action='store_true', help='Follow REST rel="next" links and join the pages')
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
            if args.paginate:
                raise ApiError('--paginate follows REST Link headers. A GraphQL query pages with its own cursor, so pass that in the query.')
            variables = fields(args.raw_field, args.field)
            query = variables.pop('query', None)
            if not query:
                raise ApiError('graphql needs -f query=...')
            graphql = graphql_url(args.hostname)
            document, _ = request(graphql, secret, {'query': query, 'variables': variables}, origin=origin_of(graphql))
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
