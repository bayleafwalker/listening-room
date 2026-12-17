#!/usr/bin/env python3
"""PH (docs/plans/listening-room-ph.md): the implementation's own tests for pairing and the phone's page.

The acceptance probe (tests/probes/listening-ph-acceptance.py) reads the outcome through the real service and the
real window. These cover what it leaves out or reaches only once:

  Pairings   the store's rules: asked, approved, claimed once; bounded; a session of its own; nothing secret kept
  Page       phone_page.render: every value escaped, the token only in addresses, nothing from elsewhere
  Still      the real service: only the handing-over session sets the room's still (PD3), what it takes, when it goes
  Desktop    desktop_link's pairing against a small fake service: refused before sending, words, private files
  Share      the one KDE Connect call that sends a link (a patched subprocess: no KDE Connect is ever asked)
"""
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))

import desktop_link  # noqa: E402
import mcp_store  # noqa: E402
import online_services  # noqa: E402
import phone_page  # noqa: E402

# What a listener must never be shown (the acceptance probe's reading of "command-line text").
CLI_TEXT = re.compile(r'(?i)(^|\s)--?[a-z][a-z-]+\b|\.json\b|token[- ]file|\bchmod\b|listening-mcp|listening-desktop-link'
                      r'|\bkubectl\b|(^|[\s(\'"])(~|/)[\w.-]+/[\w./-]+|\bXDG_|command line|\bterminal\b')
JPEG = b'\xff\xd8\xff\xe0' + b'\0' * 64
PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 64


class Pairings(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='ph-store-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = mcp_store.Store(self.dir)

    def kept(self):
        return b''.join(path.read_bytes() for path in self.dir.rglob('*') if path.is_file())

    def test_asked_approved_and_claimed_once(self):
        code, secret, seconds = self.store.ask_pairing('Study desk', '192.0.2.7')
        self.assertRegex(code, r'^[A-Z0-9]{4}-[A-Z0-9]{4}$')
        self.assertLessEqual(seconds, 600)
        self.assertEqual(self.store.list_tokens(), [])
        self.assertEqual(self.store.claim_pairing(secret), 'pending')
        self.assertIsNone(self.store.claim_pairing(code))
        self.assertIsNone(self.store.claim_pairing('x' * 43))
        self.assertEqual([(row['code'], row['name']) for row in self.store.list_pairings()], [(code, 'Study desk')])
        approved = self.store.approve_pairing(code)
        self.assertEqual(approved['session'], 'study-desk')
        self.assertEqual(self.store.list_pairings(), [])            # approved: no longer waiting
        self.assertEqual(self.store.list_tokens(), [])              # and still no token until the desktop claims
        token, session = self.store.claim_pairing(secret)
        self.assertEqual(session, 'study-desk')
        record = self.store.token(token, 'desktop')
        self.assertEqual((record['kind'], record['session']), ('desktop', 'study-desk'))
        self.assertIsNone(self.store.token(token, 'client'))
        self.assertIsNone(self.store.token(token, 'listener'))
        self.assertIsNone(self.store.claim_pairing(secret))         # once
        with self.assertRaises(mcp_store.StoreError):
            self.store.approve_pairing(code)

    def test_neither_the_secret_nor_the_token_is_kept(self):
        code, secret, _ = self.store.ask_pairing('Desk')
        self.assertNotIn(secret.encode(), self.kept())
        self.store.approve_pairing(code)
        token, _ = self.store.claim_pairing(secret)
        self.assertNotIn(secret.encode(), self.kept())
        self.assertNotIn(token.encode(), self.kept())
        for path in self.dir.glob('*.json'):
            self.assertFalse(stat.S_IMODE(path.stat().st_mode) & 0o077, path.name)

    def test_a_code_is_approved_as_a_person_types_it(self):
        code, secret, _ = self.store.ask_pairing('Desk')
        self.store.approve_pairing(code.replace('-', '').lower())
        self.assertNotIn(self.store.claim_pairing(secret), (None, 'pending'))

    def test_an_unknown_code_approves_nothing_and_says_so(self):
        with self.assertRaisesRegex(mcp_store.StoreError, 'no pairing with the code'):
            self.store.approve_pairing('ZZZZ-0000')
        self.assertEqual(self.store.list_tokens(), [])

    def test_a_session_of_its_own(self):
        self.store.add_token('old', desktop='desk')
        self.store.revoke_token('old')
        sessions = []
        for _ in range(3):
            code, secret, _ = self.store.ask_pairing('Desk')
            sessions.append(self.store.approve_pairing(code)['session'])
        # Never a session a token had, live or revoked, and never one another approval just took.
        self.assertEqual(len(set(sessions)), 3)
        self.assertNotIn('desk', sessions)

    def test_the_administrator_names_the_session(self):
        hand, _ = self.store.add_token('den-desktop', desktop='den')
        code, secret, _ = self.store.ask_pairing('Desk')
        self.assertEqual(self.store.approve_pairing(code, 'den')['session'], 'den')
        token, session = self.store.claim_pairing(secret)
        self.assertEqual(session, 'den')
        self.assertIsNotNone(self.store.token(hand, 'desktop'))     # the set-up written by hand keeps working
        with self.assertRaises(mcp_store.StoreError):
            self.store.approve_pairing(self.store.ask_pairing('Desk')[0], 'not a name')

    def test_a_claim_never_takes_over_another_kind_of_token(self):
        self.store.add_token('paired-den', grants=['read'])
        code, secret, _ = self.store.ask_pairing('Desk')
        self.store.approve_pairing(code, 'den')
        with self.assertRaises(mcp_store.StoreError):
            self.store.claim_pairing(secret)
        self.assertEqual([row['kind'] for row in self.store.list_tokens()], ['client'])

    def test_bounded_however_many_ask(self):
        for index in range(60):
            self.store.ask_pairing('Flood', '192.0.2.%d' % index)
        self.assertEqual(len(self.store.list_pairings()), mcp_store.PAIR_PENDING)
        self.assertIsNone(self.store.ask_pairing('One more', '198.51.100.1'))

    def test_one_address_replaces_its_own_oldest_and_nobody_elses(self):
        other = self.store.ask_pairing('Other desk', '192.0.2.1')[0]
        mine = [self.store.ask_pairing('Mine %d' % index, '192.0.2.2')[0] for index in range(9)]
        waiting = {row['code'] for row in self.store.list_pairings()}
        self.assertIn(other, waiting)
        self.assertEqual(waiting - {other}, set(mine[-mcp_store.PAIR_PER_ADDRESS:]))

    def test_a_pairing_given_up_no_longer_approves_or_claims(self):
        code, secret, _ = self.store.ask_pairing('Desk')
        self.assertFalse(self.store.withdraw_pairing('another secret'))
        self.assertTrue(self.store.withdraw_pairing(secret))
        self.assertEqual(self.store.list_pairings(), [])
        with self.assertRaises(mcp_store.StoreError):
            self.store.approve_pairing(code)
        self.assertIsNone(self.store.claim_pairing(secret))
        code, secret, _ = self.store.ask_pairing('Desk')     # approved but not claimed yet: given up all the same
        self.store.approve_pairing(code)
        self.assertTrue(self.store.withdraw_pairing(secret))
        self.assertIsNone(self.store.claim_pairing(secret))
        self.assertFalse(self.store.withdraw_pairing(secret))
        self.assertNotIn(secret.encode(), self.kept())

    def test_a_pairing_expires(self):
        code, secret, seconds = self.store.ask_pairing('Desk')
        with mock.patch.object(mcp_store.time, 'time', return_value=mcp_store.time.time() + seconds + 1):
            self.assertEqual(self.store.list_pairings(), [])
            self.assertIsNone(self.store.claim_pairing(secret))
            with self.assertRaises(mcp_store.StoreError):
                self.store.approve_pairing(code)

    def test_a_name_carries_no_control_characters(self):
        self.store.ask_pairing('Desk \x1b[31mred\x07\n')
        name = self.store.list_pairings()[0]['name']
        self.assertTrue(name.isprintable(), repr(name))
        self.assertEqual(self.store.ask_pairing('\x07')[0] in {row['code'] for row in self.store.list_pairings()}, True)


class Parsed:
    def __init__(self, text):
        import html.parser
        owner = self
        self.tags, self.text, self.hidden = [], [], 0

        class Reader(html.parser.HTMLParser):
            def handle_starttag(self, tag, attrs):
                owner.tags.append((tag, dict(attrs)))
                owner.hidden += tag in ('script', 'style')

            def handle_endtag(self, tag):
                owner.hidden -= tag in ('script', 'style')

            def handle_data(self, data):
                if not owner.hidden and data.strip():
                    owner.text.append(data.strip())
        Reader(convert_charrefs=True).feed(text)

    def said(self):
        return ' '.join(self.text + [value for _, attrs in self.tags for key, value in attrs.items()
                                     if key in ('alt', 'title', 'aria-label') and value])


class Page(unittest.TestCase):
    HOSTILE = '"><script>alert(1)</script><img src=x onerror=alert(2)> & \'x\''
    TOKEN = 'listener-token-0123456789abcdef'

    def render(self, **changes):
        status = {'station': 'Evening', 'title': 'Nocturne', 'artist': 'Someone', 'listeners': 2, 'playing': True}
        status.update(changes.pop('status', {}))
        values = dict(room='Midnight Library', has_still=True, token=self.TOKEN, variant='full', nonce='n0nce')
        values.update(changes)
        return phone_page.render(status, values['room'], values['has_still'], values['token'], values['variant'],
                                 values['nonce'])

    def test_it_says_what_plays_and_where(self):
        page = Parsed(self.render())
        said = page.said()
        for words in ('Midnight Library', 'Evening', 'Nocturne', 'Someone', '2 listening', 'Music only', 'presenter'):
            self.assertIn(words, said)
        audio = [attrs for tag, attrs in page.tags if tag == 'audio']
        self.assertEqual(len(audio), 1)
        self.assertIn('controls', audio[0])
        self.assertEqual(audio[0]['src'], 'full.mp3?token=' + self.TOKEN)

    def test_the_music_only_choice_is_the_page_on_the_other_stream(self):
        page = Parsed(self.render(variant='music'))
        self.assertEqual([attrs['src'] for tag, attrs in page.tags if tag == 'audio'], ['music.mp3?token=' + self.TOKEN])
        self.assertEqual(Parsed(self.render(variant='elsewhere.mp3')).tags, Parsed(self.render()).tags)

    def test_no_name_becomes_markup(self):
        text = self.render(room=self.HOSTILE, status={'station': self.HOSTILE, 'title': self.HOSTILE, 'artist': self.HOSTILE})
        page = Parsed(text)
        self.assertEqual([tag for tag, _ in page.tags if tag == 'script'], ['script'])      # the page's own, alone
        self.assertEqual(len([tag for tag, _ in page.tags if tag == 'img']), 1)
        self.assertFalse(any('onerror' in attrs for _, attrs in page.tags))
        self.assertIn(self.HOSTILE, page.said())

    def test_a_token_cannot_leave_its_attribute(self):
        page = Parsed(self.render(token='a"><script>x</script>&b=c d'))
        self.assertEqual([tag for tag, _ in page.tags if tag == 'script'], ['script'])
        self.assertTrue(all('token=a%22%3E%3Cscript%3Ex%3C%2Fscript%3E%26b%3Dc%20d' in attrs['src']
                            for tag, attrs in page.tags if tag in ('audio', 'img')))

    def test_the_token_is_only_in_addresses_and_every_address_is_the_stations_own(self):
        text = self.render()
        page = Parsed(text)
        self.assertNotIn(self.TOKEN, page.said())
        self.assertNotIn(self.TOKEN, phone_page.SCRIPT)
        self.assertIsNone(re.search(r'https?://', text))
        base = 'https://service.example/stream/handoff-den/?token=' + self.TOKEN
        for _, attrs in page.tags:
            for key in ('src', 'href', 'data-stream'):
                if key in attrs:
                    parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, attrs[key]))
                    self.assertEqual(parts.netloc, 'service.example')
                    self.assertTrue(parts.path.startswith('/stream/handoff-den/'), attrs[key])

    def test_without_a_room_there_is_no_picture_and_no_empty_name(self):
        page = Parsed(self.render(room='', has_still=False))
        self.assertEqual([tag for tag, _ in page.tags if tag == 'img'], [])
        self.assertIn('Evening', page.said())

    def test_the_policy_allows_the_page_itself_and_nothing_else(self):
        policy = phone_page.policy('n0nce')
        self.assertIn("default-src 'none'", policy)
        self.assertNotRegex(policy, r"\*|https?:|unsafe")
        self.assertEqual(self.render().count('nonce="n0nce"'), 2)

    def test_only_a_jpeg_or_a_png_is_a_picture(self):
        self.assertEqual(phone_page.picture_type(JPEG), 'image/jpeg')
        self.assertEqual(phone_page.picture_type(PNG), 'image/png')
        for other in (b'', b'<svg xmlns="http://www.w3.org/2000/svg"/>', b'<html>', b'GIF89a'):
            self.assertIsNone(phone_page.picture_type(other))


class Still(unittest.TestCase):
    """The real service, with the PHC oracles' rig (a fake library, real ffmpeg)."""

    @classmethod
    def setUpClass(cls):
        import test_listening_phc_oracles as phc
        cls.phc = phc
        cls.rig = phc.Rig(audiomuse=None)
        cls.attic = cls.rig.service.token('attic-desktop', desktop='attic')

    @classmethod
    def tearDownClass(cls):
        cls.rig.close()

    def ask(self, method, path, data=None, token=None, kind=None):
        headers = {}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if kind:
            headers['Content-Type'] = kind
        if path.startswith('http'):
            parts = urllib.parse.urlsplit(path)
            path = parts.path + ('?' + parts.query if parts.query else '')
        return self.phc.o18m.http_request(self.rig.port, method, path, data, headers)

    def hand_over(self, room=None):
        body = self.phc.body(seed=self.phc.SEED_LONG, generation='audiomuse')
        if room is not None:
            body['room'] = room
        status, answer = self.rig.handoff(body)
        return status, answer

    def pictures(self, page):
        return [attrs for tag, attrs in Parsed(self.ask('GET', page)[2].decode()).tags if tag == 'img']

    def test_the_still_is_the_handing_over_sessions_alone_and_goes_with_the_handoff(self):
        status, answer = self.hand_over({'name': 'Midnight Library'})
        self.assertEqual(status, 200, answer)
        page = answer['page']
        self.assertEqual(self.pictures(page), [])
        put = lambda data, token, kind='image/jpeg': self.ask('PUT', '/desktop/handoff/still', data, token, kind)[0]
        listener = urllib.parse.parse_qs(urllib.parse.urlsplit(page).query)['token'][0]
        # Another session's desktop token has no handoff of its own to set a picture on; a listener token and no
        # token are not desktop tokens at all.
        self.assertEqual(put(JPEG, self.attic), 409)
        self.assertEqual(put(JPEG, listener), 401)
        self.assertEqual(put(JPEG, None), 401)
        self.assertEqual(self.pictures(page), [])
        # Not a picture, and too large a one.
        self.assertEqual(put(b'<svg onload="alert(1)"/>', self.rig.desktop, 'image/svg+xml'), 415)
        self.assertEqual(put(b'\xff\xd8\xff' + b'\0' * phone_page.MAX_STILL, self.rig.desktop), 413)
        self.assertEqual(self.pictures(page), [])
        self.assertEqual(put(JPEG, self.rig.desktop), 200)
        shown = self.pictures(page)
        self.assertEqual([attrs['alt'] for attrs in shown], ['Midnight Library'])
        address = urllib.parse.urljoin(page, shown[0]['src'])
        status, headers, raw = self.ask('GET', address)
        self.assertEqual((status, headers['content-type'], raw), (200, 'image/jpeg', JPEG))
        self.assertEqual(headers['x-content-type-options'], 'nosniff')
        self.assertIn('no-store', headers['cache-control'])
        self.assertEqual(self.ask('GET', address.split('?')[0])[0], 401)
        self.assertEqual(self.ask('GET', address.split('?')[0], token=self.rig.desktop)[0], 401)
        # HEAD answers the page's headers alone.
        status, headers, raw = self.ask('HEAD', page)
        self.assertEqual((status, raw), (200, b''))
        # The next handoff has its own page: the earlier room and picture are gone with the earlier station.
        status, answer = self.hand_over()
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.pictures(answer['page']), [])
        self.assertNotIn('Midnight Library', self.ask('GET', answer['page'])[2].decode())
        self.assertEqual(self.ask('GET', address)[0], 401)
        self.rig.stop()
        self.assertEqual(put(JPEG, self.rig.desktop), 409)           # no handoff on air: nowhere to show it

    def test_a_room_is_a_name_and_nothing_else(self):
        for room in ('Midnight Library', {'name': 7}, {'name': 'x' * 101}, {'name': 'Den', 'path': '/home/someone'},
                     {'name': 'Den', 'still': 'file:///home/someone/still.png'}):
            status, answer = self.hand_over(room)
            self.assertEqual(status, 400, room)
        status, answer = self.hand_over({'name': 'Den\x1b[31m <b>'})
        self.assertEqual(status, 200, answer)
        text = self.ask('GET', answer['page'])[2].decode()
        self.assertNotIn('\x1b', text)
        self.assertNotIn('<b>', text)
        self.rig.stop()

    def test_a_pairing_given_up_is_forgotten_by_the_service(self):
        status, _, raw = self.ask('POST', '/desktop/pair', json.dumps({'name': 'Given up'}).encode(), kind='application/json')
        self.assertEqual(status, 200)
        secret = json.loads(raw)['pairing']
        claim = json.dumps({'pairing': secret}).encode()
        self.assertEqual(json.loads(self.ask('POST', '/desktop/pair/claim', claim, kind='application/json')[2]),
                         {'state': 'pending'})
        self.assertEqual(self.ask('POST', '/desktop/pair/cancel', claim, kind='application/json')[0], 200)
        self.assertEqual(self.ask('POST', '/desktop/pair/claim', claim, kind='application/json')[0], 404)
        self.assertEqual(self.ask('POST', '/desktop/pair/cancel', claim, kind='application/json')[0], 404)
        self.assertEqual(self.ask('POST', '/desktop/pair/cancel', b'{}', kind='application/json')[0], 400)

    def test_unpair_ends_the_handoff_and_its_page(self):
        token = self.rig.service.token('cellar-desktop', desktop='cellar')
        status, answer = self.rig.handoff(self.phc.body(seed=self.phc.SEED_LONG, generation='audiomuse'), token)
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.ask('GET', answer['page'])[0], 200)
        self.assertEqual(self.ask('DELETE', '/desktop/pair', token=token)[0], 200)
        self.assertEqual(self.ask('GET', answer['page'])[0], 401)
        self.assertEqual(self.ask('GET', '/desktop/handoff', token=token)[0], 401)
        self.assertEqual(self.ask('GET', '/desktop/handoff', token=self.rig.desktop)[0], 200)   # nobody else's


class FakeService:
    """POST /desktop/pair, POST /desktop/pair/claim and DELETE /desktop/pair as the plan has them."""

    def __init__(self, old=False):
        owner = self
        self.requests, self.approved, self.old, self.refuse, self.cancelled = [], False, old, False, None

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                owner.requests.append((self.command, self.path, raw, self.headers.get('Authorization')))
                status, body = owner.route(self.command, self.path, json.loads(raw or b'{}'), self.headers.get('Authorization'))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_DELETE = do_PUT = answer

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, method, path, body, authorization):
        if self.old:
            return 404, {'error': 'not found'}
        if (method, path) == ('POST', '/desktop/pair'):
            return 200, {'code': 'ABCD-2345', 'pairing': 'secret-' + 'x' * 36, 'expires_in': 600}
        if (method, path) == ('POST', '/desktop/pair/cancel'):
            self.cancelled = body.get('pairing')
            return 200, {'withdrawn': True}
        if (method, path) == ('POST', '/desktop/pair/claim'):
            if body.get('pairing') != 'secret-' + 'x' * 36:
                return 404, {'error': 'no such pairing is waiting'}
            return 200, {'state': 'approved', 'token': 'issued-token-123', 'session': 'desk'} if self.approved else {'state': 'pending'}
        if self.refuse or authorization != 'Bearer issued-token-123':
            return 401, {'error': 'a valid desktop token is required'}
        if (method, path) == ('DELETE', '/desktop/pair'):
            return 200, {'revoked': True}
        if (method, path) == ('GET', '/desktop/handoff'):
            return 200, {'station': 'handoff-desk', 'available': False, 'reason': 'nothing yet'}
        return 404, {'error': 'not found'}

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class Desktop(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='ph-desktop-'))
        self.addCleanup(shutil.rmtree, self.home, True)
        environment = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.home / 'config'), 'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.service = FakeService()
        self.addCleanup(self.service.stop)

    def words(self, error):
        text = str(error)
        self.assertGreaterEqual(len(re.findall(r'[A-Za-z]{3,}', text)), 3, text)
        self.assertIsNone(CLI_TEXT.search(text), text)
        return text

    def test_an_address_a_token_could_not_travel_to_is_refused_before_anything_is_sent(self):
        with mock.patch.object(desktop_link, '_request', side_effect=AssertionError('sent')):
            for address in ('http://192.0.2.10:8765', 'http://listening.example.lan', 'ftp://listening.example.lan',
                            'https://someone:secret@listening.example.lan', 'https://', '', '  '):
                with self.assertRaises(ValueError) as refused:
                    desktop_link.pair_ask(address)
                self.words(refused.exception)
                self.assertNotIn('secret', str(refused.exception))
        self.assertRegex(self.words(self.refusal(desktop_link.pair_address, 'http://192.0.2.10:8765')), 'https')
        self.assertEqual(desktop_link.pair_address('listening.example.lan/'), 'https://listening.example.lan')
        self.assertEqual(desktop_link.pair_address(' http://localhost:8765 '), 'http://localhost:8765')

    def refusal(self, function, *args):
        with self.assertRaises(ValueError) as refused:
            function(*args)
        return refused.exception

    def test_paired_without_a_file_written_by_hand(self):
        self.assertIsNone(desktop_link.pairing())
        asked = desktop_link.pair_ask(self.service.base)
        self.assertEqual(asked['code'], 'ABCD-2345')
        method, path, raw, authorization = self.service.requests[-1]
        self.assertEqual((method, path, authorization), ('POST', '/desktop/pair', None))
        self.assertTrue(json.loads(raw)['name'].strip())
        self.assertIsNone(desktop_link.pair_claim(self.service.base, asked['pairing']))
        method, path, raw, authorization = self.service.requests[-1]
        self.assertEqual((path, authorization), ('/desktop/pair/claim', None))        # the secret is in the body alone
        self.assertEqual(json.loads(raw), {'pairing': asked['pairing']})
        self.service.approved = True
        claimed = desktop_link.pair_claim(self.service.base, asked['pairing'])
        self.assertEqual(claimed, {'token': 'issued-token-123', 'session': 'desk'})
        desktop_link.save_pairing(self.service.base, claimed['token'], claimed['session'])
        service, token_file = desktop_link.configured()
        self.assertEqual(service, self.service.base)
        self.assertEqual(Path(token_file).read_text().strip(), 'issued-token-123')
        self.assertEqual(desktop_link.protocol.read_token(token_file), 'issued-token-123')
        for path in (self.home / 'config').rglob('*'):
            if path.is_file():
                self.assertFalse(stat.S_IMODE(path.stat().st_mode) & 0o077, path)
        self.assertNotIn('issued-token-123', desktop_link.config_path().read_text())
        self.assertEqual(desktop_link.pairing(), {'service': self.service.base, 'host': '127.0.0.1', 'by_hand': False})
        self.assertIs(desktop_link.pairing_accepted(), True)
        self.service.refuse = True
        self.assertIs(desktop_link.pairing_accepted(), False)

    def test_what_goes_wrong_is_said_in_words(self):
        old = FakeService(old=True)
        self.addCleanup(old.stop)
        self.assertRegex(self.words(self.refusal(desktop_link.pair_ask, old.base)), 'too old')
        self.assertRegex(self.words(self.refusal(desktop_link.pair_claim, self.service.base, 'another secret')), 'not approved')
        self.assertIsInstance(self.refusal(desktop_link.pair_claim, self.service.base, 'another secret'), desktop_link.PairingOver)
        away = FakeService()
        away.stop()
        gone = self.refusal(desktop_link.pair_ask, away.base)
        self.assertIsInstance(gone, desktop_link.Unreachable)
        self.assertRegex(self.words(gone), 'answers')

    def test_not_paired_and_refused_are_words_that_lead_to_set_up(self):
        not_paired = self.refusal(desktop_link.handoff, {'station': {}})
        self.assertIsInstance(not_paired, desktop_link.NotPaired)
        self.assertRegex(self.words(not_paired), 'Set up the phone')
        desktop_link.save_pairing(self.service.base, 'a-token-the-service-forgot')
        refused = self.refusal(desktop_link.handoff, {'station': {}})
        self.assertIsInstance(refused, desktop_link.TokenRefused)
        self.assertRegex(self.words(refused), 'Set up the phone again')
        self.assertNotIn('a-token-the-service-forgot', str(refused))
        # A pairing whose token file was widened or lost is not read, and is said without naming the file.
        os.chmod(desktop_link.token_path(), 0o644)
        broken = self.refusal(desktop_link.handoff, {'station': {}})
        self.assertIsInstance(broken, desktop_link.NotPaired)
        self.words(broken)

    def test_unpair_asks_the_service_once_and_forgets_also_when_it_is_away(self):
        desktop_link.save_pairing(self.service.base, 'issued-token-123', 'desk')
        before = len(self.service.requests)
        self.assertTrue(desktop_link.unpair())
        self.assertEqual([(method, path, authorization) for method, path, _, authorization in self.service.requests[before:]],
                         [('DELETE', '/desktop/pair', 'Bearer issued-token-123')])
        self.assertEqual([path for path in (self.home / 'config').rglob('*') if path.is_file()], [])
        self.assertIsNone(desktop_link.pairing())
        desktop_link.save_pairing(self.service.base, 'issued-token-123', 'desk')
        self.service.stop()
        self.assertFalse(desktop_link.unpair())
        self.assertEqual([path for path in (self.home / 'config').rglob('*') if path.is_file()], [])

    def hand_written(self):
        """A set-up written by hand, as before PH: its token file is the person's own, outside the app's folder."""
        secrets_dir = self.home / 'secrets'
        secrets_dir.mkdir()
        token_file = secrets_dir / 'my-desktop.token'
        token_file.write_text('issued-token-123\n')
        os.chmod(token_file, 0o600)
        desktop_link.config_path().parent.mkdir(parents=True)
        desktop_link.config_path().write_text(json.dumps({'service': self.service.base, 'token_file': str(token_file)}))
        return token_file

    def test_a_set_up_written_by_hand_is_used_and_never_undone_here(self):
        token_file = self.hand_written()
        self.assertEqual(desktop_link.pairing(), {'service': self.service.base, 'host': '127.0.0.1', 'by_hand': True})
        self.assertIs(desktop_link.pairing_accepted(), True)            # used, as before
        before = len(self.service.requests)
        self.assertIsNone(desktop_link.unpair())
        self.assertEqual(self.service.requests[before:], [])            # not revoked on the service
        self.assertEqual(token_file.read_text(), 'issued-token-123\n')  # nor removed here
        self.assertTrue(desktop_link.config_path().exists())
        # Marked paired by hand, but naming another file than the app's own: still not the app's to undo.
        desktop_link.config_path().write_text(json.dumps({'service': self.service.base, 'token_file': str(token_file),
                                                          'paired': True}))
        self.assertTrue(desktop_link.pairing()['by_hand'])
        self.assertIsNone(desktop_link.unpair())
        self.assertTrue(token_file.exists())
        # Pairing in the app takes its place; Unpair then removes only what the app wrote.
        desktop_link.save_pairing(self.service.base, 'issued-token-123', 'desk')
        self.assertFalse(desktop_link.pairing()['by_hand'])
        self.assertTrue(desktop_link.unpair())
        self.assertFalse(desktop_link.config_path().exists() or desktop_link.token_path().exists())
        self.assertEqual(token_file.read_text(), 'issued-token-123\n')

    def test_the_room_goes_with_the_handoff_and_the_still_only_to_a_service_with_a_page(self):
        desktop_link.save_pairing(self.service.base, 'issued-token-123', 'desk')
        sent = []

        def request(method, path, body=None, timeout=None, service=None, token_file=None, raw=None):
            sent.append((method, path, body, raw))
            links = {'full': 'https://s.example/stream/handoff-desk/full.mp3?token=t', 'music': 'https://s.example/stream/handoff-desk/music.mp3?token=t'}
            return 200, dict({'links': links}, **({'page': 'https://s.example/stream/handoff-desk/?token=t'} if self.page else {}))
        with mock.patch.object(desktop_link, '_desktop_request', side_effect=request):
            self.page = True
            answer = desktop_link.handoff({'station': {'name': 'Evening'}}, room='Midnight  Library', still=lambda: ('image/jpeg', JPEG))
            self.assertIn('page', answer)
            self.assertEqual(sent[0][2]['room'], {'name': 'Midnight Library'})
            self.assertEqual(sent[1], ('PUT', '/desktop/handoff/still', None, ('image/jpeg', JPEG)))
            del sent[:]
            self.page = False                   # an older service: the bare links, and no picture is sent anywhere
            answer = desktop_link.handoff({'station': {'name': 'Evening'}}, room='Den', still=lambda: ('image/jpeg', JPEG))
            self.assertNotIn('page', answer)
            self.assertEqual([entry[:2] for entry in sent], [('POST', '/desktop/handoff')])
            del sent[:]
            self.page = True                    # a picture that cannot be made never fails the handoff
            answer = desktop_link.handoff({'station': {'name': 'Evening'}}, still=lambda: 1 / 0)
            self.assertIn('page', answer)
            self.assertNotIn('room', sent[0][2])


class Cancel(unittest.TestCase):
    """Preferences' pairing group: Cancel (or closing Preferences) while a claim is on its way keeps nothing and
    tells the service. The group runs without a window: its rows are stand-ins, its requests are run by hand."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='ph-cancel-'))
        self.addCleanup(shutil.rmtree, self.home, True)
        environment = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.home / 'config'), 'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.service = FakeService()
        self.addCleanup(self.service.stop)
        import next_pairing
        self.module = next_pairing
        self.jobs = []
        patcher = mock.patch.object(next_pairing, 'run_async', lambda fn, ok=None, err=None, pool=None:
                                    self.jobs.append((fn, ok, err)))
        patcher.start()
        self.addCleanup(patcher.stop)
        group = next_pairing.PairingGroup.__new__(next_pairing.PairingGroup)
        group.dialog = mock.Mock(closed=False)
        group.state, group.address, group.code = mock.Mock(), mock.Mock(), mock.Mock()
        group.pair_row = group.code_row = group.cancel_row = group.unpair_row = mock.Mock()
        group.address.get_text.return_value = self.service.base
        group.waiting, group.timer, group.asking, group.generation, group.verified = None, None, False, 0, False
        group.schedule = lambda: None
        self.group = group
        group.pair()
        fn, ok, _ = self.jobs.pop()
        ok(fn())                                   # the code is shown
        self.assertIsNotNone(group.waiting)
        self.service.approved = True               # approved on the service while the claim is on its way

    def run_claim(self):
        self.group.waiting['deadline'] = float('inf')
        self.group.claim()
        return self.jobs.pop()

    def withdrawn(self):
        for _ in range(100):
            if self.service.cancelled:
                return self.service.cancelled
            threading.Event().wait(.02)
        return None

    def files(self):
        return [path for path in (self.home / 'config').rglob('*') if path.is_file()]

    def check_given_up(self, give_up):
        fn, ok, _ = self.run_claim()
        give_up()                                  # before the claim's answer arrives
        self.assertIsNone(fn())                    # the claimed token ...
        ok(None)
        self.assertEqual(self.files(), [])         # ... is kept nowhere,
        revokes = [r for r in self.service.requests if r[:2] == ('DELETE', '/desktop/pair')]
        self.assertEqual([r[3] for r in revokes], ['Bearer issued-token-123'])     # is revoked on the service,
        self.assertEqual(self.withdrawn(), 'secret-' + 'x' * 36)                    # and the code is given up there
        self.assertIsNone(desktop_link.pairing())

    def test_cancel_while_the_claim_is_on_its_way_keeps_nothing(self):
        self.check_given_up(self.group.cancel)
        self.assertIn('cancelled', self.group.state.set_subtitle.call_args.args[0])

    def test_closing_preferences_while_the_claim_is_on_its_way_keeps_nothing(self):
        self.check_given_up(self.group.close)

    def test_cancel_before_the_claim_asks_tells_the_service(self):
        self.service.approved = False
        self.group.cancel()
        self.assertEqual(self.withdrawn(), 'secret-' + 'x' * 36)
        self.assertEqual(self.files(), [])

    def test_a_pairing_kept_just_before_cancel_is_said_as_paired(self):
        fn, ok, _ = self.run_claim()
        self.assertTrue(fn())                      # kept first
        self.group.cancel()                        # then Cancel, before the answer reached the window
        ok(True)
        self.assertEqual(desktop_link.pairing()['by_hand'], False)
        self.assertIn('Paired with', self.group.state.set_subtitle.call_args.args[0])
        self.assertIsNone(self.service.cancelled)       # nothing to give up: it was claimed

    def test_a_set_up_written_by_hand_is_shown_as_such_without_unpair(self):
        desktop_link.config_path().parent.mkdir(parents=True, exist_ok=True)
        desktop_link.config_path().write_text(json.dumps({'service': self.service.base, 'token_file': '/elsewhere'}))
        self.group.waiting = None
        rows = {name: mock.Mock() for name in ('pair_row', 'code_row', 'cancel_row', 'unpair_row', 'address')}
        for name, row in rows.items():
            setattr(self.group, name, row)
        rows['address'].get_text.return_value = ''
        self.group.show()
        said = self.group.state.set_subtitle.call_args.args[0]
        self.assertIn('outside this app', said)
        self.assertIsNone(CLI_TEXT.search(said), said)
        rows['unpair_row'].set_visible.assert_called_with(False)
        rows['pair_row'].set_visible.assert_called_with(True)


class Follow(unittest.TestCase):
    """listening-desktop-link without options: a new pairing is used within a second or so, whatever the backoff."""

    def test_a_new_pairing_is_used_at_once_after_a_refused_one(self):
        clock = [0.]
        fake_time = mock.Mock(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
        old = (desktop_link.protocol.service_url('http://127.0.0.1:1'), 'old-token')
        new = (old[0], 'new-token')
        paired_again = 400.                        # by then the refused token's backoff is at its longest

        class Used(BaseException):
            pass

        desktop = mock.Mock(first=threading.Event())
        desktop.first.set()
        link = desktop_link.Link(None, None, desktop, follow=lambda: new if clock[0] >= paired_again else old)
        attempts = []

        def session():
            attempts.append(clock[0])
            if link.token == 'new-token':
                raise Used
            raise desktop_link.Refused('a valid desktop token is required')
        link.session = session
        with mock.patch.object(desktop_link, 'time', fake_time), self.assertRaises(Used):
            link.run()
        self.assertGreater(len(attempts), 4)
        self.assertGreaterEqual(attempts[-2] - attempts[-3], desktop_link.LONGEST_RETRY * .8 - 1e-9)
        self.assertLessEqual(attempts[-1] - paired_again, desktop_link.FOLLOW_SECONDS + 1e-9)


class Share(unittest.TestCase):
    LINK = 'https://listening.example.lan/stream/handoff-desk/?token=t'

    def test_one_call_that_shares_the_link_to_the_phone(self):
        done = mock.Mock(returncode=0, stdout='', stderr='')
        with mock.patch.object(online_services.shutil, 'which', return_value='/fake/kdeconnect-cli'), \
                mock.patch.object(online_services.subprocess, 'run', return_value=done) as run:
            online_services.share_to_phone('phone_1', self.LINK)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ['/fake/kdeconnect-cli', '--share', self.LINK, '--device', 'phone_1'])

    def test_a_failed_share_and_a_missing_kde_connect_are_errors_in_words(self):
        failed = mock.Mock(returncode=1, stdout='', stderr='error: device not reachable')
        with mock.patch.object(online_services.shutil, 'which', return_value='/fake/kdeconnect-cli'), \
                mock.patch.object(online_services.subprocess, 'run', return_value=failed):
            with self.assertRaises(online_services.ConnectionError):
                online_services.share_to_phone('phone_1', self.LINK)
        with mock.patch.object(online_services.shutil, 'which', return_value=None), \
                mock.patch.object(online_services.subprocess, 'run', side_effect=AssertionError('ran')):
            with self.assertRaises(online_services.ConnectionError):
                online_services.share_to_phone('phone_1', self.LINK)

    def test_only_a_link_goes_to_only_a_device_id(self):
        with mock.patch.object(online_services.shutil, 'which', return_value='/fake/kdeconnect-cli'), \
                mock.patch.object(online_services.subprocess, 'run', side_effect=AssertionError('ran')):
            for device, link in (('phone_1', '--ring'), ('phone_1', '/home/someone/file'), ('--pair', self.LINK),
                                 ('phone 1; reboot', self.LINK)):
                with self.assertRaises(online_services.ConnectionError):
                    online_services.share_to_phone(device, link)


if __name__ == '__main__':
    unittest.main()
