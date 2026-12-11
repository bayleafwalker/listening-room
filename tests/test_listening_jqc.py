"""JQC: Jellyfin Quick Connect sign-in, server addresses without a scheme, and connection pages that are never silent.

The client half (online_services) runs against a fake Jellyfin on loopback. The page half (next_prefs) runs its
sign-in methods on a stand-in dialog, so no display is needed: what matters is which words reach the sign-in row
and the toast, and that nothing is asked after a cancel.
"""
import http.server
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import next_prefs
import online_services as online

SECRET = 'c0ffee5ec2e7c0ffee5ec2e7c0ffee5e'
TOKEN = 'f1x7u2e70ken0f1x7u2e70ken0'
CODE = '482913'
USER = {'Id': 'feedfacefeedfacefeedfacefeedface', 'Name': 'sso-user'}


class FakeJellyfin:
    """A Jellyfin that answers the sign-in calls. `approve_after` is how many polls say "not yet" (None: never)."""

    def __init__(self):
        owner = self
        self.requests, self.headers = [], []
        self.enabled = True
        self.approve_after = 1
        self.polls = 0
        self.answers = {}           # path -> (status, body bytes) to answer instead
        self.on_poll = None

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, status, value):
                body = value if isinstance(value, bytes) else json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def handle_one(self, method):
                path = self.path.split('?')[0]
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length) if length else b''
                owner.requests.append((method, self.path, body))
                owner.headers.append(dict(self.headers))
                authorization = self.headers.get('Authorization', '')
                if (self.headers.get('X-Emby-Token') is not None or 'api_key' in self.path.lower()
                        or not authorization.startswith('MediaBrowser ')):
                    return self.answer(401, {})
                if path in owner.answers:
                    return self.answer(*owner.answers[path])
                if (method, path) == ('GET', '/QuickConnect/Enabled'):
                    return self.answer(200, owner.enabled)
                if (method, path) == ('POST', '/QuickConnect/Initiate'):
                    if not owner.enabled:
                        return self.answer(401, {})
                    return self.answer(200, {'Secret': SECRET, 'Code': CODE, 'Authenticated': False})
                if (method, path) == ('GET', '/QuickConnect/Connect'):
                    if self.path != '/QuickConnect/Connect?secret=' + SECRET:
                        return self.answer(404, {})
                    owner.polls += 1
                    if owner.on_poll:
                        owner.on_poll()
                    done = owner.approve_after is not None and owner.polls > owner.approve_after
                    return self.answer(200, {'Secret': SECRET, 'Code': CODE, 'Authenticated': done})
                if (method, path) == ('POST', '/Users/AuthenticateWithQuickConnect'):
                    if json.loads(body) != {'Secret': SECRET}:
                        return self.answer(400, {})
                    return self.answer(200, {'AccessToken': TOKEN, 'User': USER})
                if (method, path) == ('POST', '/Users/AuthenticateByName'):
                    sent = json.loads(body)
                    if sent.get('Username') != 'known':
                        return self.answer(500, b'Error processing request.')    # as the real server
                    if sent.get('Pw') != 'right':
                        return self.answer(401, {})
                    return self.answer(200, {'AccessToken': TOKEN, 'User': {'Id': USER['Id'], 'Name': 'known'}})
                if 'Token="%s"' % TOKEN not in authorization:
                    return self.answer(401, {})
                if path == '/Users/Me':
                    return self.answer(200, USER)
                if path == '/Items':
                    return self.answer(200, {'Items': []})
                return self.answer(404, {})

            def do_GET(self):
                self.handle_one('GET')

            def do_POST(self):
                self.handle_one('POST')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.handle_error = lambda *_: None     # a TLS hello on this plain-HTTP port is expected
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def paths(self):
        return [path.split('?')[0] for _method, path, _body in self.requests]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = patch.dict(os.environ, {'HOME': self.tmp.name, 'XDG_CONFIG_HOME': self.tmp.name,
                                      'XDG_STATE_HOME': self.tmp.name, 'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'},
                         clear=True)
        env.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(env.stop)
        self.jellyfin = FakeJellyfin()
        self.addCleanup(self.jellyfin.stop)
        online.save_connection('jellyfin', {'endpoint': self.jellyfin.url})

    def settings_text(self):
        path = Path(self.tmp.name) / 'listening-room' / 'connections.json'
        candidates = [path] if path.exists() else list(Path(self.tmp.name).rglob('connections.json'))
        return ''.join(item.read_text() for item in candidates)

    def assert_not_signed_in(self):
        self.assertEqual(online.config()['jellyfin']['user_id'], '')
        self.assertEqual(online._token('jellyfin', required=False), '')
        self.assertEqual(list(Path(self.tmp.name).rglob('*.token')), [])


def quick(cancel=None, wait=5, poll=.02, codes=None):
    """Run Quick Connect to its end: (result, None) or (None, the refusal's words)."""
    codes = [] if codes is None else codes
    try:
        return online.jellyfin_quick_connect(codes.append, cancel, wait_seconds=wait, poll_seconds=poll), None
    except online.ConnectionError as error:
        return None, str(error)


class QuickConnectClient(Base):
    def test_a_code_is_shown_then_approval_signs_in_and_the_library_check_passes(self):
        codes = []
        with self.assertLogs(level='DEBUG') as logs:
            logging.getLogger('jqc').debug('start')
            result, error = quick(codes=codes)
        self.assertEqual((result, error), ({'signed_in': True, 'username': 'sso-user'}, None))
        self.assertEqual(codes, [CODE])
        settings = online.config()['jellyfin']
        self.assertEqual((settings['user_id'], settings['username']), (USER['Id'], 'sso-user'))
        token_file = Path(settings['token_file'])
        self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(token_file.read_text().strip(), TOKEN)
        for private in (TOKEN, SECRET):
            self.assertNotIn(private, self.settings_text())
            self.assertNotIn(private, repr(online.config()))
            self.assertNotIn(private, '\n'.join(logs.output))
        self.assertGreaterEqual(self.jellyfin.polls, 2)
        self.assertEqual(online.test_connection('jellyfin')['state'], 'working')

    def test_every_request_uses_the_authorization_header_and_sign_in_carries_no_old_token(self):
        online.save_token('jellyfin', 'stale0token')
        self.assertIsNone(quick()[1])
        self.assertEqual(self.jellyfin.paths()[:3], ['/QuickConnect/Enabled', '/QuickConnect/Initiate', '/QuickConnect/Connect'])
        self.assertEqual(self.jellyfin.paths()[-1], '/Users/AuthenticateWithQuickConnect')
        for headers in self.jellyfin.headers:
            self.assertTrue(headers['Authorization'].startswith('MediaBrowser '))
            self.assertNotIn('Token=', headers['Authorization'])
            self.assertNotIn('X-Emby-Token', headers)
        self.assertEqual(online._token('jellyfin'), TOKEN)

    def test_quick_connect_turned_off_says_so_and_saves_nothing(self):
        self.jellyfin.enabled = False
        codes = []
        self.assertIn('Quick Connect is turned off', quick(codes=codes)[1])
        self.assertEqual(self.jellyfin.paths(), ['/QuickConnect/Enabled'])
        self.assert_not_signed_in()
        # A server that says "enabled" but refuses the code request means the same.
        self.jellyfin.answers['/QuickConnect/Enabled'] = (200, True)
        self.assertIn('Quick Connect is turned off', quick(codes=codes)[1])
        self.assertEqual(codes, [])

    def test_no_address_and_plain_http_elsewhere_are_refused_before_any_request(self):
        for endpoint, words in (('', 'Enter the Jellyfin server address first'), ('http://jellyfin.example', 'Use HTTPS')):
            online.save_connection('jellyfin', {'endpoint': endpoint})
            with patch('urllib.request.build_opener') as opener:
                self.assertIn(words, quick()[1])
                with self.assertRaises(online.ConnectionError) as caught:
                    online.jellyfin_login('known', 'right')
                self.assertIn(words, str(caught.exception))
            opener.assert_not_called()
        self.assertEqual(self.jellyfin.requests, [])
        self.assert_not_signed_in()

    def test_waiting_expires_with_a_clear_message(self):
        self.jellyfin.approve_after = None
        started = time.monotonic()
        self.assertIn('expired', quick(wait=.3, poll=.05)[1])
        self.assertLess(time.monotonic() - started, 3)
        self.assert_not_signed_in()
        seen = len(self.jellyfin.requests)
        time.sleep(.2)
        self.assertEqual(len(self.jellyfin.requests), seen)
        self.assertLessEqual(online.QUICK_CONNECT_SECONDS, 300)

    def test_cancel_stops_polling_promptly_and_nothing_is_asked_or_saved_afterwards(self):
        self.jellyfin.approve_after = None
        cancel, errors = threading.Event(), []
        worker = threading.Thread(target=lambda: errors.append(quick(cancel, poll=.05)[1]))
        worker.start()
        while self.jellyfin.polls < 2:
            time.sleep(.01)
        cancel.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertIn('cancelled', errors[0])
        seen = len(self.jellyfin.requests)
        time.sleep(.3)
        self.assertEqual(len(self.jellyfin.requests), seen)
        self.assert_not_signed_in()

    def test_a_cancel_that_lands_with_the_approval_saves_nothing(self):
        cancel = threading.Event()
        self.jellyfin.approve_after = 0
        self.jellyfin.on_poll = cancel.set
        self.assertIn('cancelled', quick(cancel)[1])
        self.assertNotIn('/Users/AuthenticateWithQuickConnect', self.jellyfin.paths())
        self.assert_not_signed_in()

    def test_failures_while_waiting_are_worded_without_the_secret_or_token(self):
        cases = (
            ('/QuickConnect/Connect', (404, {}), 'expired'),
            ('/QuickConnect/Connect', (500, b'boom ' + SECRET.encode()), 'HTTP 500'),
            ('/QuickConnect/Connect', (200, b'not json ' + SECRET.encode()), 'invalid sign-in response'),
            ('/QuickConnect/Connect', (200, {'Authenticated': 'yes'}), 'invalid sign-in response'),
            ('/Users/AuthenticateWithQuickConnect', (200, {'AccessToken': TOKEN}), 'invalid sign-in response'),
            ('/Users/AuthenticateWithQuickConnect', (200, {'AccessToken': TOKEN + ' x', 'User': USER}), 'invalid sign-in response'),
            ('/Users/AuthenticateWithQuickConnect', (200, {'AccessToken': 'a"b', 'User': USER}), 'invalid sign-in response'),
            ('/Users/AuthenticateWithQuickConnect', (500, b'boom ' + TOKEN.encode()), 'HTTP 500'),
        )
        for path, answer, words in cases:
            with self.subTest(path=path, answer=answer):
                self.jellyfin.answers = {path: answer}
                self.jellyfin.polls = 0
                message = quick()[1]
                self.assertIn(words, message)
                self.assertNotIn(SECRET, message)
                self.assertNotIn(TOKEN, message)
                self.assertNotIn(self.jellyfin.url, message)
                self.assert_not_signed_in()

    def test_malformed_codes_and_an_unreachable_server_are_said(self):
        codes = []
        for answer in ((200, {'Secret': SECRET}), (200, {'Secret': SECRET, 'Code': SECRET}), (200, []),
                       (200, {'Secret': 'a b', 'Code': CODE}), (200, b'{')):
            self.jellyfin.answers = {'/QuickConnect/Initiate': answer}
            message = quick(codes=codes)[1]
            self.assertIn('invalid sign-in response', message)
            self.assertNotIn(SECRET, message)
        self.jellyfin.stop()
        self.assertIn('could not complete', quick(codes=codes)[1])
        self.assertEqual(codes, [])


class PasswordSignIn(Base):
    def test_password_sign_in_still_works(self):
        self.assertEqual(online.jellyfin_login('known', 'right'), {'signed_in': True, 'username': 'known'})
        self.assertEqual(online._token('jellyfin'), TOKEN)
        self.assertNotIn(TOKEN, self.settings_text())
        self.assertNotIn('right', self.settings_text())
        self.assertEqual(online.test_connection('jellyfin')['state'], 'working')

    def test_http_500_names_the_account_and_points_sso_accounts_at_quick_connect(self):
        with self.assertRaises(online.ConnectionError) as caught:
            online.jellyfin_login('sso-only', 'anything')
        message = str(caught.exception)
        self.assertIn('did not accept this account or password', message)
        self.assertIn('SSO', message)
        self.assertIn('Quick Connect', message)
        self.assertNotIn('anything', message)
        self.assert_not_signed_in()

    def test_a_wrong_password_is_said_too(self):
        with self.assertRaises(online.ConnectionError) as caught:
            online.jellyfin_login('known', 'wrong')
        self.assertIn('rejected sign-in', str(caught.exception))
        self.assertIn('Quick Connect', str(caught.exception))
        self.assert_not_signed_in()


class Row:
    def __init__(self, text=''):
        self.text, self.visible, self.classes, self.note = text, True, set(), text

    def add_css_class(self, name):
        self.classes.add(name)

    def remove_css_class(self, name):
        self.classes.discard(name)

    def set_use_markup(self, _value):
        pass

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text

    set_subtitle = set_text

    def set_visible(self, visible):
        self.visible = visible


def page(endpoint, username='', password=''):
    """A stand-in for the open Jellyfin page: the dialog's sign-in methods over plain rows, work run in place."""
    dialog = types.SimpleNamespace(
        closed=False, cancel=threading.Event(), jellyfin_quick=None, failures={}, toasts=[], refreshed=[],
        pressed=None, address_notice=Row(), twitch_login=None,
        connection_fields={'endpoint': Row(endpoint), 'username': Row(username), 'password': Row(password),
                           'token': Row(), 'token_file': Row()},
        connection_notice=Row('Not checked yet.'), jellyfin_notice=Row(), jellyfin_quick_cancel_button=Row())
    dialog.jellyfin_quick_cancel_button.visible = False
    dialog.toast = lambda title, *_: dialog.toasts.append(title)
    dialog.refresh_connections = lambda: dialog.refreshed.append(1)
    dialog.signature = next_prefs.PreferencesDialog.signature

    def run(work, done=None, notice=None, failed=None):
        row = dialog.pressed
        try:
            result = work()
        except Exception as error:      # as PreferencesDialog.run and finished
            next_prefs.PreferencesDialog.finished(dialog, None, str(error), done, notice, failed, row)
        else:
            next_prefs.PreferencesDialog.finished(dialog, result, None, done, notice, failed, row)
    dialog.run = run
    dialog.later = lambda call: call()
    for name in ('jellyfin_say', 'jellyfin_address', 'jellyfin_work', 'jellyfin_sign_in', 'jellyfin_quick_waiting',
                 'jellyfin_quick_cancel', 'jellyfin_quick_connect', 'jellyfin_signed_in', 'save_connection',
                 'test_connection', 'press', 'fail', 'twitch_finish', 'twitch_check', 'unlink_lighting'):
        setattr(dialog, name, types.MethodType(getattr(next_prefs.PreferencesDialog, name), dialog))
    return dialog


class SignInPage(Base):
    def setUp(self):
        super().setUp()
        online.save_connection('jellyfin', {'endpoint': ''})
        product = online.jellyfin_quick_connect
        fast = patch.object(online, 'jellyfin_quick_connect',
                            lambda show_code, cancel: product(show_code, cancel, poll_seconds=.01))
        fast.start()
        self.addCleanup(fast.stop)

    def said(self, dialog, *words):
        """The same words beside the sign-in controls and in a toast, with nothing private in either."""
        beside = dialog.jellyfin_notice.text
        for word in words:
            self.assertIn(word, beside)
        self.assertIn(beside, dialog.toasts)
        for text in [beside, dialog.connection_notice.text] + dialog.toasts:
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(SECRET, text)

    def test_quick_connect_shows_the_code_and_where_it_goes_then_reaches_library_ready(self):
        dialog = page(self.jellyfin.url)
        shown = []
        say = dialog.jellyfin_say
        dialog.jellyfin_say = lambda message, toast=True: (shown.append(message), say(message, toast))[1]
        dialog.jellyfin_quick_connect()
        prompt = next(text for text in shown if CODE in text)
        self.assertIn('Quick Connect', prompt)
        self.assertIn('profile', prompt)
        self.assertIn('5 minutes', prompt)
        self.assertEqual(dialog.jellyfin_notice.text, 'Signed in as sso-user · library ready')
        self.assertIn('Signed in as sso-user to Jellyfin', dialog.toasts)
        self.assertIsNone(dialog.jellyfin_quick)
        self.assertFalse(dialog.jellyfin_quick_cancel_button.visible)
        self.assertEqual(dialog.failures, {})
        self.assertEqual(online.checks()['jellyfin']['state'], 'working')
        self.assertEqual(online.config()['jellyfin']['user_id'], USER['Id'])
        row = next_prefs.connection_rows(online.config(), online.checks())
        self.assertEqual(next(item for item in row if item['id'] == 'jellyfin')['status'], next_prefs.WORKING['jellyfin'])
        for text in shown + dialog.toasts + [dialog.connection_notice.text]:
            self.assertNotIn(SECRET, text)
            self.assertNotIn(TOKEN, text)

    def test_quick_connect_failures_are_said_beside_the_controls_and_as_a_toast(self):
        dialog = page('')
        dialog.jellyfin_quick_connect()
        self.said(dialog, 'Enter the Jellyfin server address first.')
        dialog = page('http://jellyfin.example')
        dialog.jellyfin_quick_connect()
        self.said(dialog, 'Use HTTPS')
        self.jellyfin.enabled = False
        dialog = page(self.jellyfin.url)
        dialog.jellyfin_quick_connect()
        self.said(dialog, 'Quick Connect is turned off')
        self.assertIsNone(dialog.jellyfin_quick)
        self.assertFalse(dialog.jellyfin_quick_cancel_button.visible)
        self.jellyfin.enabled = True
        self.jellyfin.answers = {'/QuickConnect/Connect': (500, b'x')}
        dialog = page(self.jellyfin.url)
        dialog.jellyfin_quick_connect()
        self.said(dialog, 'HTTP 500')
        self.assert_not_signed_in()
        self.assertEqual(dialog.connection_notice.text[:5], 'Saved')

    def test_password_failures_are_said_beside_the_controls_and_as_a_toast(self):
        for endpoint, user, password, words in (
                ('', 'known', 'right', ('Enter the Jellyfin server address first.',)),
                (self.jellyfin.url, '', '', ('username and password first', 'Quick Connect')),
                (self.jellyfin.url, 'sso-only', 'anything', ('did not accept this account or password', 'SSO', 'Quick Connect')),
                (self.jellyfin.url, 'known', 'wrong', ('rejected sign-in',)),
                ('http://127.0.0.1:1', 'known', 'right', ('could not complete',)),
                ('http://jellyfin.example', 'known', 'right', ('Use HTTPS',)),
                ('not an address', 'known', 'right', ('server address',))):
            with self.subTest(endpoint=endpoint, user=user):
                dialog = page(endpoint, user, password)
                dialog.jellyfin_sign_in()
                self.said(dialog, *words)
                self.assertEqual(dialog.connection_fields['password'].text, '')
                for text in [dialog.jellyfin_notice.text] + dialog.toasts:
                    self.assertNotIn('anything', text)
                self.assert_not_signed_in()
        self.jellyfin.answers = {'/Users/AuthenticateByName': (200, b'<html>')}
        dialog = page(self.jellyfin.url, 'known', 'right')
        dialog.jellyfin_sign_in()
        self.said(dialog, 'invalid sign-in response')

    def test_password_sign_in_runs_the_library_check(self):
        dialog = page(self.jellyfin.url, 'known', 'right')
        dialog.jellyfin_sign_in()
        self.assertEqual(dialog.jellyfin_notice.text, 'Signed in as known · library ready')
        self.assertEqual(online.checks()['jellyfin']['state'], 'working')
        self.assertEqual(dialog.connection_fields['token_file'].text, online.config()['jellyfin']['token_file'])

    def test_a_failed_library_check_after_sign_in_is_said(self):
        self.jellyfin.answers = {'/Users/Me': (500, {})}
        dialog = page(self.jellyfin.url, 'known', 'right')
        dialog.jellyfin_sign_in()
        self.said(dialog, 'Signed in as known, but the library check failed')
        self.assertIn('jellyfin', dialog.failures)

    def test_cancel_and_leaving_the_page_stop_the_wait_without_another_request(self):
        self.jellyfin.approve_after = None
        for say in (True, False):       # the Cancel button; leaving the page or closing the dialog
            dialog = page(self.jellyfin.url)
            self.jellyfin.polls = 0
            self.jellyfin.on_poll = lambda: self.jellyfin.polls >= 2 and dialog.jellyfin_quick_cancel(say=say)
            dialog.toasts.clear()
            dialog.jellyfin_quick_connect()
            seen = len(self.jellyfin.requests)
            time.sleep(.15)
            self.assertEqual(len(self.jellyfin.requests), seen)
            self.assertIsNone(dialog.jellyfin_quick)
            self.assertFalse(dialog.jellyfin_quick_cancel_button.visible)
            if say:
                self.said(dialog, 'cancelled', 'Nothing was saved')
            self.assert_not_signed_in()
        source = Path(next_prefs.__file__).read_text()
        self.assertIn("nav.connect('hidden', lambda *_: self.jellyfin_quick_cancel())", source)

    def test_a_password_failure_leaves_a_newer_quick_connect_waiting_and_cancellable(self):
        # Review 2026-12-11: a password attempt that failed after Quick Connect began cleared the wait
        # without stopping it, so it polled on unseen and could still save a token.
        dialog = page(self.jellyfin.url)
        dialog.jellyfin_quick_waiting(waiting := threading.Event())
        dialog.jellyfin_work(lambda: online.jellyfin_login('known', 'wrong'), dialog.jellyfin_signed_in)
        self.assertIs(dialog.jellyfin_quick, waiting)
        self.assertTrue(dialog.jellyfin_quick_cancel_button.visible)
        dialog.jellyfin_quick_cancel()
        self.assertTrue(waiting.is_set())

    def test_closing_the_dialog_cancels_a_waiting_quick_connect(self):
        dialog = page(self.jellyfin.url)
        dialog.jellyfin_quick = waiting = threading.Event()
        dialog.timer = dialog.twitch_login = None
        dialog.executor = types.SimpleNamespace(shutdown=lambda **_: None)
        next_prefs.PreferencesDialog.cleanup(dialog)
        self.assertTrue(waiting.is_set())

    def test_the_sign_in_row_starts_with_the_account_or_the_next_step(self):
        self.assertEqual(next_prefs.jellyfin_account_line({'user_id': 'u', 'username': 'ada'}), 'Signed in as ada.')
        self.assertIn('Quick Connect', next_prefs.jellyfin_account_line({}))
        self.assertEqual(next_prefs.sentence('Use HTTPS'), 'Use HTTPS.')
        self.assertEqual(next_prefs.sentence('Wait…'), 'Wait…')


class Addresses(Base):
    def test_a_bare_host_or_host_and_port_is_saved_as_https_for_every_service(self):
        for service in ('jellyfin', 'music_assistant', 'audiomuse', 'home_assistant', 'presenter_llm', 'presenter_voice'):
            for typed, saved in (('media.example.org', 'https://media.example.org'),
                                 (' media.example.org:8096/ ', 'https://media.example.org:8096'),
                                 ('media.example.org/sub/path', 'https://media.example.org/sub/path'),
                                 ('192.168.1.20:8095', 'https://192.168.1.20:8095'),
                                 ('http://media.example.org:8096', 'http://media.example.org:8096'),
                                 ('HTTPS://media.example.org', 'HTTPS://media.example.org')):
                online.save_connection(service, {'endpoint': typed})
                self.assertEqual(online.config()[service]['endpoint'], saved, (service, typed))

    def test_an_invalid_address_says_what_is_wrong_with_it(self):
        old = 'without sign-in details or query parameters'
        for typed, words in (('ftp://media.example.org', 'must be HTTP or HTTPS'),
                             ('media example.org', 'cannot contain spaces'),
                             ('https://', 'no valid host name'),
                             ('media.example.org:port', 'port in the server address is not valid'),
                             ('https://media.example.org:99999', 'port in the server address is not valid'),
                             ('ada:pw@media.example.org', 'Remove the user name and password'),
                             ('https://ada@media.example.org', 'Remove the user name and password'),
                             ('media.example.org/?a=1', 'Remove the query'),
                             ('https://media.example.org/#x', 'Remove the query')):
            with self.assertRaises(online.AddressError, msg=typed) as caught:
                online.save_connection('music_assistant', {'endpoint': typed})
            self.assertIn(words, str(caught.exception), typed)
            self.assertNotIn(old, str(caught.exception))
            self.assertNotIn('pw', str(caught.exception))
        self.assertEqual(online.config()['music_assistant']['endpoint'], '')

    def test_an_unreachable_assumed_https_address_suggests_typing_http(self):
        # The fake speaks plain HTTP, so the assumed HTTPS cannot reach it.
        bare = self.jellyfin.url.split('://')[1]
        for service in ('music_assistant', 'home_assistant', 'jellyfin'):
            online.save_connection(service, {'endpoint': bare})
            online.save_token(service, 'fixture0token')
            with self.assertRaises(online.ConnectionError) as caught:
                online.test_connection(service)
            self.assertIn('could not be reached', str(caught.exception))
            self.assertIn('without http:// or https://', str(caught.exception))
            self.assertIn('type http://', str(caught.exception))
            online.save_connection(service, {'endpoint': 'https://' + bare})       # typed in full: no guess to explain
            with self.assertRaises(online.ConnectionError) as caught:
                online.test_connection(service)
            self.assertNotIn('type http://', str(caught.exception))
        online.save_connection('jellyfin', {'endpoint': 'localhost:1'})
        self.assertIn('type http://', quick()[1])
        with self.assertRaises(online.ConnectionError) as caught:
            online.jellyfin_login('known', 'right')
        self.assertIn('type http://', str(caught.exception))


class NeverSilent(Base):
    """Save, Test and the other connection actions say a failure beside the pressed control, in Status and as a toast."""

    def press(self, dialog, action):
        row = Row('what this button does')
        dialog.press(row, action)
        return row

    def assert_said(self, dialog, row, *words):
        for word in words:
            self.assertIn(word, row.text)
        self.assertIn('error', row.classes)
        self.assertIn(row.text, dialog.toasts)
        self.assertEqual(dialog.connection_notice.text, row.text)

    def test_saving_a_bad_address_is_said_beside_the_field_and_the_button_for_another_service(self):
        for service in ('music_assistant', 'home_assistant', 'presenter_llm'):
            dialog = page('ftp://speakers.example')
            dialog.address_notice.visible = False
            row = self.press(dialog, lambda: dialog.save_connection(service, dialog.connection_fields))
            self.assert_said(dialog, row, 'must be HTTP or HTTPS')
            self.assertTrue(dialog.address_notice.visible)
            self.assertEqual(dialog.address_notice.text, row.text)
            self.assertEqual(online.config()[service]['endpoint'], '')
            # Pressing again starts clean, and the field shows the address as it was saved.
            dialog.connection_fields['endpoint'].set_text('speakers.example:8095')
            dialog.toasts.clear()
            dialog.press(row, lambda: dialog.save_connection(service, dialog.connection_fields))
            self.assertEqual((row.text, row.classes), ('what this button does', set()))
            self.assertFalse(dialog.address_notice.visible)
            self.assertEqual(dialog.connection_fields['endpoint'].text, 'https://speakers.example:8095')
            self.assertEqual(dialog.toasts, [next_prefs.NAMES[service] + ' settings saved'])

    def test_a_failed_test_is_said_beside_the_test_button_with_the_http_hint(self):
        dialog = page(self.jellyfin.url.split('://')[1])
        dialog.connection_fields['token'].set_text('fixture0token')
        row = self.press(dialog, lambda: dialog.test_connection('music_assistant', dialog.connection_fields))
        self.assert_said(dialog, row, 'Music Assistant could not be reached', 'type http://')
        self.assertIn('music_assistant', dialog.failures)
        dialog = page(self.jellyfin.url)
        row = self.press(dialog, lambda: dialog.test_connection('jellyfin', dialog.connection_fields))
        self.assert_said(dialog, row, 'Add a token')

    def test_the_http_hint_survives_saving_the_address_the_page_shows_back(self):
        # Review 2026-12-11: Save rewrote a bare host to https://, and the next Save or Test sent that back
        # as if typed in full, so the hint for a guessed HTTPS was gone from the second action on.
        dialog = page(self.jellyfin.url.split('://')[1])
        dialog.connection_fields['token'].set_text('fixture0token')
        self.assertTrue(dialog.save_connection('music_assistant', dialog.connection_fields))
        self.assertTrue(dialog.connection_fields['endpoint'].text.startswith('https://'))
        for _ in range(2):
            row = self.press(dialog, lambda: dialog.test_connection('music_assistant', dialog.connection_fields))
            self.assert_said(dialog, row, 'could not be reached', 'type http://')

    def test_a_broken_scheme_is_refused_rather_than_taken_for_a_host(self):
        for typed in ('https:/media.example.org', 'http:media.example.org', 'HTTPS:media.example.org'):
            with self.assertRaises(online.AddressError, msg=typed) as caught:
                online.save_connection('music_assistant', {'endpoint': typed})
            self.assertIn('broken scheme', str(caught.exception))

    def test_twitch_and_lighting_steps_say_what_is_missing(self):
        dialog = page('')
        row = self.press(dialog, dialog.twitch_finish)
        self.assert_said(dialog, row, 'Begin sign-in first.')
        with patch.object(next_prefs.provider_auth, 'validate_saved_twitch', side_effect=OSError('disk')):
            row = self.press(dialog, dialog.twitch_check)
        self.assert_said(dialog, row, 'disk.')
        with patch.object(next_prefs.provider_auth, 'validate_saved_twitch', return_value={'state': 'none'}):
            row = self.press(dialog, dialog.twitch_check)
        self.assert_said(dialog, row, 'No saved Twitch sign-in yet')
        dialog.lighting_room = types.SimpleNamespace(get_selected=lambda: 0)
        dialog.lighting_rooms = []
        row = self.press(dialog, dialog.unlink_lighting)
        self.assert_said(dialog, row, 'choose a room first')

    def test_no_connection_action_reports_a_failure_to_the_status_row_alone(self):
        root = Path(next_prefs.__file__).parent
        for name in ('next_prefs.py', 'next_twitch.py'):
            source = (root / name).read_text()
            self.assertNotRegex(source, r'connection_notice\.set_subtitle\((str|sentence)\(error', name)
        source = (root / 'next_prefs.py').read_text()
        page_code = source[source.index('    def open_connection'):source.index('    def build_sound')]
        plain = [line.strip() for line in page_code.splitlines() if 'button_row(' in line]
        self.assertEqual(len(plain), 2, plain)          # Jellyfin's two sign-ins, which report in its Sign-in row
        self.assertTrue(all('jellyfin' in line for line in plain), plain)


class Documents(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent

    @unittest.skipUnless((ROOT / 'README.md').exists(), 'the built package carries no README')
    def test_readme_and_changelog_describe_quick_connect_for_sso_accounts(self):
        for name in ('README.md', 'CHANGELOG.md'):
            text = (self.ROOT / name).read_text()
            self.assertIn('Quick Connect', text, name)
            self.assertIn('SSO', text, name)


if __name__ == '__main__':
    unittest.main()
