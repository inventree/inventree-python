# -*- coding: utf-8 -*-

"""Tests for the login process, run against a minimal local server (InvenTree is not required)."""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.append(os.path.abspath(os.path.dirname(__file__)))

from inventree.api import InvenTreeAPI  # noqa: E402

TOKEN = 'inv-test-token'


class Handler(BaseHTTPRequestHandler):
    """Minimal implementation of the InvenTree authentication endpoints."""

    def log_message(self, *args):
        pass

    def reply(self, status, body, **headers):
        content = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(content)))
        for key, value in headers.items():
            self.send_header(key.replace('_', '-'), value)
        self.end_headers()
        self.wfile.write(content)

    def handle_request(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        path = self.path.split('?')[0]
        cookies = self.headers.get('Cookie', '')
        auth = self.headers.get('Authorization', '')
        server = self.server

        server.calls.append((self.command, path, auth.split(' ')[0]))

        csrf_ok = 'csrftoken=abc' in cookies and self.headers.get('X-CSRFToken') == 'abc'
        logged_in = 'sessionid=xyz' in cookies

        if path == '/api/':
            self.reply(200, {'server': 'InvenTree', 'apiVersion': server.api_version})
        elif path == '/api/auth/v1/auth/session' and self.command == 'GET':
            if server.redirect:
                self.reply(302, {}, Location=server.redirect)
            else:
                self.reply(401, {'meta': {'is_authenticated': False}}, Set_Cookie='csrftoken=abc; Path=/')
        elif path == '/api/auth/v1/auth/session' and self.command == 'DELETE':
            self.reply(401 if csrf_ok and logged_in else 403, {})
        elif path == '/api/auth/v1/auth/login':
            server.logins.append(json.loads(body))
            if csrf_ok:
                self.reply(*server.login_response, Set_Cookie='sessionid=xyz; Path=/')
            else:
                self.reply(403, {})
        elif path in ['/api/user/me/', '/api/user/me/token/', '/api/user/token/']:
            if logged_in or auth.startswith('Basic ') or auth == f'Token {TOKEN}':
                self.reply(200, {'username': 'user', 'token': TOKEN})
            else:
                self.reply(401, {})
        else:
            self.reply(404, {})

    do_GET = do_POST = do_DELETE = handle_request


class AuthTests(unittest.TestCase):
    """Tests for the different methods of authenticating against the server."""

    def setUp(self):
        """Launch the local server, without any login details in the environment"""

        env = {k: v for k, v in os.environ.items() if not k.startswith('INVENTREE_API_')}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.api_version = 600
        self.server.login_response = (200, {'meta': {'is_authenticated': True}})
        self.server.redirect = None
        self.server.calls = []
        self.server.logins = []

        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()

        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

        self.host = f'http://127.0.0.1:{self.server.server_port}'

    def connect(self, **kwargs):
        return InvenTreeAPI(self.host, **kwargs)

    def assertLoginFails(self, message, **kwargs):
        with self.assertRaises(ConnectionError) as ar:
            self.connect(username='user', password='secret', **kwargs)

        self.assertIn('Authentication at InvenTree server failed', str(ar.exception))
        self.assertIn(message, str(ar.exception))
        self.assertNotIn('secret', str(ar.exception))

    def test_login(self):
        """A token is requested using a login session, which is then closed"""

        with self.assertLogs('inventree', level='DEBUG') as logs:
            api = self.connect(username='user', password='secret')
            api.get('user/me/')

        self.assertEqual(api.token, TOKEN)
        self.assertEqual(self.server.logins, [{'username': 'user', 'password': 'secret'}])

        # Basic auth is never used
        self.assertEqual(self.server.calls, [
            ('GET', '/api/', ''),
            ('GET', '/api/auth/v1/auth/session', ''),
            ('POST', '/api/auth/v1/auth/login', ''),
            ('GET', '/api/user/me/', ''),
            ('GET', '/api/user/me/token/', ''),
            ('DELETE', '/api/auth/v1/auth/session', ''),
            ('GET', '/api/user/me/', 'Token'),
        ])

        # The password and session must not be logged
        self.assertNotIn('secret', '\n'.join(logs.output))
        self.assertNotIn('xyz', '\n'.join(logs.output))

    def test_token(self):
        """If a token is provided, the login process is bypassed"""

        api = self.connect(token=TOKEN)

        self.assertEqual(api.username, 'user')
        self.assertEqual(self.server.calls, [
            ('GET', '/api/', ''),
            ('GET', '/api/user/me/', 'Token'),
        ])

        with self.assertRaises(ConnectionError):
            self.connect(token='invalid')

        self.assertEqual(self.server.logins, [])

    def test_session(self):
        """If token auth is disabled, the login session is retained"""

        api = self.connect(username='user', password='secret', use_token_auth=False)

        self.assertIsNone(api.token)
        self.assertEqual(api.get('user/me/')['username'], 'user')
        self.assertNotIn(('GET', '/api/user/me/token/', ''), self.server.calls)

    def test_legacy_server(self):
        """Basic auth is used for servers which do not provide a login endpoint"""

        self.server.api_version = InvenTreeAPI.MIN_SESSION_LOGIN_API_VERSION - 1

        api = self.connect(username='user', password='secret')

        self.assertEqual(api.token, TOKEN)
        self.assertEqual(self.server.logins, [])
        self.assertIn(('GET', '/api/user/token/', 'Basic'), self.server.calls)

    def test_missing_credentials(self):
        with self.assertRaises(ConnectionError) as ar:
            self.connect()

        self.assertIn('supply either a token', str(ar.exception))

    def test_login_errors(self):
        """The reason for a failed login is reported to the user"""

        for status, body, message in [
            (400, {'errors': [{'message': 'Bad password'}]}, 'Bad password'),
            (401, {'data': {'flows': [{'id': 'login'}, {'id': 'mfa_authenticate', 'is_pending': True}]}}, 'multi-factor'),
            (401, {'data': {'flows': [{'id': 'verify_email', 'is_pending': True}]}}, 'verify_email'),
            (429, {'status': 429}, 'too many login attempts'),
            (500, ['unexpected'], 'status code 500'),
            (200, {}, 'status code 200'),
        ]:
            with self.subTest(status=status, message=message):
                self.server.login_response = (status, body)
                self.assertLoginFails(message)

    def test_redirect(self):
        """The password is not sent if the server redirects to a different host"""

        self.server.redirect = f'http://localhost:{self.server.server_port}/api/'
        self.assertLoginFails('unexpected redirect')
        self.assertEqual(self.server.logins, [])


if __name__ == '__main__':
    unittest.main()
