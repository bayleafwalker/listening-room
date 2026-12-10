"""Independent acceptance oracles for UXQ-L (links and Listen), at the session's commands.

Owned by the UXQ-L acceptance author, written from docs/plans/listening-room-uxq-l.md before the fixes. Only
criterion 7 (finding L3: a stream link without a file extension) has a part the session alone decides: its `link`
command, which the window, the link sheet and every other client use to play a pasted link. Every other criterion
of the plan is about what the window shows and is judged by tests/probes/listening-uxq-l-acceptance.py; the plan's
"Not encoded at the session" section says why.

Two kinds of test live here:

* ORACLE self-tests (class Oracle): the fixture server answers what the tests say it answers, and the session plays
  a link that does end in .mp3 from this machine. They pass on 2.14.0.
* PRODUCT checks (class ExtensionlessStream): they FAIL (not error) until the fix exists; the guards among them
  (named `test_guard_...`) pass on 2.14.0 and must stay passing.

What runs: the real `room_session.Controller` over the session suite's FakeBackend (no audio), reached through
`session_service.Service.execute`, in its own state folder; a loopback HTTP server stands for the stream's host
(tests/netguard.py allows this machine only, so no test here can reach a real one).

Author-set number: SETTLE_S 10 (a `link` command has been carried out, or refused, within 10 s; it may ask the
server what the link is, and the fixture answers at once).
"""
import http.server
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import room_session  # noqa: E402
import session_service  # noqa: E402
from test_listening_session import FakeBackend  # noqa: E402

SETTLE_S = 10
NOT_YET = 'UXQ-L criterion 7 (L3) is not met: '
STREAM = b'\xff\xfb\x90\x00' * 2048
ROUTES = {'/groovesalad-128-mp3': ('audio/mpeg', STREAM), '/live.mp3': ('audio/mpeg', STREAM),
          '/radio/aac-64': ('audio/aacp', STREAM), '/listen': ('application/ogg', STREAM),
          '/about-us': ('text/html; charset=utf-8', b'<html><title>About us</title></html>')}


class Host:
    """The stream's server: answers GET and HEAD with the content type of ROUTES, 404 otherwise."""

    def __init__(self):
        requests = self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.0'

            def answer(self, body):
                requests.append((self.command, self.path))
                kind, data = ROUTES.get(self.path, (None, b'not here'))
                self.send_response(200 if kind else 404)
                self.send_header('Content-Type', kind or 'text/plain')
                if not (kind or '').startswith('audio/'):      # a live stream has no length
                    self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(data)
                    except OSError:
                        pass

            def do_GET(self):
                self.answer(True)

            def do_HEAD(self):
                self.answer(False)

            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.backend = FakeBackend()
        self.controller = room_session.Controller(self.backend, Path(self.tmp.name) / 'desk')
        self.controller._home_action = lambda *_: None
        self.controller._route_preferred = lambda: None
        self.addCleanup(self.controller.close)
        self.service = session_service.Service(self.controller)
        self.host = Host()
        self.addCleanup(self.host.close)

    def snapshot(self):
        return self.service.execute('inspect', {})

    def link(self, path, destination):
        """Send the session's `link` command and wait until it is carried out or refused.
        Returns (what plays in the room or None, the refusal or error text or '')."""
        refusal = ''
        try:
            self.service.execute('link', {'url': self.host.base + path, 'destination': destination})
        except Exception as error:                      # a refusal is an answer, not a harness failure
            refusal = str(error) or error.__class__.__name__
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end:
            try:
                self.controller.worker.submit(lambda: None).result(timeout=SETTLE_S)
            except Exception:
                pass
            snapshot = self.snapshot()
            errors = ' / '.join(str(v) for v in (snapshot.get('errors') or {}).values() if v)
            if refusal or errors or snapshot.get('active') or (snapshot.get('layers') or {}).get('atmosphere', {}).get('status') == 'Playing':
                if not self.controller.transition:
                    return snapshot, refusal or errors
            time.sleep(.05)
        return self.snapshot(), refusal


class Oracle(Case):
    """The fixture is what the product checks assume."""

    def test_the_fixture_host_answers_with_the_content_types_the_tests_name(self):
        for path, (kind, _data) in ROUTES.items():
            for method in ('GET', 'HEAD'):
                with urllib.request.urlopen(urllib.request.Request(self.host.base + path, method=method), timeout=5) as answer:
                    self.assertEqual(answer.headers.get('Content-Type'), kind, '%s %s' % (method, path))

    def test_a_link_from_this_machine_that_ends_in_mp3_plays(self):
        snapshot, refusal = self.link('/live.mp3', 'music')
        self.assertEqual(refusal, '', 'the premise: a pasted link on this machine with an extension is played')
        music = (snapshot.get('active') or {}).get('music') or {}
        self.assertTrue(str(music.get('url', '')).endswith('/live.mp3'), 'the room plays the link: %r' % music)


class ExtensionlessStream(Case):
    """Criterion 7 (L3): a link without a file extension plays when its server says it is audio; else it is
    refused with the reason."""

    def plays(self, path):
        snapshot, refusal = self.link(path, 'music')
        music = (snapshot.get('active') or {}).get('music') or {}
        if refusal or not str(music.get('url', '')).endswith(path):
            self.fail(NOT_YET + 'the server answers %s for %s, yet the session did not play it: %s'
                      % (ROUTES[path][0], path, refusal or 'no room is playing it (music %r)' % music))

    def test_an_icecast_style_link_answered_as_audio_mpeg_plays(self):
        self.plays('/groovesalad-128-mp3')

    def test_a_link_answered_as_audio_aacp_plays(self):
        self.plays('/radio/aac-64')

    def test_a_link_answered_as_application_ogg_plays(self):
        self.plays('/listen')

    def test_an_extensionless_audio_link_can_be_the_ambience_of_a_room(self):
        self.service.execute('enter', {'room_id': room_session.room_catalogue.RECIPES[0]['id']})
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end and not (self.snapshot().get('active') and not self.controller.transition):
            time.sleep(.05)
        self.assertTrue(self.snapshot().get('active'), 'the premise: a built-in room is entered')
        snapshot, refusal = self.link('/groovesalad-128-mp3', 'atmosphere')
        chosen = (snapshot.get('active') or {}).get('atmosphere') or {}
        if refusal or not str(chosen.get('url', '')).endswith('/groovesalad-128-mp3'):
            self.fail(NOT_YET + 'the server answers audio/mpeg, yet the link did not become the room\'s ambience: %s'
                      % (refusal or 'the room\'s ambience is %r' % chosen))

    def test_guard_a_page_is_not_played_and_the_refusal_is_said(self):
        snapshot, refusal = self.link('/about-us', 'music')
        self.assertFalse(snapshot.get('active'), 'a text/html page must not become the room\'s music')
        self.assertTrue(refusal, 'the session says why it did not play the page')

    def test_guard_a_link_nobody_answers_is_not_played_and_the_refusal_is_said(self):
        self.host.close()
        snapshot, refusal = self.link('/groovesalad-128-mp3', 'music')
        self.assertFalse(snapshot.get('active'), 'a link whose server does not answer must not become the room\'s music')
        self.assertTrue(refusal, 'the session says why it did not play the link')


if __name__ == '__main__':
    unittest.main(verbosity=2)
