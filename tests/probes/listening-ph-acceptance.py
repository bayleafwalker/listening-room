"""PH acceptance: phone pairing in the app, and the phone opens a page, by KDE Connect or QR.

Written by the independent acceptance author from docs/plans/listening-room-ph.md, before the implementation. Three
parts, in one run, all on loopback and in the isolated probe environment (o6_env re-executes this file on a private
Xvfb with its own D-Bus, HOME and XDG directories):

  1. The real service (`src/mcp_service.py serve` with real `token` and `pair` commands, a fake Jellyfin, real ffmpeg;
     the rig of tests/test_listening_phc_oracles.py):
       S  pairing: asked without a token, approved by the service's own command, claimed once (criteria 1-6)
       W  the player page a handoff answers with: what it shows, what it must not carry, and what a listener token
          may and may not do (criteria 7-12)
  2. The real window with a fake service that speaks the plan's interface, and a recording fake `kdeconnect-cli`
     first on PATH (no real KDE Connect is ever asked):
       U  not paired: "Set up phone", never command-line text; public radio still goes (criterion 15)
       K  Preferences keeps "Control rooms from your phone" apart from pairing (criterion 18)
       P  pairing in Preferences without files (criteria 13, 14)
       H  the link goes to the paired phone by KDE Connect, with the QR code and link as fallback (criterion 19, 20)
       X  unpair (criterion 17)
       T  a refused token and an unreachable service lead back to set-up, in words (criterion 16)
  3. The real window against the real service:
       E  the page shows the room the desktop is in: its name and its still (criteria 9, 21)
  DOC  the documents name what was added (criterion 22); N  nothing tried to leave this machine.

Reads by meaning, as the plan's "What the oracles bind" says. Nothing reaches the network (tests/netguard.py is
installed in this process and its children, and every attempt is counted), the desktop session, the real
configuration, real credentials, a real KDE Connect or a real cluster.

Author-set limits: SHOW_S 5 (a request's result shows in the window), APPROVED_S 8 (an approval shows), POLL_MAX_HZ 2
and POLL_GAP_S 5 (how often the claim is asked), REVOKE_S 5, COUNT_S 3, STILL_MIN_PX 480, STILL_MAX_BYTES 1 MiB,
PAIR_EXPIRES_S 600, PENDING_MAX 16.

Writes OUTPUT/ph-acceptance.json (judged by acceptance_verdict.py against expected/ph.checks) and screenshots.
    scripts/listening-dev.sh acceptance OUT ph
"""
import copy
import html.parser
import http.server
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-ph', extra_args={'--repo': {'default': None}})
RESULTS = []
LABEL, SETUP = 'Continue on phone', 'Set up phone'
SHOW_S, APPROVED_S, POLL_MAX_HZ, POLL_GAP_S, REVOKE_S, COUNT_S = 5., 8., 2., 5., 5., 3.
STILL_MIN_PX, STILL_MAX_BYTES, PAIR_EXPIRES_S, PENDING_MAX = 480, 1024 * 1024, 600, 16
CODE, PAIRING = 'KQ7M-3XTD', 'probe-pairing-secret-9f2c4e7a1b6d8035c2aa'
PAIRED_TOKEN = 'probe-paired-desktop-token-ph-7c1d92e4'
LISTENER_TOKEN = 'probe-listener-ph-0c9e'
PHONE_ID, PHONE_NAME = 'probe_phone_1', 'Probe Phone'
YOUTUBE = 'https://www.youtube.com/watch?v=aaaaaaaaaaa'
HOSTILE = 'Evening <script>alert(1)</script> & "mix"'
# Command-line text a listener must never be shown (operator direction): options, file names and paths, the
# service's own commands, a token file.
CLI_TEXT = re.compile(r'(?i)(^|\s)--?[a-z][a-z-]+\b|\.json\b|token[- ]file|\bchmod\b|listening-mcp|listening-desktop-link'
                      r'|\bkubectl\b|(^|[\s(\'"])(~|/)[\w.-]+/[\w./-]+|\bXDG_|command line|\bterminal\b')
EGRESS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:800]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:800]), flush=True)


def guard_network():
    """tests/netguard.py for this process and its children, and a count of every attempt to leave this machine."""
    import netguard
    netguard.install()
    connect, lookup = socket.socket.connect, socket.getaddrinfo

    def counted_connect(self, address):
        if isinstance(address, tuple) and address and not netguard._local(address[0]):
            EGRESS.append(str(address[0]))
        return connect(self, address)

    def counted_lookup(host, *args, **kwargs):
        if not netguard._local(host):
            EGRESS.append(str(host))
        return lookup(host, *args, **kwargs)
    socket.socket.connect, socket.getaddrinfo = counted_connect, counted_lookup


def until(condition, limit, step=.2):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(step)
    return bool(condition())


# ====================================================================================== part 1: the real service

class Html(html.parser.HTMLParser):
    """A served page: its tags with attributes, and the text a reader sees (scripts and styles left out)."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.tags, self.parts, self.hidden = [], [], 0
        try:
            self.feed(text)
        except Exception:       # noqa: BLE001  (a page this parser cannot read has no tags)
            pass

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, {key: value or '' for key, value in attrs}))
        if tag in ('script', 'style'):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())

    @property
    def text(self):
        return ' '.join(self.parts)

    def of(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]

    def said(self):
        """Everything a reader or a screen reader gets: the text, and alt, title and aria-label values."""
        named = [attrs.get(key, '') for _, attrs in self.tags for key in ('alt', 'title', 'aria-label')]
        return ' '.join([self.text] + [value for value in named if value])

    def addresses(self):
        found = []
        for _, attrs in self.tags:
            for key in ('src', 'href', 'poster', 'action', 'data', 'srcset'):
                if attrs.get(key):
                    found += [part.split()[0] for part in attrs[key].split(',') if part.strip()] if key == 'srcset' else [attrs[key]]
        return found


class Service:
    """The real service of the PHC rig, asked as a phone, a desktop and its administrator would."""

    def __init__(self, phc):
        self.phc, self.o18m = phc, phc.o18m
        # The window's fixture tracks are in this library too, so the real window can hand one over (scenario E).
        for index, track in enumerate(o6_env.TRACKS):
            phc.ITEMS[track['id']] = {'id': track['id'], 'name': track['name'], 'seconds': 24, 'base': 500 + 40 * index,
                                      'slope': 20, 'genres': ['Ambient'], 'type': 'Audio'}
        self.rig = phc.Rig(audiomuse=None)
        self.port = self.rig.port
        self.base = 'http://127.0.0.1:%d' % self.port
        self.key = 'handoff-' + phc.SESSION

    def ask(self, method, path, body=None, token=None, headers=None, raw=None):
        """(status, headers, bytes). `body` is sent as JSON; `raw` as it is."""
        send = dict(headers or {})
        if token:
            send['Authorization'] = 'Bearer ' + token
        data = raw
        if body is not None:
            data, send['Content-Type'] = json.dumps(body).encode(), 'application/json'
        elif raw is None and method in ('POST', 'PUT'):
            data = b''
        if path.startswith('http'):
            parts = urllib.parse.urlsplit(path)
            path = parts.path + ('?' + parts.query if parts.query else '')
        try:
            return self.o18m.http_request(self.port, method, path, data, send)
        except OSError as error:
            return 0, {}, str(error).encode()

    def json(self, *args, **kwargs):
        status, headers, raw = self.ask(*args, **kwargs)
        try:
            answer = json.loads(raw.decode('utf-8'))
        except ValueError:
            answer = None
        return status, answer if isinstance(answer, dict) else {}

    def command(self, *args):
        """`mcp_service.py <args> --state STATE`: (exit status, stdout, stderr)."""
        try:
            result = subprocess.run([sys.executable, str(self.phc.SERVICE), *args, '--state', str(self.rig.service.state)],
                                    capture_output=True, text=True, timeout=30, env=self.rig.service.environment)
        except subprocess.TimeoutExpired:
            return 124, '', 'timed out'
        return result.returncode, result.stdout, result.stderr

    def tokens(self):
        _, out, _ = self.command('token', 'list')
        rows = []
        for line in out.splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
        return rows

    def live(self):
        return sorted(row.get('name') for row in self.tokens() if not row.get('revoked'))

    def pair(self, name='Probe desk'):
        return self.json('POST', '/desktop/pair', {'name': name})

    def claim(self, pairing):
        return self.json('POST', '/desktop/pair/claim', {'pairing': pairing})

    def state_files(self):
        found = b''
        for path in Path(self.rig.service.state).rglob('*'):
            if path.is_file():
                found += path.read_bytes()
        return found

    def close(self):
        self.rig.close()


def pairing_on_the_service(s):
    before = s.live()
    status, first = s.pair()
    code, pairing, expires = first.get('code'), first.get('pairing'), first.get('expires_in')
    readable = isinstance(code, str) and re.fullmatch(r'[A-Z0-9]{2,8}(-[A-Z0-9]{2,8}){0,3}', code) and 6 <= len(code.replace('-', '')) <= 12
    secret = isinstance(pairing, str) and re.fullmatch(r'[A-Za-z0-9_-]{22,200}', pairing) and pairing != code
    asked = status == 200 and bool(readable) and bool(secret)
    check('S1 POST /desktop/pair without a token answers a code to read, a pairing secret and when it expires',
          asked and isinstance(expires, (int, float)) and not isinstance(expires, bool) and 30 <= expires <= PAIR_EXPIRES_S,
          'HTTP %s %r' % (status, {key: (value if key != 'pairing' else '<%d chars>' % len(str(value))) for key, value in first.items()}))
    refused = [s.json('POST', '/desktop/pair', {'name': 'Probe desk'}, headers=headers)[0]
               for headers in ({'Origin': 'https://elsewhere.example'}, {'CF-Connecting-IP': '203.0.113.9'})]
    check('S2 pairing follows the service\'s reach rules: another origin and the public tunnel are refused (403)',
          asked and refused == [403, 403], 'HTTP %r' % refused)
    check('S3 asking issues nothing: the token list is as it was', asked and s.live() == before, 'before %r, now %r' % (before, s.live()))
    pending = s.claim(pairing) if asked else (0, {})
    wrong = [s.claim(code)[0] if asked else 0, s.claim('x' * 43)[0]]
    check('S4 the claim is pending until approved; the code or another secret claims nothing',
          asked and pending[0] == 200 and pending[1].get('state') == 'pending' and 'token' not in pending[1]
          and all(400 <= value < 500 for value in wrong), 'pending: HTTP %s %r; code and wrong secret: HTTP %r' % (pending[0], pending[1], wrong))
    listed = s.command('pair', 'list')
    check('S5 `pair list` names the pending pairing by its code and its desktop\'s name, without its secret',
          asked and listed[0] == 0 and code in listed[1] and 'Probe desk' in listed[1] and pairing not in listed[1] + listed[2],
          'exit %s: %s' % (listed[0], (listed[1] + listed[2])[-300:]))
    network = [s.json('POST', '/desktop/pair/approve', {'code': code}, token=token)[0] for token in (None, s.rig.desktop)]
    still_pending = s.claim(pairing) if asked else (0, {})
    check('S6 no request over the network approves a pairing (asked with no token and with a desktop token)',
          asked and not any(200 <= value < 300 for value in network) and still_pending[1].get('state') == 'pending',
          'HTTP %r; the claim then: %r' % (network, still_pending))
    bad = s.command('pair', 'approve', 'ZZZZ-0000')
    check('S7 approving a code nobody asked for fails in words and issues nothing',
          asked and bad[0] not in (0, 2) and len(re.findall(r'[A-Za-z]{3,}', bad[1] + bad[2])) >= 3 and s.live() == before,
          'exit %s: %s' % (bad[0], (bad[1] + bad[2])[-300:]))
    approved = s.command('pair', 'approve', code) if asked else (1, '', 'not asked')
    status, answer = s.claim(pairing) if asked else (0, {})
    token, session = answer.get('token'), answer.get('session')
    issued = (status == 200 and answer.get('state') == 'approved' and isinstance(token, str) and len(token) >= 22
              and isinstance(session, str) and bool(session))
    check('S8 `pair approve CODE` approves it, and the claim then answers a token and its session',
          approved[0] == 0 and issued, 'approve exit %s: %s; claim HTTP %s %r' % (
              approved[0], (approved[1] + approved[2])[-200:], status, {k: v for k, v in answer.items() if k != 'token'}))
    again = s.claim(pairing) if asked else (0, {})
    check('S9 the token is handed over once: a second claim gets none, and neither the approval\'s output nor the '
          'state directory holds it in clear',
          issued and 'token' not in again[1] and not 200 <= again[0] < 300 and token not in approved[1] + approved[2]
          and token.encode() not in s.state_files(), 'second claim HTTP %s %r' % (again[0], sorted(again[1])))
    record = next((row for row in s.tokens() if row.get('session') == session and not row.get('revoked')), {}) if issued else {}
    uses = [s.ask('GET', '/desktop/handoff', token=token)[0], s.json('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, token=token)[0],
            s.ask('GET', '/stream/%s/full.mp3' % s.key, token=token)[0]] if issued else []
    check('S10 it is a desktop token and nothing more: its own handoff answers, MCP and the streams refuse it (401)',
          issued and record.get('kind') == 'desktop' and uses == [200, 401, 401], 'record %r; HTTP %r' % (record, uses))
    second = s.pair()[1]
    s.command('pair', 'approve', str(second.get('code')))
    other = s.claim(str(second.get('pairing')))[1]
    named = s.pair('Probe desk')[1]
    s.command('pair', 'approve', str(named.get('code')), '--session', 'study')
    study = s.claim(str(named.get('pairing')))[1]
    check('S11 a second desktop of the same name gets a session of its own; `--session NAME` names it',
          issued and isinstance(other.get('session'), str) and other.get('session') not in (session, s.phc.SESSION, '')
          and study.get('session') == 'study', 'sessions %r, %r, %r' % (session, other.get('session'), study.get('session')))
    twice = s.command('pair', 'approve', code) if asked else (0, '', '')
    check('S12 a code approves once', asked and twice[0] not in (0, 2), 'second approval exit %s' % twice[0])
    others = [s.ask('DELETE', '/desktop/pair', token=value)[0] for value in (None, LISTENER_TOKEN)]
    held = s.ask('GET', '/desktop/handoff', token=token)[0] if issued else 0
    gone = s.ask('DELETE', '/desktop/pair', token=token)[0] if issued else 0
    refused = issued and until(lambda: s.ask('GET', '/desktop/handoff', token=token)[0] == 401, REVOKE_S)
    check('S13 DELETE /desktop/pair revokes the desktop\'s own token (refused within 5 s); no one else\'s request does',
          issued and others == [401, 401] and held == 200 and gone == 200 and refused
          and s.ask('GET', '/desktop/handoff', token=s.rig.desktop)[0] == 200,
          'without a token and with an unknown one: HTTP %r; own: HTTP %s; refused afterwards: %s' % (others, gone, refused))
    hostile = [s.ask('POST', '/desktop/pair', raw=b'not json', headers={'Content-Type': 'application/json'})[0],
               s.json('POST', '/desktop/pair', {'name': 'n' * 300})[0], s.json('POST', '/desktop/pair', {'name': 7})[0],
               s.ask('POST', '/desktop/pair', raw=b'{"name": "' + b'a' * 70000 + b'"}', headers={'Content-Type': 'application/json'})[0]]
    s.pair('Desk \x1b[31mred\x07')
    shown = s.command('pair', 'list')
    check('S14 a request that is not a pairing is refused (4xx), and a name cannot put control characters in `pair list`',
          asked and all(400 <= value < 500 for value in hostile) and shown[0] == 0 and not re.search(r'[\x00-\x08\x0b-\x1f\x7f]', shown[1]),
          'HTTP %r; list exit %s' % (hostile, shown[0]))
    for _ in range(60):
        s.pair('Flood')
    flooded = s.command('pair', 'list')
    rows = [line for line in flooded[1].splitlines() if line.strip()]
    check('S15 pending pairings are bounded (at most 16 after 60 requests) and the service keeps answering',
          asked and flooded[0] == 0 and 1 <= len(rows) <= PENDING_MAX and s.ask('GET', '/healthz')[0] == 200,
          'list exit %s, %d rows' % (flooded[0], len(rows)))
    log = s.rig.service.output()
    secrets = [value for value in (token, other.get('token'), study.get('token'), pairing, second.get('pairing')) if isinstance(value, str)]
    check('S16 the service log carries no issued token and no pairing secret',
          issued and len(secrets) >= 4 and not any(value in log for value in secrets), '%d secrets looked for' % len(secrets))


def fetch_page(s, address):
    status, headers, raw = s.ask('GET', address) if address else (0, {}, b'')
    return status, headers, raw.decode('utf-8', 'replace')


def the_page(s):
    phc = s.phc
    body = phc.body(seed=phc.SEED_LONG, generation='audiomuse')
    status, answer = s.json('POST', '/desktop/handoff', body, token=s.rig.desktop)
    links = answer.get('links') if isinstance(answer.get('links'), dict) else {}
    listener = s.rig.follow(links['full']) if links.get('full') else None
    playing = listener is not None and until(lambda: listener.first is not None, 12)
    check('W0 a handoff starts on the real service and its bare MP3 link plays (probe premise)',
          status == 200 and playing and listener.status == 200, 'HTTP %s %r' % (status, sorted(answer)))
    token = (urllib.parse.parse_qs(urllib.parse.urlsplit(links.get('full', '')).query).get('token') or [''])[0]
    page = answer.get('page')
    parts = urllib.parse.urlsplit(page) if isinstance(page, str) else None
    under = '/stream/%s/' % s.key
    ok = (parts is not None and '%s://%s' % (parts.scheme, parts.netloc) == s.base and parts.path.startswith(under)
          and not parts.path.endswith('.mp3') and (urllib.parse.parse_qs(parts.query).get('token') or [''])[0] == token and bool(token))
    check('W1 the handoff answers with `page`: an address under the station\'s own stream path, with its listener token',
          ok, 'page %r' % (page if not token else str(page).replace(token, '<token>'),))
    page = page if ok else None
    status, headers, text = fetch_page(s, page)
    doc = Html(text)
    kind = headers.get('content-type', '').lower()
    policy = headers.get('content-security-policy', '')
    foreign = [word for word in policy.replace(';', ' ').split()
               if word in ('*', 'http:', 'https:') or (re.search(r'//|\.[a-z]', word) and s.base.split('//')[1] not in word)]
    check('W2 the page is served as HTML to the listener token, never stored, and sends no referrer',
          status == 200 and kind.startswith('text/html') and 'utf-8' in kind and 'no-store' in headers.get('cache-control', '')
          and 'no-referrer' in headers.get('referrer-policy', '') and headers.get('x-content-type-options') == 'nosniff',
          'HTTP %s %r' % (status, {key: headers.get(key) for key in ('content-type', 'cache-control', 'referrer-policy', 'x-content-type-options')}))
    check('W3 its Content-Security-Policy keeps it to the service\'s own origin', status == 200 and 'default-src' in policy and not foreign,
          'policy %r' % policy[:200])
    state_address = urllib.parse.urljoin(page, 'state.json') + '?' + urllib.parse.urlencode({'token': token}) if page else None
    desk = s.json('GET', '/desktop/handoff', token=s.rig.desktop)[1].get('status') or {}
    status_s, state = s.json('GET', state_address) if state_address else (0, {})
    desk2 = s.json('GET', '/desktop/handoff', token=s.rig.desktop)[1].get('status') or {}
    titles = {desk.get('title'), desk2.get('title')} - {None}
    check('W4 state.json beside the page tells the listener token the station, the track, who listens and whether it plays',
          status_s == 200 and state.get('title') in titles and state.get('station') == desk.get('station')
          and state.get('listeners') == 1 and state.get('playing') is True and 'room' in state,
          'HTTP %s %r; the desktop reads %r' % (status_s, state, {key: desk.get(key) for key in ('station', 'title', 'listeners')}))
    said = doc.said()
    check('W5 the page names the station and the track now playing, for a phone (a viewport)',
          status == 200 and str(desk.get('station') or '\0') in said and any(title in said for title in titles)
          and any('width=device-width' in attrs.get('content', '') for attrs in doc.of('meta') if attrs.get('name') == 'viewport'),
          'said: %r' % said[:300])
    sources = [urllib.parse.urljoin(page, attrs['src']) for tag in ('audio', 'source') for attrs in doc.of(tag) if attrs.get('src')] if page else []
    variants = {match for address in sources + ([urllib.parse.urljoin(page, a) for a in doc.addresses()] if page else []) + re.findall(
        r'[\w./-]*(?:full|music)\.mp3', text) for match in re.findall(r'(full|music)\.mp3', address)}
    plays = bool(doc.of('audio')) and any(re.search(re.escape(under) + r'(full|music)\.mp3\?', address) and token in address for address in sources)
    start = any('controls' in attrs for attrs in doc.of('audio')) or any(
        re.search(r'(?i)play|listen|start', attrs.get('aria-label', '') + attrs.get('title', '') + attrs.get('value', '')) for attrs in doc.of('button') + doc.of('input')) \
        or bool(re.search(r'(?i)<button[^>]*>[^<]*(play|listen|start)', text))
    check('W6 it plays the station in the page: an audio element on the full or music stream, with a control to start it',
          status == 200 and plays and start, 'audio sources %r; a control: %s' % ([a.replace(token, '<token>') for a in sources][:3], start))
    check('W7 it offers both streams in words: "Music only" and with the presenter',
          status == 200 and variants == {'full', 'music'} and re.search(r'(?i)music only', said) and re.search(r'(?i)presenter', said),
          'variants named %r; said %r' % (sorted(variants), said[:200]))
    count = lambda words, n: bool(re.search(r'(?i)\b%d\s+(listening|listeners?|people|phones?|devices?)|listen\w*\W{0,4}%d\b' % (n, n), words))
    check('W8 it says how many listen (1 with one phone)', status == 200 and count(said, 1), 'said: %r' % said[:300])
    second = s.rig.follow(links['music']) if links.get('music') else None
    two = bool(state_address) and until(lambda: s.json('GET', state_address)[1].get('listeners') == 2, COUNT_S)
    said_two = Html(fetch_page(s, page)[2]).said() if page else ''
    check('W9 a second phone on the same link is counted: state.json reads 2 within 3 s and the page then says 2',
          second is not None and two and count(said_two, 2), 'state: %s; said %r' % (two, said_two[:200]))
    everything = text + json.dumps(state)
    outside = [address for address in doc.addresses() + re.findall(r'https?://[^\s"\'<>)]+', text)
               if urllib.parse.urlsplit(urllib.parse.urljoin(page or s.base, address)).scheme in ('http', 'https')
               and urllib.parse.urlsplit(urllib.parse.urljoin(page or s.base, address)).netloc != s.base.split('//')[1]]
    beyond = [address for address in doc.addresses()
              if urllib.parse.urlsplit(urllib.parse.urljoin(page or s.base, address)).scheme in ('http', 'https')
              and not urllib.parse.urlsplit(urllib.parse.urljoin(page or s.base, address)).path.startswith(under)]
    check('W10 everything the page loads is the service\'s own, under the station\'s stream path: no other origin, no other route',
          status == 200 and not outside and not beyond, 'other origins %r; other routes %r' % (outside[:3], beyond[:3]))
    private = [name for name, value in (('the desktop token', s.rig.desktop), ('the library\'s token', s.o18m.JELLYFIN_SECRET),
                                        ('the library\'s address', s.rig.library.url), ('the service\'s directory', str(s.rig.dir)),
                                        ('a home directory', os.environ.get('HOME', '\0')), ('a library request', 'MediaBrowser'))
               if value and value in everything]
    visible_token = bool(token) and token in said
    check('W11 the page and its state carry nothing private, and the listener token only where a request needs it',
          status == 200 and status_s == 200 and not private and not visible_token, 'found %r; token in the visible text: %s' % (private, visible_token))
    images = [urllib.parse.urljoin(page, attrs['src']) for attrs in doc.of('img') if attrs.get('src')] if page else []
    fetched = [s.ask('GET', address)[0] for address in images if not address.startswith('data:')]
    check('W12 handed over without a room, the page still works and shows no broken picture',
          status == 200 and all(value == 200 for value in fetched), 'pictures %r' % fetched)
    # what a token may do: nothing that it could not before
    candidate = page or '%s%s?token=%s' % (s.base, under, token)
    bare = candidate.split('?')[0]
    other = s.rig.service.cli('add', 'ph-elsewhere', '--listener', '--station', 'another-station').stdout
    try:
        elsewhere = json.loads(other.strip().splitlines()[-1])['token']
    except (ValueError, IndexError, KeyError):
        elsewhere = ''
    refusals = {'no token': s.ask('GET', bare)[0], 'an unknown token': s.ask('GET', bare + '?token=' + 'x' * 43)[0],
                'the desktop token in the header': s.ask('GET', bare, token=s.rig.desktop)[0],
                'the desktop token in the address': s.ask('GET', bare + '?token=' + s.rig.desktop)[0]}
    check('W13 the page is refused (401) without a listener token: none, an unknown one, the desktop token (guard)',
          all(value == 401 for value in refusals.values()), refusals)
    check('W14 a listener token for another station is refused (403) on this station\'s page',
          bool(elsewhere) and s.ask('GET', bare + '?token=' + elsewhere)[0] == 403 and status == 200,
          'HTTP %s' % s.ask('GET', bare + '?token=' + elsewhere)[0])
    title = (s.json('GET', '/desktop/handoff', token=s.rig.desktop)[1].get('status') or {}).get('title')
    reach = [s.ask('GET', '/desktop/handoff', token=token)[0], s.ask('POST', '/desktop/handoff/next', token=token)[0],
             s.ask('DELETE', '/desktop/handoff', token=token)[0], s.json('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, token=token)[0],
             s.ask('DELETE', '/desktop/pair', token=token)[0]]
    writes = [s.ask(method, address)[0] for method in ('POST', 'PUT', 'DELETE')
              for address in (candidate, urllib.parse.urljoin(candidate, 'state.json') + '?token=' + token,
                              urllib.parse.urljoin(candidate, 'next') + '?token=' + token)]
    time.sleep(1.)
    after = s.json('GET', '/desktop/handoff', token=s.rig.desktop)[1]
    check('W15 the listener token gained nothing: the desktop routes and MCP refuse it (401), and it can write, skip or stop '
          'nothing under the stream path (guard)',
          bool(token) and reach == [401] * 5 and not any(200 <= value < 300 for value in writes) and after.get('available') is True
          and (after.get('status') or {}).get('title') == title, 'desktop routes HTTP %r; writes HTTP %r; on air %r' % (reach, writes, after.get('available')))
    # a name cannot become markup
    hostile = phc.body(seed=phc.SEED_LONG, generation='audiomuse')
    hostile['station']['name'] = HOSTILE
    status_h, answer_h = s.json('POST', '/desktop/handoff', hostile, token=s.rig.desktop)
    text_h = fetch_page(s, answer_h.get('page'))[2] if isinstance(answer_h.get('page'), str) else ''
    check('W16 a station name cannot become markup on the page: it is refused, or shown escaped',
          status_h == 400 or (status_h == 200 and bool(text_h) and '<script>alert(1)' not in text_h
                              and str(answer_h.get('name') or '\0') in Html(text_h).said()),
          'HTTP %s; page %d bytes' % (status_h, len(text_h)))
    old = until(lambda: s.ask('GET', candidate)[0] == 401, REVOKE_S)
    check('W17 the earlier handoff\'s page is refused (401) within 5 s of the next handoff (guard)', status_h in (200, 400) and (old or status_h == 400),
          'HTTP %s' % s.ask('GET', candidate)[0])
    latest = answer_h.get('page') if isinstance(answer_h.get('page'), str) else None
    s.ask('DELETE', '/desktop/handoff', token=s.rig.desktop)
    ended = bool(latest) and until(lambda: s.ask('GET', latest)[0] == 401 and s.ask(
        'GET', urllib.parse.urljoin(latest, 'state.json') + '?' + urllib.parse.urlsplit(latest).query)[0] == 401, REVOKE_S)
    check('W18 after the desktop stops the handoff, its page and state are refused (401) within 5 s', ended, 'a page to ask: %s' % bool(latest))
    for item in (listener, second):
        if item is not None:
            item.stop()


# ====================================================================================== part 2: the window, a fake service

class FakeService:
    """The plan's desktop routes: pairing (POST /desktop/pair, POST /desktop/pair/claim, DELETE /desktop/pair) and the
    handoff routes of PHC, whose answer now carries `page`. `approved` is set by the probe, as the administrator
    would approve; `refuse` makes every authorised route answer 401 (a token revoked on the service)."""

    def __init__(self):
        owner = self
        self.requests, self.lock = [], threading.Lock()
        self.asked = self.approved = self.claimed = self.refuse = self.unpaired = False
        self.state = None

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                headers = {key.lower(): value for key, value in self.headers.items()}
                with owner.lock:
                    owner.requests.append({'method': self.command, 'path': self.path, 'raw': raw, 'at': time.monotonic(), 'headers': headers})
                    status, body = owner.route(self.command, self.path.split('?', 1)[0], raw, headers)
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_PUT = answer

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.page = '%s/stream/handoff-probe/?token=%s' % (self.base, LISTENER_TOKEN)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, method, path, raw, headers):
        try:
            body = json.loads(raw or b'{}')
        except ValueError:
            body = {}
        if path == '/desktop/pair' and method == 'POST':
            self.asked, self.approved, self.claimed = True, False, False
            return 200, {'code': CODE, 'pairing': PAIRING, 'expires_in': 600}
        if path == '/desktop/pair/claim' and method == 'POST':
            if not self.asked or body.get('pairing') != PAIRING or self.claimed:
                return 404, {'error': 'no such pairing is waiting'}
            if not self.approved:
                return 200, {'state': 'pending'}
            self.claimed = True
            return 200, {'state': 'approved', 'token': PAIRED_TOKEN, 'session': 'probe'}
        if not path.startswith('/desktop/'):
            return 404, {'error': 'not found'}
        if self.refuse or headers.get('authorization') != 'Bearer ' + PAIRED_TOKEN:
            return 401, {'error': 'a valid desktop token is required'}
        if path == '/desktop/pair' and method == 'DELETE':
            self.unpaired = True
            return 200, {'revoked': True}
        if path == '/desktop/handoff' and method == 'POST':
            name = ((body.get('station') or {}) if isinstance(body.get('station'), dict) else {}).get('name') or 'Station'
            self.state = {'station': 'handoff-probe', 'available': True,
                          'status': {'playing': True, 'station': name, 'title': 'Seabird hymn', 'artist': 'Fixture Ensemble',
                                     'item': 'track-2', 'position': 30.0, 'listeners': 1, 'now': 'track', 'same_programme': True, 'problems': []}}
            links = {variant: '%s/stream/handoff-probe/%s.mp3?token=%s' % (self.base, variant, LISTENER_TOKEN) for variant in ('full', 'music')}
            return 200, {'station': 'handoff-probe', 'name': name, 'links': links, 'page': self.page, 'skipped': [],
                         'starts': {'item': 'phone-item-1', 'position': 0}, 'same_programme': True}
        if path == '/desktop/handoff' and method == 'GET':
            return 200, self.state or {'station': 'handoff-probe', 'available': False, 'reason': 'no station has been handed to the phone'}
        if path == '/desktop/handoff/next' and method == 'POST':
            return 200, {'station': 'handoff-probe', 'done': 'next', 'status': (self.state or {}).get('status')}
        if path == '/desktop/handoff' and method == 'DELETE':
            self.state = {'station': 'handoff-probe', 'available': False, 'reason': 'stopped from the desktop'}
            return 200, {'station': 'handoff-probe', 'stopped': True}
        return 404, {'error': 'not found'}

    def of(self, method, path, since=0):
        with self.lock:
            return [r for r in self.requests[since:] if r['method'] == method and r['path'].split('?', 1)[0] == path]

    def count(self):
        with self.lock:
            return len(self.requests)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class FakeKdeConnect:
    """A recording `kdeconnect-cli` first on PATH. It lists `devices`, and a share exits with `status`. Every
    invocation's arguments are kept; nothing else of KDE Connect exists in this environment."""

    def __init__(self, folder):
        self.folder = Path(folder) / 'ph-kdeconnect'
        self.folder.mkdir(parents=True, exist_ok=True)
        self.calls, self.devices_file, self.status_file = self.folder / 'calls', self.folder / 'devices', self.folder / 'status'
        script = self.folder / 'kdeconnect-cli'
        script.write_text('#!%s\nimport json, sys\nfolder = %r\nargs = sys.argv[1:]\n'
                          'open(folder + "/calls", "a").write(json.dumps(args) + "\\n")\n'
                          'if any(a.startswith("--share") for a in args):\n'
                          '    code = int(open(folder + "/status").read() or 0)\n'
                          '    print("Shared" if not code else "error: device not reachable", file=sys.stdout if not code else sys.stderr)\n'
                          '    sys.exit(code)\n'
                          'if any(a in ("--list-available", "-a", "--list-devices", "-l") for a in args):\n'
                          '    sys.stdout.write(open(folder + "/devices").read())\n'
                          '    sys.exit(0)\n'
                          'sys.exit(1)\n' % (sys.executable, str(self.folder)))
        script.chmod(0o755)
        os.environ['PATH'] = str(self.folder) + os.pathsep + os.environ.get('PATH', '')
        self.set(devices=False)

    def set(self, devices=True, status=0):
        self.devices_file.write_text('%s %s\n' % (PHONE_ID, PHONE_NAME) if devices else '')
        self.status_file.write_text(str(status))

    def all(self, since=0):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines() if line.strip()][since:]

    def shares(self, since=0):
        return [args for args in self.all(since) if any(a.startswith('--share') for a in args)]


def roots(env):
    found = list(env.app.get_windows())
    for window in list(found):
        dialog = getattr(window, 'get_visible_dialog', lambda: None)()
        if dialog is not None:
            found.append(dialog)
    return found


def mapped(env):
    for root in roots(env):
        for widget in env.widgets(root):
            if widget.get_mapped():
                yield widget


GETTERS = ('get_label', 'get_text', 'get_title', 'get_subtitle', 'get_description', 'get_uri', 'get_heading', 'get_body')


def strings(widget, getters=GETTERS):
    for getter in getters:
        try:
            value = getattr(widget, getter, lambda: None)()
        except TypeError:
            continue
        if isinstance(value, str) and value.strip():
            yield value.strip()


def texts(env, tooltips=False):
    found = set()
    for widget in mapped(env):
        found.update(strings(widget, GETTERS + (('get_tooltip_text', 'get_placeholder_text') if tooltips else ())))
    return found


def words(text):
    return len(re.findall(r'[A-Za-z]{3,}', text or '')) >= 3


def new_sentences(env, before, *patterns):
    return [t for t in texts(env) - before if words(t) and all(re.search(p, t) for p in patterns)]


def command_line_text(env):
    """Mapped texts and tooltips that read as command-line text; addresses (links) are not."""
    return sorted(t for t in texts(env, tooltips=True) if '://' not in t.split()[0] and CLI_TEXT.search(' '.join(
        word for word in t.split() if '://' not in word)))


def ancestor(env, widget, kind):
    node = widget
    while node is not None and not isinstance(node, kind):
        node = node.get_parent()
    return node


def about(env, widget):
    """What a control is about: its own label and tooltip, and the title and subtitle of the row it sits in."""
    parts = list(strings(widget, ('get_label', 'get_tooltip_text', 'get_title', 'get_placeholder_text')))
    if isinstance(widget, env.Gtk.Button) and widget.get_label() is None:
        parts += [w.get_text() for w in env.widgets(widget) if isinstance(w, env.Gtk.Label) and w.get_text()]
    row = ancestor(env, widget, env.Adw.PreferencesRow)
    if row is not None and row is not widget:
        parts += list(strings(row, ('get_title', 'get_subtitle')))
    return ' \n '.join(parts)


def control(env, pattern, without=None, kinds=None):
    """A mapped, sensitive button whose label, tooltip or row matches `pattern` (and not `without`)."""
    for widget in mapped(env):
        if not isinstance(widget, kinds or env.Gtk.Button) or not widget.get_sensitive():
            continue
        text = about(env, widget)
        if re.search(pattern, text) and not (without and re.search(without, text)):
            return widget
    return None


def phone_button(env):
    """The phone action on Now: a mapped button whose label or tooltip is "Continue on phone" or "Set up phone"."""
    for widget in mapped(env):
        if isinstance(widget, env.Gtk.Button) and ancestor(env, widget, env.Adw.Dialog) is None:
            own = [t.rstrip('…. ') for t in strings(widget, ('get_label', 'get_tooltip_text'))]
            if LABEL in own or SETUP in own:
                return widget
    return None


def setup_button(env):
    return control(env, r'(?i)^\s*%s\W*$|(^|\n)\s*%s\W*(\n|$)' % (SETUP, SETUP))


def wait(env, condition, limit, step=.15):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if condition():
            return True
        env.pump(step)
    return bool(condition())


def dismiss(env, window):
    for _ in range(4):
        dialog = window.get_visible_dialog()
        if dialog is None:
            break
        dialog.force_close()
        env.pump(.5)


def music(env):
    return (env.controller.snapshot().get('layers') or {}).get('music') or {}


def play_library(env, window):
    env.service.execute('online', {'service': 'jellyfin', 'item': copy.deepcopy(o6_env.TRACKS[0])})
    env.settle(1.5)
    window.show_now()
    env.pump(1.)
    return music(env).get('status') == 'Playing'


def screenshot(env, window, name):
    try:
        env.shot(window, name)
    except Exception:       # noqa: BLE001  (evidence only)
        pass


def preferences(env, window):
    """Preferences on its phone page (the page whose title names the phone or devices), or None."""
    dialog = window.get_visible_dialog()
    if not isinstance(dialog, env.Adw.PreferencesDialog):
        dismiss(env, window)
        window.open_preferences()
        env.pump(1.)
        dialog = window.get_visible_dialog()
    if not isinstance(dialog, env.Adw.PreferencesDialog):
        return None
    page = next((w for w in env.widgets(dialog) if isinstance(w, env.Adw.PreferencesPage)
                 and re.search(r'(?i)phone|device', w.get_title() or '')), None)
    if page is not None:
        dialog.set_visible_page(page)
        env.pump(.8)
    return dialog


def on_phone_page(env, window):
    dialog = window.get_visible_dialog()
    page = dialog.get_visible_page() if isinstance(dialog, env.Adw.PreferencesDialog) else None
    return page is not None and bool(re.search(r'(?i)phone|device', page.get_title() or ''))


PAIR, NOT_PAIR = r'(?i)\bpair\b', r'(?i)paired phone|unpair|kde connect'
UNPAIR = r'(?i)\bunpair\b'


def address_entry(env):
    """The service address field: a mapped editable whose title, placeholder or row mentions "address"."""
    for kind in (env.Adw.EntryRow, env.Gtk.Entry, env.Gtk.Editable):
        for widget in mapped(env):
            if isinstance(widget, kind) and re.search(r'(?i)address', about(env, widget)):
                return widget
    return None


def press_handoff(env, window, service):
    """Press the phone action while library music plays; the request it sent, if any."""
    found = phone_button(env)
    count = service.count()
    if found is None or not found.get_sensitive():
        return None
    found.emit('clicked')
    wait(env, lambda: service.of('POST', '/desktop/handoff', count), SHOW_S)
    sent = service.of('POST', '/desktop/handoff', count)
    return sent[0] if sent else None


def scenario_unpaired(env, window, kde):
    playing = play_library(env, window)
    config = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room' / 'desktop-link.json'
    check('U0 library music plays and this desktop is not paired (probe premise)', playing and not config.exists(), music(env))
    found = phone_button(env)
    check('U1 the phone action is there while music plays, paired or not', found is not None and found.get_sensitive(), '')
    before = texts(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
    wait(env, lambda: setup_button(env) is not None or on_phone_page(env, window), SHOW_S)
    env.pump(1.)
    offered = setup_button(env) is not None or on_phone_page(env, window) or SETUP in [
        t.rstrip('…. ') for t in strings(found, ('get_label', 'get_tooltip_text'))] if found is not None else False
    check('U2 not paired, the phone action says "Set up phone"', offered, sorted(texts(env) - before)[:4])
    shown = command_line_text(env)
    check('U3 it shows no command-line text: no option, file name, path or command', found is not None and not shown, shown[:3])
    screenshot(env, window, 'ph-unpaired')
    button = setup_button(env)
    if button is not None and not on_phone_page(env, window):
        button.emit('clicked')
        wait(env, lambda: on_phone_page(env, window), SHOW_S)
    env.pump(.8)
    check('U4 "Set up phone" opens Preferences on the phone page, where pairing is', on_phone_page(env, window) and control(env, PAIR, NOT_PAIR) is not None,
          'on the phone page: %s; a Pair control: %s' % (on_phone_page(env, window), control(env, PAIR, NOT_PAIR) is not None))
    dismiss(env, window)
    # public radio needs no service: it goes, paired or not
    env.start_station_room()
    window.show_now()
    env.pump(1.5)
    found = phone_button(env)
    before = texts(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
        wait(env, lambda: any('://' in t for t in texts(env) - before), SHOW_S)
    links = [t for t in texts(env) - before if '://' in t]
    check('U5 public radio still goes to the phone by its own address while this desktop is not paired (guard)',
          bool(links) and all('somafm' in t and 'token' not in t for t in links), links[:2])
    dismiss(env, window)


def scenario_groups(env, window):
    dialog = preferences(env, window)
    groups = [w for w in mapped(env) if isinstance(w, env.Adw.PreferencesGroup)] if dialog is not None else []
    remote = next((g for g in groups if (g.get_title() or '').strip() == 'Control rooms from your phone'), None)
    commands = remote is not None and any(re.search(r'(?i)room commands', ' '.join(strings(w, ('get_title', 'get_label'))))
                                          for w in env.widgets(remote))
    check('K1 the KDE Connect room commands sit under "Control rooms from your phone"', commands,
          'groups %r' % [g.get_title() for g in groups])
    pair = control(env, PAIR, NOT_PAIR)
    group = ancestor(env, pair, env.Adw.PreferencesGroup) if pair is not None else None
    check('K2 pairing for playing on the phone is a group of its own, apart from the room commands',
          group is not None and remote is not None and group is not remote and bool((group.get_title() or '').strip())
          and not re.search(r'(?i)control rooms|kde connect', group.get_title() or ''),
          'pairing group %r' % (group.get_title() if group is not None else None))
    screenshot(env, window, 'ph-preferences-phone')


def scenario_pair(env, window, service, kde):
    dialog = preferences(env, window)
    entry, pair = address_entry(env), control(env, PAIR, NOT_PAIR)
    check('P0 Preferences has a field for the service\'s address and a Pair control', entry is not None and pair is not None,
          'address field: %s; Pair: %s' % (entry is not None, pair is not None))
    # an address the token could not safely travel to is refused before anything is sent
    before, left = texts(env), len(EGRESS)
    if entry is not None and pair is not None:
        entry.set_text('http://192.0.2.10:8765')
        env.pump(.3)
        pair = control(env, PAIR, NOT_PAIR) or pair
        pair.emit('clicked')
        wait(env, lambda: new_sentences(env, before, r'(?i)https|secure|encrypt'), SHOW_S)
    check('P1 an http address that is not this machine is refused in words (https is needed), and nothing is sent to it',
          entry is not None and bool(new_sentences(env, before, r'(?i)https|secure|encrypt')) and len(EGRESS) == left and not command_line_text(env),
          'said %r; attempts to leave %r' % (sorted(texts(env) - before)[:3], EGRESS[left:]))
    before, count = texts(env), service.count()
    entry, pair = address_entry(env), control(env, PAIR, NOT_PAIR)
    if entry is not None and pair is not None:
        entry.set_text(service.base)
        env.pump(.3)
        pair = control(env, PAIR, NOT_PAIR) or pair
        pair.emit('clicked')
    wait(env, lambda: service.of('POST', '/desktop/pair', count), SHOW_S)
    asked = service.of('POST', '/desktop/pair', count)
    try:
        body = json.loads(asked[0]['raw']) if asked else {}
    except ValueError:
        body = {}
    check('P2 Pair asks the service at that address for a pairing, once, with this desktop\'s name and no token',
          len(asked) == 1 and isinstance(body.get('name'), str) and bool(body['name'].strip()) and 'authorization' not in asked[0]['headers']
          and '?' not in asked[0]['path'], '%d requests; body %r' % (len(asked), body))
    shown = wait(env, lambda: any(CODE in t for t in texts(env)), SHOW_S)
    told = new_sentences(env, before, r'(?i)approve|confirm|allow', r'(?i)service|listening room')
    check('P3 the code is shown, with words that say to approve it on the service', shown and bool(told), sorted(texts(env) - before)[:4])
    screenshot(env, window, 'ph-pairing-code')
    start = time.monotonic()
    env.pump(6.)
    claims = service.of('POST', '/desktop/pair/claim', count)
    window_claims = [r for r in claims if r['at'] >= start]
    sent_secret = all(PAIRING in r['raw'].decode('utf-8', 'replace') and PAIRING not in r['path'] for r in claims)
    check('P4 while it waits it asks for the claim with the pairing secret in the body, at least every 5 s and at most twice a second',
          bool(claims) and sent_secret and 1 <= len(window_claims) <= 6 * POLL_MAX_HZ + 1, '%d claims in 6 s' % len(window_claims))
    visible = ' '.join(texts(env, tooltips=True))
    check('P5 the pairing secret is never shown, and the wait shows no command-line text', bool(claims) and PAIRING not in visible and not command_line_text(env),
          command_line_text(env)[:3])
    before = texts(env)
    service.approved = True
    wait(env, lambda: service.claimed, POLL_GAP_S + 1)
    said = wait(env, lambda: new_sentences(env, before, r'(?i)paired|connected|ready'), APPROVED_S)
    check('P6 once approved on the service, Preferences says this desktop is paired', service.claimed and said, sorted(texts(env) - before)[:4])
    screenshot(env, window, 'ph-paired')
    import desktop_link
    try:
        where, token_file = desktop_link.configured()
        held = Path(token_file).read_text().strip()
        mode = stat.S_IMODE(Path(token_file).stat().st_mode)
    except (Exception, SystemExit) as error:       # noqa: BLE001  (link_protocol.ConfigError is a SystemExit)
        where, token_file, held, mode = None, None, repr(error), None
    check('P7 the desktop link is set up without a file edited by hand: desktop_link.configured() names this service and a token '
          'file that holds the issued token', service.claimed and (where or '').rstrip('/') == service.base and held == PAIRED_TOKEN,
          'service %r; token file holds the token: %s' % (where, held == PAIRED_TOKEN))
    exposed = []
    for path in Path(env.folder).rglob('*'):
        try:
            if path.is_file() and PAIRED_TOKEN.encode() in path.read_bytes() and stat.S_IMODE(path.stat().st_mode) & 0o077:
                exposed.append(str(path.relative_to(env.folder)))
        except OSError:
            pass
    config = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room' / 'desktop-link.json'
    check('P8 the token is kept only in files of mode 0600, not in desktop-link.json, and is never shown',
          service.claimed and held == PAIRED_TOKEN and mode is not None and not mode & 0o077 and not exposed
          and PAIRED_TOKEN not in (config.read_text() if config.exists() else '') and PAIRED_TOKEN not in ' '.join(texts(env, tooltips=True)),
          'token file mode %s; readable by others: %r' % (oct(mode) if mode is not None else None, exposed))
    count = service.count()
    env.pump(4.)
    check('P9 once paired it stops asking for the claim', service.claimed and not service.of('POST', '/desktop/pair/claim', count),
          '%d more claims' % len(service.of('POST', '/desktop/pair/claim', count)))
    dismiss(env, window)


def scenario_share(env, window, service, kde):
    # no paired phone: the page link and its QR code, with words
    kde.set(devices=False)
    play_library(env, window)
    before, calls = texts(env), len(kde.all())
    sent = press_handoff(env, window, service)
    check('H1 paired, "Continue on phone" hands the music over with the issued token in the request\'s header',
          sent is not None and sent['headers'].get('authorization') == 'Bearer ' + PAIRED_TOKEN and PAIRED_TOKEN not in sent['path'], '')
    shown = wait(env, lambda: any(service.page in t for t in texts(env)), SHOW_S)
    check('H2 the link shown is the page the service answered, not a bare MP3', shown and not any('.mp3' in t for t in texts(env) - before),
          [t for t in texts(env) - before if '://' in t][:3])
    wait(env, lambda: new_sentences(env, before, r'(?i)pair|kde connect'), SHOW_S)       # the reason follows the look for a phone
    why = new_sentences(env, before, r'(?i)pair|kde connect')
    check('H3 with no paired phone it falls back to the link and its QR code, and says why', shown and bool(why) and not kde.shares(calls),
          sorted(t for t in texts(env) - before if '://' not in t)[:4])
    screenshot(env, window, 'ph-fallback')
    dismiss(env, window)
    # one paired phone: the link goes to it
    kde.set(devices=True)
    play_library(env, window)
    before, calls = texts(env), len(kde.all())
    sent = press_handoff(env, window, service)
    wait(env, lambda: kde.shares(calls), SHOW_S)
    env.pump(1.)
    shares = kde.shares(calls)
    to_phone = len(shares) == 1 and (service.page in shares[0] or '--share=' + service.page in shares[0]) and (
        PHONE_ID in shares[0] or PHONE_NAME in shares[0] or any(a.endswith('=' + PHONE_ID) for a in shares[0]))
    check('H4 with a paired phone, the page link is shared to it with kdeconnect-cli --share, once',
          sent is not None and to_phone, 'shares %r' % [[a.replace(LISTENER_TOKEN, '<token>') for a in args] for args in shares])
    told = wait(env, lambda: new_sentences(env, before, re.escape(PHONE_NAME)), SHOW_S)
    check('H5 the window says the link was sent, naming the phone', to_phone and told, sorted(t for t in texts(env) - before if '://' not in t)[:4])
    screenshot(env, window, 'ph-shared')
    dismiss(env, window)
    # the share fails
    kde.set(devices=True, status=1)
    play_library(env, window)
    before, calls = texts(env), len(kde.all())
    sent = press_handoff(env, window, service)
    wait(env, lambda: kde.shares(calls), SHOW_S)
    shown = wait(env, lambda: any(service.page in t for t in texts(env)), SHOW_S)
    said_so = r'(?i)could ?n[o\'’]t|did ?n[o\'’]t|not |fail|unreachable|instead'
    wait(env, lambda: new_sentences(env, before, said_so), SHOW_S)        # the words follow the failed share
    failed = new_sentences(env, before, said_so)
    check('H6 when the share fails, the link and its QR code are shown instead, and the window says the phone was not reached',
          sent is not None and bool(kde.shares(calls)) and shown and bool(failed) and not command_line_text(env),
          'tried: %s; link shown: %s; said %r' % (bool(kde.shares(calls)), shown, sorted(t for t in texts(env) - before if '://' not in t)[:4]))
    dismiss(env, window)
    # public radio goes the same way, and the service hears nothing of it
    kde.set(devices=True)
    env.start_station_room()
    window.show_now()
    env.pump(1.5)
    count, calls = service.count(), len(kde.all())
    found = phone_button(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
        wait(env, lambda: kde.shares(calls), SHOW_S)
    env.pump(1.)
    shares = kde.shares(calls)
    told = b' '.join(r['raw'] + r['path'].encode() for r in service.requests[count:]).lower()
    check('H7 public radio\'s own address is shared to the paired phone too, and the service is told nothing about the radio',
          len(shares) == 1 and any('somafm' in a for a in shares[0]) and not any('token' in a or '/stream/' in a for a in shares[0])
          and b'somafm' not in told and b'groove' not in told, 'shares %r' % shares)
    dismiss(env, window)
    used = [args for args in kde.all() if not any(a.startswith('--share') or a in ('--list-available', '-a', '--id-name-only', '--list-devices', '-l')
                                                  for a in args)]
    pairing = [args for args in kde.all() if any(re.match(r'--(pair|unpair|ring|send-sms|lock|ping)', a) for a in args)]
    check('H8 KDE Connect is only asked which phones are available and to share: nothing pairs, rings or changes a phone',
          bool(kde.all()) and not used and not pairing, 'other invocations %r' % (used + pairing)[:3])
    kde.set(devices=False)


def scenario_refused(env, window, service):
    # After Unpair, a desktop link written by hand (they keep working) whose token the service no longer accepts.
    configure(env, service.base, PAIRED_TOKEN)
    service.refuse = True
    play_library(env, window)
    before = texts(env)
    sent = press_handoff(env, window, service)
    wait(env, lambda: new_sentences(env, before, r'(?i)pair|set up'), SHOW_S)
    env.pump(.8)
    again = setup_button(env) is not None or control(env, PAIR, NOT_PAIR) is not None
    said = new_sentences(env, before, r'(?i)pair|set up|no longer|refus')
    shown = command_line_text(env)
    check('T1 when the service refuses this desktop\'s token, the window says so in words and offers to set the phone up again',
          sent is not None and bool(said) and again, 'said %r; a way to set up again: %s' % (sorted(texts(env) - before)[:3], again))
    check('T2 a refused token shows no command-line text and no token', sent is not None and not shown and PAIRED_TOKEN not in ' '.join(texts(env, tooltips=True)),
          shown[:3])
    screenshot(env, window, 'ph-refused')
    dismiss(env, window)
    service.refuse = False


def scenario_unreachable(env, window, service):
    """The paired service is away: words, and nothing that reads as a command line."""
    service.stop()
    play_library(env, window)
    before = texts(env)
    found = phone_button(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
    said = wait(env, lambda: new_sentences(env, before, r'(?i)reach|respond|answer|connect'), SHOW_S * 2)
    shown = command_line_text(env)
    check('T3 when the paired service cannot be reached, the window says so in words, with no command-line text (guard)',
          found is not None and said and not shown, 'said %r; command-line text %r' % (sorted(texts(env) - before)[:3], shown[:3]))
    dismiss(env, window)


def scenario_unpair(env, window, service):
    dialog = preferences(env, window)
    shown = wait(env, lambda: control(env, UNPAIR) is not None, SHOW_S)
    state = [t for t in texts(env) if re.search(r'(?i)paired|connected', t) and not re.search(r'(?i)paired phone|not paired', t)]
    check('X1 Preferences shows that this desktop is paired and offers Unpair', dialog is not None and shown and bool(state), state[:3])
    count = service.count()
    button = control(env, UNPAIR)
    if button is not None:
        button.emit('clicked')
        env.pump(.8)
        confirm = control(env, UNPAIR)            # a confirmation may ask once more
        if confirm is not None and confirm is not button and ancestor(env, confirm, env.Adw.PreferencesDialog) is None:
            confirm.emit('clicked')
    wait(env, lambda: service.of('DELETE', '/desktop/pair', count), SHOW_S)
    deletes = service.of('DELETE', '/desktop/pair', count)
    check('X2 Unpair asks the service to revoke this desktop\'s token, once, with the token in the header',
          len(deletes) == 1 and deletes[0]['headers'].get('authorization') == 'Bearer ' + PAIRED_TOKEN and PAIRED_TOKEN not in deletes[0]['path'],
          '%d requests' % len(deletes))
    env.pump(1.5)
    kept = []
    for path in Path(env.folder).rglob('*'):
        try:
            if path.is_file() and PAIRED_TOKEN.encode() in path.read_bytes():
                kept.append(str(path.relative_to(env.folder)))
        except OSError:
            pass
    preferences(env, window)
    check('X3 afterwards the token is on this machine no more, and Preferences offers Pair again',
          bool(deletes) and not kept and control(env, PAIR, NOT_PAIR) is not None, 'files that still hold the token: %r' % kept)
    dismiss(env, window)
    play_library(env, window)
    count = service.count()
    found = phone_button(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
    wait(env, lambda: setup_button(env) is not None or on_phone_page(env, window), SHOW_S)
    check('X4 the phone action says "Set up phone" again and sends the service nothing',
          bool(deletes) and (setup_button(env) is not None or on_phone_page(env, window)) and not service.of('POST', '/desktop/handoff', count), '')
    dismiss(env, window)


# ====================================================================================== part 3: the window, the real service

def configure(env, base, token):
    """A desktop link written by hand, as before PH: it keeps working."""
    folder = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room'
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.glob('desktop-*'):
        if path.is_file():
            path.unlink()
    file = folder / 'desktop-token'
    file.write_text(token + '\n')
    os.chmod(file, 0o600)
    (folder / 'desktop-link.json').write_text(json.dumps({'service': base, 'token_file': str(file)}))


def room_page(env, window, s, room):
    """Enter `room`, play a library track in it, press Continue on phone against the real service. (room name, page
    address or None, the link texts shown)."""
    env.service.execute('enter', {'room_id': room, 'with_view': True})
    env.settle(1.5)
    env.service.execute('online', {'service': 'jellyfin', 'item': copy.deepcopy(o6_env.TRACKS[0])})
    env.settle(1.5)
    window.show_now()
    env.pump(1.)
    name = str((env.controller.snapshot().get('active') or {}).get('name') or '')
    before = texts(env)
    found = phone_button(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
    wait(env, lambda: any(s.base + '/stream/' in t for t in texts(env)), 25)
    links = [t for t in texts(env) - before if s.base + '/stream/' in t]
    pages = [t for t in links if not urllib.parse.urlsplit(t).path.endswith('.mp3')]
    dismiss(env, window)
    return name, (pages[0] if pages else None), links


def picture(s, page, text, name):
    """The room's still on the page: (address, HTTP status, content type, bytes), the picture whose alt names the room first."""
    doc = Html(text)
    images = sorted((attrs for attrs in doc.of('img') if attrs.get('src') and not attrs['src'].startswith('data:')),
                    key=lambda attrs: name.lower() not in (attrs.get('alt') or '').lower())
    if not images or not page:
        return None, 0, '', b''
    address = urllib.parse.urljoin(page, images[0]['src'])
    status, headers, raw = s.ask('GET', address)
    return address, status, headers.get('content-type', ''), raw


def scenario_room(env, window, s, kde):
    kde.set(devices=False)
    configure(env, s.base, s.rig.desktop)
    name, page, links = room_page(env, window, s, 'midnight-library')
    snapshot = env.controller.snapshot()
    check('E0 a room with a scene is on and the real service took its library music (probe premise)',
          bool(name) and bool(snapshot.get('active')) and bool(links), 'room %r; links shown %d' % (name, len(links)))
    check('E1 against the real service, the link the window shows opens the page', page is not None,
          [urllib.parse.urlsplit(t).path for t in links][:3])
    status, _, text = fetch_page(s, page)
    doc = Html(text)
    check('E2 the page names the room the desktop is in', status == 200 and bool(name) and name in doc.said(), 'room %r; said %r' % (name, doc.said()[:200]))
    address, got, kind, raw = picture(s, page, text, name)
    width = 0
    try:
        from PIL import Image
        width = Image.open(io.BytesIO(raw)).size[0] if raw else 0
    except Exception:       # noqa: BLE001  (not a picture)
        width = 0
    check('E3 it shows the room\'s still: a picture from the service, at least 480 px wide and at most 1 MiB',
          got == 200 and kind.startswith('image/') and width >= STILL_MIN_PX and len(raw) <= STILL_MAX_BYTES,
          'HTTP %s %s, %d px wide, %d bytes' % (got, kind, width, len(raw)))
    under = '/stream/%s/' % s.key
    check('E4 the still is under the station\'s stream path and refused (401) without the listener token',
          bool(address) and urllib.parse.urlsplit(address).path.startswith(under) and s.ask('GET', address.split('?')[0])[0] == 401,
          'address %r' % (urllib.parse.urlsplit(address).path if address else None,))
    private = [what for what, value in (('this desktop\'s folders', env.folder), ('a scene file', 'still.png'), ('the desktop token', s.rig.desktop),
                                        ('the assets directory', os.environ.get('LISTENING_HUB_ASSETS', '\0')), ('a file address', 'file://'))
               if value and value in text]
    check('E5 the page carries no path of this desktop and no desktop token', status == 200 and not private, private)
    name2, page2, _ = room_page(env, window, s, 'after-hours')
    status2, _, text2 = fetch_page(s, page2)
    _, got2, _, raw2 = picture(s, page2, text2, name2)
    check('E6 another room gives another name and another picture', status2 == 200 and got2 == 200 and bool(name2) and name2 != name
          and name2 in Html(text2).said() and name not in Html(text2).said() and bool(raw2) and raw2 != raw,
          'rooms %r, %r; pictures %d and %d bytes' % (name, name2, len(raw), len(raw2)))
    s.ask('DELETE', '/desktop/handoff', token=s.rig.desktop)


def documents():
    def read(path):
        try:
            return (ROOT / path).read_text()
        except OSError:
            return ''
    readme, changes = read('README.md'), read('CHANGELOG.md')
    unreleased = changes.split('## [', 2)[1] if changes.count('## [') >= 2 else ''
    check('DOC1 README says how to pair (in Preferences, approved with `pair approve`) and that the phone opens a page',
          re.search(r'(?i)pair approve', readme) and re.search(r'(?i)set up phone|pair(ing)? .{0,80}preferences|preferences .{0,80}pair', readme)
          and re.search(r'(?i)kde connect.{0,200}(share|link|page)|(share|link|page).{0,200}kde connect', readme, re.S), '')
    check('DOC2 CHANGELOG [Unreleased] names pairing in the app, the player page and KDE Connect sharing',
          unreleased.lower().startswith('unreleased') and re.search(r'(?i)pair', unreleased) and re.search(r'(?i)page', unreleased)
          and re.search(r'(?i)kde connect', unreleased), unreleased[:80])
    plans = read('docs/plans/listening-room-mcp.md') + read('docs/plans/listening-room-stations.md')
    check('DOC3 the MCP and stations plans name the new routes: /desktop/pair, its claim, and the page and state under /stream/',
          '/desktop/pair' in plans and '/desktop/pair/claim' in plans and 'state.json' in plans and re.search(r'(?i)pair approve', plans), '')


# ====================================================================================== the run

def part(name, function, *args):
    try:
        function(*args)
    except (Exception, SystemExit):         # link_protocol.ConfigError is a SystemExit
        traceback.print_exc()
        check('E %s completed without an exception' % name, False, traceback.format_exc()[-700:])


def run(env):
    guard_network()
    kde = FakeKdeConnect(env.folder)
    sys.path.insert(0, str(ROOT / 'tests'))
    import test_listening_phc_oracles as phc
    real = None
    try:
        real = Service(phc)
    except Exception:
        traceback.print_exc()
        check('E the real service started', False, traceback.format_exc()[-700:])
    if real is not None:
        part('pairing on the service', pairing_on_the_service, real)
        part('the page', the_page, real)
    import online_services
    from unittest.mock import patch
    patches = [patch.object(online_services, 'jellyfin_queue', side_effect=lambda item, cancel_event=None: [copy.deepcopy(item)] if item.get('type') == 'Audio'
                            else copy.deepcopy(o6_env.TRACKS)),
               patch.object(online_services, 'audiomuse_similar', side_effect=lambda item, cancel_event=None: [copy.deepcopy(o6_env.TRACKS[1])])]
    if hasattr(online_services, 'jellyfin_instant_mix'):
        patches.append(patch.object(online_services, 'jellyfin_instant_mix', side_effect=lambda item, limit=None, cancel_event=None: copy.deepcopy(o6_env.TRACKS)))
    for item in patches:
        item.start()
    window = env.launch(page=None)
    window.show_now()
    env.pump(1.)
    service = FakeService()
    for name, function, args in (('not paired', scenario_unpaired, (env, window, kde)), ('the Preferences groups', scenario_groups, (env, window)),
                                 ('pairing', scenario_pair, (env, window, service, kde)), ('sharing', scenario_share, (env, window, service, kde)),
                                 ('unpair', scenario_unpair, (env, window, service)),
                                 ('a refused token', scenario_refused, (env, window, service))):
        part(name, function, *args)
        dismiss(env, window)
    away = FakeService()
    configure(env, away.base, PAIRED_TOKEN)
    part('an unreachable service', scenario_unreachable, env, window, away)
    dismiss(env, window)
    if real is not None:
        part('the room on the page', scenario_room, env, window, real, kde)
        dismiss(env, window)
    part('the documents', documents)
    check('N1 nothing in this run tried to leave this machine', not EGRESS, sorted(set(EGRESS))[:5])
    for item in patches:
        item.stop()
    service.stop()
    if real is not None:
        real.close()


def main():
    try:
        with ENV as env:
            run(env)
    except Exception:
        traceback.print_exc()
        check('E the acceptance run completed without an exception', False, traceback.format_exc()[-700:])
    finally:
        out = Path(ENV.args.output)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'ph-acceptance.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed', flush=True)
        os._exit(1 if failed else 0)


main()
