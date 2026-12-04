"""github_api.py: `gh api` reads from Python with gh's token, for when gh cannot verify TLS (an agent's sandbox)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_api  # noqa: E402


class FakeGitHub:
    """Loopback REST and GraphQL: three pages of pulls linked by rel="next", /user, and an echoing /graphql."""

    def __init__(self):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def answer(self, document, link=None, status=200):
                body = json.dumps(document).encode()
                self.send_response(status)
                if link:
                    self.send_header('Link', link)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                seen.append((self.path, self.headers.get('Authorization')))
                base = f'http://127.0.0.1:{self.server.server_address[1]}'
                if self.path.startswith('/repos/o/r/pulls'):
                    page = int(self.path.rsplit('page=', 1)[1]) if 'page=' in self.path else 1
                    link = f'<{base}/repos/o/r/pulls?page={page + 1}>; rel="next", <{base}/repos/o/r/pulls?page=3>; rel="last"' if page < 3 else None
                    return self.answer([{'number': page * 10 + n} for n in range(2)], link)
                if self.path == '/user':
                    return self.answer({'login': 'ada'})
                return self.answer({'message': 'Not Found'}, status=404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append((self.path, body))
                self.answer({'data': {'echo': body}})

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class GithubApiTest(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()

    def tearDown(self):
        self.github.close()

    def test_hosts_map_to_their_api(self):
        self.assertEqual(github_api.api_base('github.com'), 'https://api.github.com')
        self.assertEqual(github_api.api_base('ghe.example.test'), 'https://ghe.example.test/api/v3')
        self.assertEqual(github_api.graphql_url('ghe.example.test'), 'https://ghe.example.test/api/graphql')
        self.assertEqual(github_api.api_base('Octocorp.ghe.com'), 'https://api.octocorp.ghe.com')
        self.assertEqual(github_api.graphql_url('octocorp.ghe.com'), 'https://api.octocorp.ghe.com/graphql')

    def test_paginate_follows_next_and_joins_the_pages(self):
        pulls = github_api.get(self.github.base, 'repos/o/r/pulls', 'secret', paginate=True)
        self.assertEqual([p['number'] for p in pulls], [10, 11, 20, 21, 30, 31])
        self.assertEqual([path for path, _ in self.github.seen], ['/repos/o/r/pulls', '/repos/o/r/pulls?page=2', '/repos/o/r/pulls?page=3'])
        self.assertEqual({auth for _, auth in self.github.seen}, {'Bearer secret'})
        self.assertEqual(len(github_api.get(self.github.base, 'repos/o/r/pulls', 'secret')), 2)

    def test_an_error_names_the_path_and_never_the_token(self):
        with self.assertRaises(github_api.ApiError) as raised:
            github_api.get(self.github.base, 'repos/o/missing', 'secret')
        self.assertIn('HTTP 404', str(raised.exception))
        self.assertNotIn('secret', str(raised.exception))

    def test_an_echoed_token_is_redacted_from_the_error(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                echoed = self.headers.get('Authorization') or ''
                body = json.dumps({'message': f'echo {echoed} and ghp_exampletoken'}).encode()
                self.send_response(500)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        base = f'http://127.0.0.1:{server.server_address[1]}'
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(github_api.ApiError) as raised:
                github_api.get(base, 'user', 'secret-value')
        finally:
            server.shutdown()
            server.server_close()
        message = str(raised.exception)
        self.assertIn('HTTP 500', message)
        self.assertNotIn('secret-value', message)
        self.assertNotIn('ghp_exampletoken', message)
        self.assertIn('[redacted]', message)

    def test_fields_are_typed_as_gh_types_them(self):
        self.assertEqual(github_api.fields(['query=q', 'n=5'], ['first=5', 'draft=false', 'after=null', 'owner=ada']),
                         {'query': 'q', 'n': '5', 'first': 5, 'draft': False, 'after': None, 'owner': 'ada'})
        with self.assertRaises(github_api.ApiError):
            github_api.fields(['query'], [])

    def test_the_command_line_reads_like_gh_api(self):
        saved = github_api.api_base, github_api.graphql_url, os.environ.get('GH_TOKEN')
        github_api.api_base = lambda host: self.github.base
        github_api.graphql_url = lambda host: self.github.base + '/graphql'
        os.environ['GH_TOKEN'] = 'secret'
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(github_api.main(['--paginate', 'repos/o/r/pulls']), 0)
            self.assertEqual(len(json.loads(out.getvalue())), 6)
            self.assertNotIn('secret', out.getvalue())
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(github_api.main(['graphql', '-f', 'query=query($n: Int!) { x }', '-F', 'n=3']), 0)
            self.assertEqual(json.loads(out.getvalue())['data']['echo'], {'query': 'query($n: Int!) { x }', 'variables': {'n': 3}})
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.assertEqual(github_api.main(['repos/o/missing']), 1)
            self.assertIn('HTTP 404', errors.getvalue())
            before = len(self.github.seen)
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.assertEqual(github_api.main(['--paginate', 'graphql', '-f', 'query=query { x }']), 1)
            self.assertIn('REST Link headers', errors.getvalue())
            self.assertEqual(len(self.github.seen), before)
        finally:
            github_api.api_base, github_api.graphql_url = saved[0], saved[1]
            if saved[2] is None:
                os.environ.pop('GH_TOKEN', None)
            else:
                os.environ['GH_TOKEN'] = saved[2]

    def test_the_token_comes_from_gh_when_no_variable_names_one(self):
        directory = tempfile.TemporaryDirectory()
        fake = Path(directory.name) / 'gh'
        fake.write_text('#!/bin/sh\n[ "$1 $2 $3 $4" = "auth token --hostname ghe.example.test" ] && echo held-by-gh && exit 0\nexit 1\n')
        fake.chmod(0o755)
        saved = {k: os.environ.pop(k, None) for k in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN')}
        path = os.environ['PATH']
        os.environ['PATH'] = f'{directory.name}:{path}'
        try:
            self.assertEqual(github_api.token('ghe.example.test'), 'held-by-gh')
            os.environ['GH_ENTERPRISE_TOKEN'] = 'from-env'
            self.assertEqual(github_api.token('ghe.example.test'), 'from-env')
            os.environ['GH_TOKEN'] = 'cloud-token'
            self.assertEqual(github_api.token('octocorp.ghe.com'), 'cloud-token')
            self.assertEqual(github_api.token('ghe.example.test'), 'from-env')
        finally:
            os.environ['PATH'] = path
            os.environ.pop('GH_ENTERPRISE_TOKEN', None)
            os.environ.pop('GH_TOKEN', None)
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value
            directory.cleanup()


class OriginTest(unittest.TestCase):
    def test_the_origin_is_scheme_host_and_a_non_default_port(self):
        self.assertEqual(github_api.origin_of('https://api.github.com/user'), 'https://api.github.com')
        self.assertEqual(github_api.origin_of('https://API.GITHUB.COM:443/x'), 'https://api.github.com')
        self.assertEqual(github_api.origin_of('https://ghe.example.test:8443/api/v3'), 'https://ghe.example.test:8443')
        self.assertNotEqual(github_api.origin_of('https://api.github.com.evil.test/user'), 'https://api.github.com')
        self.assertNotEqual(github_api.origin_of('http://api.github.com/user'), 'https://api.github.com')
        self.assertIsNone(github_api.origin_of('git@github.com:org/repo.git'))

    def test_the_bearer_token_is_not_sent_outside_the_configured_origin(self):
        """A redirect, a pagination link and an absolute path on another origin carry no credential."""
        origin_seen, outsider_seen = [], []
        holder = {}

        def handler(seen, redirects):
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    seen.append((self.path, self.headers.get('Authorization')))
                    if redirects and self.path == '/user':
                        return self._answer(302, {}, location=holder['outsider'] + '/stolen')
                    if redirects and self.path == '/repos/o/r/pulls':
                        return self._answer(200, [{'number': 1}], link=f'<{holder["outsider"]}/page2>; rel="next"')
                    if redirects and self.path == '/same':
                        return self._answer(302, {}, location='/land')
                    if self.path == '/land':
                        return self._answer(200, {'ok': True})
                    return self._answer(200, [9])

                def _answer(self, status, document, location=None, link=None):
                    body = json.dumps(document).encode()
                    self.send_response(status)
                    if location:
                        self.send_header('Location', location)
                    if link:
                        self.send_header('Link', link)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *_):
                    pass

            return Handler

        outsider = ThreadingHTTPServer(('127.0.0.1', 0), handler(outsider_seen, False))
        holder['outsider'] = f'http://127.0.0.1:{outsider.server_address[1]}'
        origin = ThreadingHTTPServer(('127.0.0.1', 0), handler(origin_seen, True))
        origin_base = f'http://127.0.0.1:{origin.server_address[1]}'
        threading.Thread(target=outsider.serve_forever, daemon=True).start()
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        try:
            self.assertEqual(github_api.get(origin_base, 'same', 'secret'), {'ok': True})
            self.assertEqual(github_api.get(origin_base, 'user', 'secret'), [9])
            self.assertEqual(github_api.get(origin_base, 'repos/o/r/pulls', 'secret', paginate=True), [{'number': 1}, 9])
            self.assertEqual(github_api.get(origin_base, holder['outsider'] + '/direct', 'secret'), [9])
            self.assertEqual({auth for path, auth in origin_seen if path in ('/same', '/land', '/user', '/repos/o/r/pulls')}, {'Bearer secret'})
            self.assertTrue(outsider_seen)
            self.assertTrue(all(auth is None for _, auth in outsider_seen), outsider_seen)
            self.assertFalse(any('secret' in (auth or '') for _, auth in outsider_seen))
        finally:
            outsider.shutdown()
            origin.shutdown()
            outsider.server_close()
            origin.server_close()


class KeepAliveTest(unittest.TestCase):
    def test_https_requests_leave_the_close_out(self):
        import urllib.error
        import urllib.request
        sent = []

        class Recorder(github_api._KeepAliveHTTPSConnection):
            def endheaders(self, *args, **kwargs):
                sent.extend(self._buffer)
                raise OSError('stop before the network')

        class Handler(github_api._KeepAliveHTTPSHandler):
            def https_open(self, req):
                return self.do_open(Recorder, req, context=self._context)

        with self.assertRaises(urllib.error.URLError):
            urllib.request.build_opener(Handler).open('https://api.github.example.invalid/user', timeout=1)
        names = [line.split(b':', 1)[0].lower() for line in sent[1:]]
        self.assertIn(b'host', names)
        self.assertNotIn(b'connection', names)

    def test_an_answer_cut_short_is_an_api_error_not_a_traceback(self):
        import http.client
        saved = github_api.OPENER

        class Cut:
            def open(self, *args, **kwargs):
                raise http.client.IncompleteRead(b'x' * 16384, 2000)

        github_api.OPENER = Cut()
        try:
            with self.assertRaises(github_api.ApiError) as raised:
                github_api.get('https://api.github.com', 'repos/o/r/pulls', 'secret')
        finally:
            github_api.OPENER = saved
        self.assertIn('IncompleteRead', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
