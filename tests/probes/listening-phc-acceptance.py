"""PHC acceptance in the real window: the phone stream on Now, and "Continue on phone" for whatever plays.

Written by the independent acceptance author from docs/plans/listening-room-phone-continuation.md, before the
implementation. Real GTK on a private Xvfb with its own D-Bus (o6_env re-executes this file there), the real session
controller on the session test double, and a fake Listening Room service on loopback that answers the handoff routes
of the plan's interface (POST, GET and DELETE /desktop/handoff, POST /desktop/handoff/next) and records every request.
The window finds it through `desktop-link.json` and a 0600 token file, as Play here does. Nothing reaches the network,
the desktop session, the real configuration or real credentials.

Scenarios, in this order, in one window:
  G  a one-track AudioMuse station plays: the request carries its generation (criterion 1); after the dialog closes,
     Now shows the phone stream from the service's state: its station, its track, the listeners (criterion 9), follows
     a change, offers Next and Stop that act on the service, says when it ended and why, and when the service cannot
     be reached (criterion 18); the handoff is a move (the desktop's music pauses, the room stays), "Also keep playing
     here" keeps it playing, "Bring back here" resumes it at the phone's place (criteria 20, 21)
  E  a station that ended on the desktop (one track, Stop, not generated; then one generated): Now says it ended and
     why, and still offers "Continue on phone", which resumes as the plan says (criterion 12)
  L  library music started from Listen without a station (a track, then an album): "Continue on phone" is offered
     and sends a generated station of what plays, at the playing item and position; no station is saved (criterion 14)
  R  a radio station plays: the control is there and follows the public-radio policy (RADIO_POLICY, operator
     decision OD2: the radio's own public link, or words); the service is told nothing about the radio (criterion 15)
  Y  a YouTube video plays: the control is there and says why in words before anything is attempted (criterion 15)

Reads by meaning where the plan leaves the surface open:
  * "Continue on phone" is a mapped Gtk.Button whose label or tooltip is exactly that (as O18S).
  * The phone stream's Next and Stop are mapped, sensitive buttons whose label or tooltip mentions "phone" and
    "next" (or "skip"), and "phone" and "stop".
  * "Now shows X" is X in a mapped text of the window (labels, titles, subtitles), not in a tooltip, with no dialog open.
  * "In words" is a text of at least three words that was not on screen before.
Author-set limits: STATE_S 6 (a change in the service's state shows on Now), UNREACHABLE_S 12, REQUEST_S 3, LINK_S 5,
POSITION_S 3.

Writes OUTPUT/phc-acceptance.json (judged by acceptance_verdict.py against expected/phc.checks) and screenshots.
    scripts/listening-dev.sh acceptance OUT phc
"""
import copy
import http.server
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-phc', extra_args={'--repo': {'default': None}})
RESULTS = []
LABEL = 'Continue on phone'
STATE_S, UNREACHABLE_S, REQUEST_S, LINK_S, POSITION_S = 6., 12., 3., 5., 3.
DESKTOP_TOKEN = 'probe-desktop-token-phc-5d1e0b7a'
PHONE_TITLE, PHONE_NEXT_TITLE = 'Seabird hymn', 'Harbour lights'      # tracks only the service reports
PHONE_ITEM, PHONE_POSITION = 'track-2', 30.0      # a fixture library track, so "Bring back here" can play it
ENDED_REASON = 'it played its last track and nothing similar could be found to continue with'
LEAVING = {'leave', 'stop', 'quiet', 'enter', 'station.start', 'station.delete', 'station.save', 'online', 'music', 'link'}
STOPPING = {'transport', 'stop', 'quiet', 'leave', 'layer', 'enter', 'music', 'online', 'link', 'return', 'resume',
            'station.start', 'station.replay', 'station.play_next', 'station.hold', 'station.delete', 'station.update',
            'station.save'}
# Operator decision OD2 (the UX review's D1), pending: what public radio does on the phone. 'link' (recommended):
# the phone gets the radio's own public stream address, no service, no token, no relay. 'explain': the radio stays
# here and the control says why. Adopting either answer is this one line.
RADIO_POLICY = 'link'
YOUTUBE = 'https://www.youtube.com/watch?v=aaaaaaaaaaa'
ONE_SONG = {'name': 'One song', 'sources': [{'source_id': 'library', 'reference': copy.deepcopy(o6_env.TRACKS[0])}],
            'fallbacks': [], 'preferences': {}, 'end_policy': 'stop', 'arc': 'none', 'generation': {'kind': 'collection'}}
ONE_SONG_MIX = dict(copy.deepcopy(ONE_SONG), name='One song mix', generation={'kind': 'audiomuse'})
LAST_SONG = dict(copy.deepcopy(ONE_SONG), name='Last song')       # played while nothing related can be found
GENRE_REFERENCE = {'provider': 'jellyfin', 'id': 'genre-ambient', 'type': 'MusicGenre', 'name': 'Ambient'}
GENRE = dict(copy.deepcopy(ONE_SONG), name='Ambient genre', sources=[{'source_id': 'library', 'reference': GENRE_REFERENCE}])


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:800]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:800]), flush=True)


# ---------------------------------------------------------------------------------------------- the fake service

class FakeService:
    """The plan's desktop routes. `state` is what GET /desktop/handoff answers; POST /desktop/handoff puts a station
    on air, /next moves to PHONE_NEXT_TITLE, DELETE ends it. Records every request."""

    def __init__(self):
        owner = self
        self.requests, self.state, self.lock = [], None, threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                path = self.path.split('?', 1)[0]
                with owner.lock:
                    owner.requests.append({'method': self.command, 'path': self.path, 'raw': raw, 'at': time.monotonic(),
                                           'headers': {k.lower(): v for k, v in self.headers.items()}})
                    status, body = owner.route(self.command, path, raw)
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
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def on_air(self, name, title=PHONE_TITLE, listeners=1):
        return {'station': 'handoff-probe', 'available': True,
                'status': {'playing': True, 'station': name, 'title': title, 'artist': 'Fixture Ensemble',
                           'item': PHONE_ITEM, 'position': PHONE_POSITION, 'listeners': listeners, 'now': 'track',
                           'same_programme': True, 'problems': []}}

    def route(self, method, path, raw):
        if path == '/desktop/handoff' and method == 'POST':
            try:
                name = json.loads(raw or b'{}')['station']['name']
            except (ValueError, KeyError, TypeError):
                name = 'Station'
            self.state = self.on_air(name)
            return 200, {'station': 'handoff-probe', 'name': name, 'links': self.links(), 'skipped': [],
                         'starts': {'item': 'phone-item-1', 'position': 0}, 'same_programme': True}
        if path == '/desktop/handoff' and method == 'GET':
            return 200, self.state or {'station': 'handoff-probe', 'available': False,
                                       'reason': 'no station has been handed to the phone'}
        if path == '/desktop/handoff/next' and method == 'POST':
            if not (self.state or {}).get('available'):
                return 409, {'error': 'nothing is on air'}
            self.state['status'].update(title=PHONE_NEXT_TITLE, item=o6_env.TRACKS[0]['id'], position=0.)
            return 200, {'station': 'handoff-probe', 'done': 'next', 'status': self.state['status']}
        if path == '/desktop/handoff' and method == 'DELETE':
            stopped = bool((self.state or {}).get('available'))
            self.state = {'station': 'handoff-probe', 'available': False, 'reason': 'stopped from the desktop'}
            return 200, {'station': 'handoff-probe', 'stopped': stopped}
        return 404, {'error': 'not found'}

    def links(self):
        return {name: '%s/stream/handoff-probe/%s.mp3?token=probe-listener-0c9e' % (self.base, name) for name in ('full', 'music')}

    def of(self, method, path, since=0):
        with self.lock:
            return [r for r in self.requests[since:] if r['method'] == method and r['path'].split('?', 1)[0] == path]

    def count(self):
        with self.lock:
            return len(self.requests)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def configure(env, service):
    folder = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room'
    folder.mkdir(parents=True, exist_ok=True)
    token = folder / 'desktop-token'
    token.write_text(DESKTOP_TOKEN + '\n')
    os.chmod(token, 0o600)
    (folder / 'desktop-link.json').write_text(json.dumps({'service': service.base, 'token_file': str(token)}))


# ---------------------------------------------------------------------------------------------- reading the window

def roots(env, dialogs=True):
    found = list(env.app.get_windows())
    for window in list(found):
        dialog = getattr(window, 'get_visible_dialog', lambda: None)() if dialogs else None
        if dialog is not None:
            found.append(dialog)
    return found


def mapped(env):
    for root in roots(env):
        for widget in env.widgets(root):
            if widget.get_mapped():
                yield widget


def texts(env):
    found = set()
    for widget in mapped(env):
        for getter in ('get_label', 'get_text', 'get_title', 'get_subtitle', 'get_description', 'get_uri', 'get_heading', 'get_body'):
            try:
                value = getattr(widget, getter, lambda: None)()
            except TypeError:
                continue
            if isinstance(value, str) and value.strip():
                found.add(value.strip())
    return found


def said(env):
    return ' \n '.join(sorted(texts(env)))


def caption(env, widget):
    label = widget.get_label()
    if label is None:
        label = ' '.join(w.get_text() for w in env.widgets(widget) if isinstance(w, env.Gtk.Label) and w.get_text())
    return (label or '').strip(), (widget.get_tooltip_text() or '').strip()


def button(env):
    for widget in mapped(env):
        if isinstance(widget, env.Gtk.Button) and LABEL in caption(env, widget):
            return widget
    return None


def phone_control(env, *words):
    """A mapped, sensitive button whose label or tooltip holds every word (case ignored), not "Continue on phone"."""
    for widget in mapped(env):
        if not isinstance(widget, env.Gtk.Button) or not widget.get_sensitive():
            continue
        text = ' '.join(caption(env, widget)).lower()
        if LABEL.lower() not in text and all(re.search(word, text) for word in words):
            return widget
    return None


def keep_playing_option(env):
    """A way to choose "Also keep playing here" in the window or its dialog: a callable that chooses it, or None."""
    for widget in mapped(env):
        text = ' '.join(str(getattr(widget, getter, lambda: '')() or '') for getter in ('get_label', 'get_title', 'get_tooltip_text'))
        if not re.search(r'(?i)keep playing here', text) or not widget.get_sensitive():
            continue
        if isinstance(widget, (env.Gtk.CheckButton, env.Gtk.ToggleButton, env.Gtk.Switch)) or hasattr(widget, 'set_active'):
            return lambda widget=widget: widget.set_active(True)
        if isinstance(widget, env.Gtk.Button):
            return lambda widget=widget: widget.emit('clicked')
        if isinstance(widget, env.Adw.ActionRow):
            return lambda widget=widget: widget.emit('activated')
    return None


def dismiss(env, window):
    dialog = window.get_visible_dialog()
    if dialog is not None:
        dialog.force_close()
    env.pump(.6)


def wait(env, condition, limit, step=.15):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if condition():
            return True
        env.pump(step)
    return bool(condition())


def music(env):
    return (env.controller.snapshot().get('layers') or {}).get('music') or {}


def words(text):
    return len(re.findall(r'[A-Za-z]{3,}', text or '')) >= 3


def new_sentences(env, before, *patterns):
    """New texts (not on screen before) of at least three words that match every pattern."""
    return [t for t in texts(env) - before if words(t) and all(re.search(p, t) for p in patterns)]


def handoff(env, window, service):
    """Press "Continue on phone" and wait for the request and the link. (pressed, request body, request, link shown)."""
    found = button(env)
    count = service.count()
    if found is None or not found.get_sensitive():
        return False, {}, None, False
    env.log.clear()
    found.emit('clicked')
    wait(env, lambda: service.of('POST', '/desktop/handoff', count), LINK_S)
    requests = service.of('POST', '/desktop/handoff', count)
    shown = wait(env, lambda: any('/stream/handoff-probe/' in t for t in texts(env)), LINK_S)
    try:
        body = json.loads(requests[0]['raw']) if requests else {}
    except ValueError:
        body = {}
    return True, body, requests[0] if requests else None, shown


def play_station(env, definition):
    if not any(s['name'] == definition['name'] for s in env.controller.stations()):
        env.service.execute('station.save', {'station': copy.deepcopy(definition)})
    station = next(s for s in env.controller.stations() if s['name'] == definition['name'])
    env.service.execute('station.start', {'id': station['id']})
    env.settle(1.5)
    return station


def end_track(env):
    """The playing track reaches its end, as mpv reports it (end of file, paused at the end)."""
    env.backend.state['music']['status'] = 'Paused'
    env.backend.media = {'eof_reached': True, 'seekable': True, 'position': 100, 'duration': 100}
    env.controller.refresh()
    env.settle(2.)


def screenshot(env, window, name):
    try:
        env.shot(window, name)
    except Exception:       # noqa: BLE001  (evidence only)
        pass


# ---------------------------------------------------------------------------------------------- scenarios

def scenario_g(env, window, service):
    station = play_station(env, ONE_SONG_MIX)
    window.show_now()
    env.pump(1.5)
    layer = music(env)
    check('P0 a one-track AudioMuse station plays and Now is shown (probe premise)',
          bool(env.controller.active) and window.current_page() == 'now' and layer.get('status') == 'Playing', layer)
    pressed, body, request, shown = handoff(env, window, service)
    generation = ((body.get('station') or {}) if isinstance(body.get('station'), dict) else {}).get('generation')
    check('G1 the handoff request carries the station\'s generation (AudioMuse)', pressed and generation == {'kind': 'audiomuse'},
          'pressed %s; station sent %r' % (pressed, body.get('station')))
    check('G2 the link is shown, as before (O18S 18)', shown, '')
    paused = wait(env, lambda: music(env).get('status') == 'Paused', REQUEST_S)
    leaving = [entry for entry in env.commands() if entry[0] in LEAVING]
    check('G10 the handoff is a move: the desktop\'s music pauses and the room stays',
          pressed and paused and bool(env.controller.active) and not leaving,
          'music %r; room on: %s; session actions %r' % (music(env).get('status'), bool(env.controller.active), env.commands()[:6]))
    dismiss(env, window)
    before = texts(env)
    seen = wait(env, lambda: any(PHONE_TITLE in t for t in texts(env)), STATE_S)
    check('G3 Now shows the phone stream\'s track as the service reports it', seen,
          'texts with "phone": %r' % [t for t in texts(env) if 'phone' in t.lower()][:6])
    shown_name = any(ONE_SONG_MIX['name'] in t for t in texts(env) - before) or any(
        ONE_SONG_MIX['name'] in t and 'phone' in t.lower() for t in texts(env))
    check('G4 Now names the station and says "Playing on phone"',
          seen and shown_name and any(re.search(r'(?i)playing on (the |your )?phone', t) for t in texts(env)),
          [t for t in texts(env) - before][:8])
    service.state['status']['listeners'] = 2
    two = wait(env, lambda: any(re.search(r'\b2\b', t) and re.search(r'(?i)listen|phone|device', t) for t in texts(env)), STATE_S)
    check('G5 the listener count follows the service (2 listeners)', two, [t for t in texts(env) - before][:8])
    controls = [phone_control(env, 'phone', 'next|skip'), phone_control(env, 'phone', 'stop')]
    scope = ' '.join(' '.join(caption(env, c)) for c in controls if c is not None) + ' ' + ' '.join(texts(env) - before)
    check('G5b with two listening, Next and Stop say they act for everyone listening',
          all(c is not None for c in controls) and re.search(r'(?i)every(one|body)|all (listeners|devices|phones)|both|for 2|2 listen', scope),
          scope[:300])
    service.state['status'].update(title=PHONE_NEXT_TITLE)
    moved = wait(env, lambda: any(PHONE_NEXT_TITLE in t for t in texts(env)), STATE_S)
    check('G6 Now follows the service when the phone\'s track changes', moved, '')
    service.state['status'].update(title=PHONE_TITLE)
    wait(env, lambda: any(PHONE_TITLE in t for t in texts(env)), STATE_S)
    screenshot(env, window, 'phc-now-phone')
    room = music(env)
    control = phone_control(env, 'phone', 'next|skip')
    had_next = control is not None
    count = service.count()
    env.log.clear()
    if control is not None:
        control.emit('clicked')
    asked = wait(env, lambda: service.of('POST', '/desktop/handoff/next', count), REQUEST_S)
    nexts = service.of('POST', '/desktop/handoff/next', count)
    check('G7 Next on the phone stream asks the service, once, with the desktop token',
          control is not None and asked and len(nexts) == 1 and nexts[0]['headers'].get('authorization') == 'Bearer ' + DESKTOP_TOKEN,
          'a phone Next control: %s; %d requests' % (control is not None, len(nexts)))
    check('G8 after Next, Now shows the phone\'s new track', wait(env, lambda: any(PHONE_NEXT_TITLE in t for t in texts(env)), STATE_S), '')
    count = service.count()
    for _ in range(5):
        control = phone_control(env, 'phone', 'next|skip')
        if control is not None:
            control.emit('clicked')
        env.pump(.1)
    env.pump(1.5)
    burst = service.of('POST', '/desktop/handoff/next', count)
    check('G9 Next pressed five times sends at most five requests and the window keeps working',
          1 <= len(burst) <= 5 and window.get_visible(), '%d requests' % len(burst))
    stopping = [entry for entry in env.commands() if entry[0] in STOPPING]
    after = music(env)
    check('G10b Next on the phone changes nothing on the desktop',
          had_next and not stopping and after.get('status') == room.get('status') and after.get('item') == room.get('item'),
          'session actions %r; music before %r, after %r' % (stopping, room, after))
    # the service says it ended
    before = texts(env)
    service.state = {'station': 'handoff-probe', 'available': False, 'reason': ENDED_REASON}
    told = wait(env, lambda: new_sentences(env, before, r'(?i)ended|stopped|finished|over|no longer'), STATE_S)
    why = any(re.search(r'(?i)similar|last track', t) for t in texts(env) - before)
    check('G11 when the phone stream ends, Now says so and why, in words', told and why, sorted(texts(env) - before)[:6])
    check('G12 an ended phone stream offers no Next (where it offered one before)',
          had_next and phone_control(env, 'phone', 'next|skip') is None, 'a phone Next was offered before: %s' % had_next)
    # "Also keep playing here"
    pressed, _, _, _ = handoff(env, window, service)
    wait(env, lambda: music(env).get('status') == 'Paused', REQUEST_S)
    option = keep_playing_option(env)
    if option is not None:
        option()
    kept = wait(env, lambda: music(env).get('status') == 'Playing', REQUEST_S)
    check('G20 "Also keep playing here" keeps the desktop\'s music playing with the phone', pressed and option is not None and kept,
          'an "Also keep playing here" control: %s; music %r' % (option is not None, music(env).get('status')))
    dismiss(env, window)
    # "Bring back here"
    env.service.execute('transport', {'action': 'pause'}) if music(env).get('status') == 'Playing' else None
    env.settle(.5)
    handoff(env, window, service)
    dismiss(env, window)
    wait(env, lambda: any(PHONE_TITLE in t for t in texts(env)), STATE_S)
    control = phone_control(env, 'bring', 'back')
    count, calls = service.count(), len(env.backend.calls)
    pressed_at = time.monotonic()
    if control is not None:
        control.emit('clicked')
    wait(env, lambda: service.of('DELETE', '/desktop/handoff', count), REQUEST_S)
    back = wait(env, lambda: music(env).get('status') == 'Playing' and music(env).get('item') == PHONE_ITEM, STATE_S)
    elapsed = time.monotonic() - pressed_at
    seeks = [value for name, action, *rest in [c for c in env.backend.calls[calls:] if len(c) == 3]
             for value in rest if name == 'music' and action == 'seek' and isinstance(value, (int, float))]
    position = float(music(env).get('position') or 0)
    near = lambda value: PHONE_POSITION - POSITION_S <= value <= PHONE_POSITION + elapsed + POSITION_S
    check('G21 "Bring back here" ends the phone stream and resumes here at the phone\'s track and position',
          control is not None and len(service.of('DELETE', '/desktop/handoff', count)) == 1 and back
          and (any(near(v) for v in seeks) or near(position)),
          'control: %s; DELETE %d; music %r; seeks %r' % (control is not None, len(service.of('DELETE', '/desktop/handoff', count)),
                                                         music(env), seeks))
    # Stop from the desktop
    handoff(env, window, service)
    dismiss(env, window)
    wait(env, lambda: any(PHONE_TITLE in t for t in texts(env)), STATE_S)
    before = texts(env)
    control = phone_control(env, 'phone', 'stop')
    count = service.count()
    env.log.clear()
    if control is not None:
        control.emit('clicked')
    wait(env, lambda: service.of('DELETE', '/desktop/handoff', count), REQUEST_S)
    deletes = service.of('DELETE', '/desktop/handoff', count)
    check('G13 Stop on the phone stream asks the service to stop it, once',
          control is not None and len(deletes) == 1 and deletes[0]['headers'].get('authorization') == 'Bearer ' + DESKTOP_TOKEN,
          'a phone Stop control: %s; %d DELETE requests' % (control is not None, len(deletes)))
    told = wait(env, lambda: new_sentences(env, before, r'(?i)stopped|ended|no longer|off'), STATE_S)
    check('G14 after Stop, Now says the phone stream stopped and offers no Next',
          control is not None and told and phone_control(env, 'phone', 'next|skip') is None, sorted(texts(env) - before)[:6])
    stopping = [entry for entry in env.commands() if entry[0] in STOPPING]
    check('G15 Stop on the phone leaves the desktop room as it was', control is not None and not stopping
          and bool(env.controller.active), 'a phone Stop control: %s; session actions %r' % (control is not None, stopping))
    # the service cannot be reached
    handoff(env, window, service)
    dismiss(env, window)
    wait(env, lambda: any(PHONE_TITLE in t for t in texts(env)), STATE_S)
    before = texts(env)
    service.stop()
    told = wait(env, lambda: new_sentences(env, before, r'(?i)reach|connect|unreachable|offline|not answer|unavailable'), UNREACHABLE_S)
    check('G16 when the service cannot be reached, Now says so in words', told, sorted(texts(env) - before)[:6])
    check('G17 the room stays while the service is away', bool(env.controller.active)
          and not [e for e in env.commands() if e[0] in LEAVING], env.commands()[:6])
    leaked = [r['path'] for r in service.requests if DESKTOP_TOKEN in r['path'] or 'token=' in r['path']]
    unauthorised = [r['path'] for r in service.requests if r['headers'].get('authorization') != 'Bearer ' + DESKTOP_TOKEN]
    check('G18 every request carries the desktop token in its header and none in its URL', not leaked and not unauthorised,
          (leaked, unauthorised))
    other = [(r['method'], r['path']) for r in service.requests if (r['method'], r['path'].split('?', 1)[0]) not in
             {('POST', '/desktop/handoff'), ('GET', '/desktop/handoff'), ('DELETE', '/desktop/handoff'),
              ('POST', '/desktop/handoff/next')}]
    check('G19 the window uses the handoff routes only', not other, other)
    return station


def ended_in_words(env, before):
    return bool(new_sentences(env, before, r'(?i)ended|finished|came to an end|is over')
                and any(re.search(r'(?i)last track|ran out|no more|played (all|every)|nothing (similar|new|more)', t)
                        for t in texts(env) - before))


def scenario_e(env, window, service):
    """Revision 2026-12-11 (source: STS implementer escalation, feat/sts 88ba605; coordinator decision on STS
    criterion 15, which supersedes PHC decision D1(a), "PHC-1(a)"). A one-song station no longer ends after its song:
    it goes on with related music, and its handoff names the playing item. The original E1 ("when One song ends, Now
    says it ended") and E3 ("the phone resumes the station again from its start") failed on feat/sts 88ba605 with
    the handoff change for that reason (Now showed "Quiet study", the request named track-2 at 7.7 s as AudioMuse).
    "Ended in words" and the resume rules now run on stations that truly end: X, a song station for which nothing
    related is found; EG, an AudioMuse station whose similar tracks are used up; GX, a genre station, which the
    desktop does not continue (STS: a genre is an Instant Mix already) and which the phone restarts from its start."""
    # E: a one-song station goes on, and the phone takes it from where it is
    env.nothing_related = False
    play_station(env, ONE_SONG)
    window.show_now()
    env.pump(1.)
    check('E0 One song plays (probe premise)', music(env).get('status') == 'Playing', music(env))
    before = texts(env)
    end_track(env)
    on = wait(env, lambda: music(env).get('status') == 'Playing' and music(env).get('item') not in (None, o6_env.TRACKS[0]['id']),
              STATE_S)
    check('E1 a one-song station goes on after its song with related music, and Now does not say it ended',
          on and not ended_in_words(env, before), 'music %r; new texts %r' % (music(env), sorted(texts(env) - before)[:4]))
    found = button(env)
    check('E2 "Continue on phone" is offered while it goes on', found is not None and found.get_sensitive(), '')
    layer = music(env)
    pressed, body, _, shown = handoff(env, window, service)
    item, position = (body.get('item') or {}).get('id'), body.get('position')
    check('E3 the phone takes it as a continuing station from the playing item and position',
          pressed and (body.get('station') or {}).get('generation') == {'kind': 'audiomuse'} and item == layer.get('item')
          and isinstance(position, (int, float)) and abs(position - float(layer.get('position') or 0)) <= POSITION_S,
          'sent item %r at %r; playing %r at %r; station %r' % (item, position, layer.get('item'), layer.get('position'),
                                                                body.get('station')))
    check('E4 the link is shown', shown, '')
    dismiss(env, window)
    # X and EG end for real; GX ends and restarts on the phone
    for key, definition, nothing in (('X', LAST_SONG, True), ('EG', ONE_SONG_MIX, False), ('GX', GENRE, False)):
        env.nothing_related = nothing
        play_station(env, definition)
        window.show_now()
        env.pump(1.)
        layer = music(env)
        check('%s0 %s plays (probe premise)' % (key, definition['name']), layer.get('status') == 'Playing', layer)
        before = texts(env)
        end_track(env)
        told = wait(env, lambda: ended_in_words(env, before), STATE_S)
        check('%s1 when %s ends, Now says it ended and why, in words' % (key, definition['name']), told,
              sorted(texts(env) - before)[:6])
        found = button(env)
        check('%s2 "Continue on phone" is still offered after the station ended' % key,
              found is not None and found.get_sensitive(), 'no mapped, sensitive "%s" button' % LABEL)
        pressed, body, _, shown = handoff(env, window, service)
        item, position = (body.get('item') or {}).get('id'), body.get('position')
        generation = (body.get('station') or {}).get('generation')
        if key == 'GX':
            ok = pressed and generation in ({'kind': 'collection'}, None) and (item is None or (
                item == o6_env.TRACKS[0]['id'] and isinstance(position, (int, float)) and position <= POSITION_S))
            what = 'the station again from its start'
        else:
            ok = (pressed and item == layer.get('item') and isinstance(position, (int, float)) and position >= 100 - POSITION_S
                  and generation == {'kind': 'audiomuse'})
            what = 'after its last track, with its continuation (never the song again)'
        check('%s3 the phone resumes %s' % (key, what), ok, 'sent item %r at %r; station %r' % (item, position, body.get('station')))
        check('%s4 the link is shown' % key, shown, '')
        dismiss(env, window)
    env.nothing_related = False


def scenario_l(env, window, service):
    for key, item, wanted in (('L', o6_env.TRACKS[0], o6_env.TRACKS[0]['id']), ('LA', o6_env.ALBUMS[0], o6_env.ALBUMS[0]['id'])):
        stations = [s['id'] for s in env.controller.stations()]
        env.service.execute('online', {'service': 'jellyfin', 'item': copy.deepcopy(item)})
        env.settle(1.5)
        window.show_now()
        env.pump(1.)
        layer = music(env)
        check('%s0 %s plays from Listen without a station (probe premise)' % (key, item['name']),
              layer.get('status') == 'Playing' and not env.controller.snapshot().get('station'),
              (layer, bool(env.controller.snapshot().get('station'))))
        found = button(env)
        check('%s1 "Continue on phone" is offered for library music without a station' % key,
              found is not None and found.get_sensitive(), sorted(t for t in texts(env) if len(t) < 40)[:20])
        layer = music(env)
        pressed, body, _, shown = handoff(env, window, service)
        sent = body.get('station') if isinstance(body.get('station'), dict) else {}
        ids = [((s or {}).get('reference') or {}).get('id') for s in sent.get('sources') or []]
        check('%s2 the request is a generated station of what plays' % key,
              pressed and ids == [wanted] and sent.get('generation') == {'kind': 'audiomuse'},
              'sent %r' % (sent,))
        sent_item, position = (body.get('item') or {}).get('id'), body.get('position')
        check('%s3 it starts at the playing item and position' % key,
              sent_item == layer.get('item') and isinstance(position, (int, float))
              and abs(position - float(layer.get('position') or 0)) <= POSITION_S,
              'sent %r at %r; playing %r at %r' % (sent_item, position, layer.get('item'), layer.get('position')))
        check('%s4 the link is shown' % key, shown, '')
        saved = [entry for entry in env.commands() if entry[0] == 'station.save']
        check('%s5 no station is saved on the desktop' % key,
              not saved and [s['id'] for s in env.controller.stations()] == stations, saved)
        dismiss(env, window)


def scenario_r(env, window, service):
    env.start_station_room()
    window.show_now()
    env.pump(1.5)
    check('R0 a radio station plays (probe premise)',
          'somafm' in json.dumps(env.controller.snapshot().get('active')).lower() and music(env).get('status') == 'Playing', music(env))
    found = button(env)
    check('R1 the phone control is there while the radio plays', found is not None, sorted(t for t in texts(env) if len(t) < 40)[:20])
    count = service.count()
    before = texts(env)
    links, told = [], False
    if found is not None and found.get_sensitive():
        found.emit('clicked')
        wait(env, lambda: new_sentences(env, before) or any('://' in t for t in texts(env) - before), LINK_S * 2)
        links = [t for t in texts(env) - before if '://' in t]
        told = bool(new_sentences(env, before))
    elif found is not None:
        told = words(found.get_tooltip_text()) and found.get_tooltip_text() != LABEL
    own = bool(links) and all('somafm' in t and 'token' not in t and '/stream/' not in t for t in links)
    ok = own if RADIO_POLICY == 'link' else (told and not links)
    check('R2 public radio follows the media policy (OD2)', ok,
          'policy %s; links shown %r; words %r' % (RADIO_POLICY, links[:2], sorted(texts(env) - before)[:4]))
    # Revision 2026-12-11 (implementer escalation on feat/phc 80230e8): O18S L1a ("the window says why in words") keeps
    # its intent under D1, so the words are required here too, beside the radio's own link: a sentence that is not
    # itself the link and says what the phone will play.
    sentence = [t for t in new_sentences(env, before, r'(?i)radio|station|stream|address|link|directly') if '://' not in t]
    check('R2b with the radio\'s own link, the window says in words what the phone will play',
          RADIO_POLICY != 'link' or (own and bool(sentence)), sorted(texts(env) - before)[:4])
    sent = b' '.join(r['raw'] + r['path'].encode() for r in service.requests[count:]).lower()
    check('R3 the service is told nothing about the radio', found is not None and b'somafm' not in sent and b'groove' not in sent,
          sent[:300])
    dismiss(env, window)
    # YouTube: explained at the control before anything is attempted
    env.service.execute('link', {'url': YOUTUBE, 'destination': 'music'})
    env.settle(2.)
    window.show_now()
    env.pump(1.)
    playing = 'youtube' in json.dumps(env.controller.snapshot().get('active')).lower() and music(env).get('status') == 'Playing'
    check('Y0 a YouTube video plays as the room\'s music (probe premise)', playing, music(env))
    found = button(env)
    count = service.count()
    before = texts(env)
    if found is not None and found.get_sensitive():
        found.emit('clicked')
        wait(env, lambda: new_sentences(env, before, r'(?i)youtube'), LINK_S)
        told = bool(new_sentences(env, before, r'(?i)youtube'))
    else:
        tip = found.get_tooltip_text() if found is not None else ''
        told = words(tip) and bool(re.search(r'(?i)youtube', tip or ''))
    check('Y1 the phone control is there and says in words, naming YouTube, why it stays here',
          found is not None and told and not any('/stream/' in t for t in texts(env)), sorted(texts(env) - before)[:4])
    check('Y2 nothing is attempted: the service gets no request', found is not None and service.count() == count,
          [(r['method'], r['path']) for r in service.requests[count:]])
    dismiss(env, window)


def related(env, found):
    if getattr(env, 'nothing_related', False):
        import online_services
        raise online_services.ConnectionError('AudioMuse returned no similar tracks; check library analysis')
    return found


def run(env):
    import online_services
    from unittest.mock import patch
    # A track's own queue is the track (as Jellyfin's), a genre's is one fixture track; an AudioMuse station on the
    # desktop plays one similar track.
    patches = [patch.object(online_services, 'jellyfin_queue',
                            side_effect=lambda item, cancel_event=None: [copy.deepcopy(item)] if item.get('type') == 'Audio'
                            else [copy.deepcopy(o6_env.TRACKS[0])] if item.get('type') == 'MusicGenre'
                            else copy.deepcopy(o6_env.TRACKS)),
               patch.object(online_services, 'audiomuse_similar', side_effect=lambda item, cancel_event=None: related(
                   env, [copy.deepcopy(o6_env.TRACKS[1])]))]
    # Jellyfin's Instant Mix (STS): a genre's mix is its one fixture track; a track's or an album's is the fixture
    # tracks. With env.nothing_related set, neither AudioMuse nor Instant Mix finds anything.
    if hasattr(online_services, 'jellyfin_instant_mix'):
        patches.append(patch.object(online_services, 'jellyfin_instant_mix', side_effect=lambda item, limit=None, cancel_event=None: related(
            env, [copy.deepcopy(o6_env.TRACKS[0])] if item.get('type') == 'MusicGenre' else copy.deepcopy(o6_env.TRACKS))))
    env.nothing_related = False
    for item in patches:
        item.start()
    service = FakeService()
    configure(env, service)
    window = env.launch(page=None)
    window.show_now()
    env.pump(1.)
    for scenario in (scenario_g, scenario_e, scenario_l, scenario_r):
        if scenario is not scenario_g:
            service = FakeService()
            configure(env, service)
        try:
            scenario(env, window, service)
        except Exception:
            traceback.print_exc()
            check('E %s completed without an exception' % scenario.__name__, False, traceback.format_exc()[-600:])
        dismiss(env, window)
    for item in patches:
        item.stop()
    shares = o6_env.kdeconnect_asked(env.output, share_only=True)
    check('KDE1 nothing in this run was shared to a phone: the refusing kdeconnect-cli was asked for no share (harness guard)',
          not shares and os.environ.get('PATH', '').split(os.pathsep)[0] == str(o6_env.KDE_REFUSE), shares[:3])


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
        (out / 'phc-acceptance.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
        os._exit(1 if failed else 0)


main()
