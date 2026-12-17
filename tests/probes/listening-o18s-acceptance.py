"""O18S acceptance, criterion 18 in the real window: "Continue on phone".

Written by the independent acceptance author from docs/plans/listening-room-stations.md, not from the implementation.
Real GTK on a private Xvfb with its own D-Bus (o6_env re-executes this file there), the real session controller on the
session test double, and a fake Listening Room service on loopback that records what the window sends to
`/desktop/handoff` and answers as the contract says. The window finds that service through `desktop-link.json` and a
0600 token file, as Play here does. Nothing reaches the network, the desktop session or real credentials.

Scenarios, in this order, in one window:
  U  no service configured: the window says why and shows no link
  H  a station with a library source and a YouTube source plays; the service answers with links
  D  the service is down: the window says why and shows no link
  L  a radio station plays (nothing may leave) and the service would answer 409: the window says why, shows no link
     and names no local-only source to the service

Reads by meaning where the plan leaves the surface open:
  * The button is a mapped Gtk.Button whose label or tooltip is "Continue on phone", in the window or its dialog.
  * "Shown as text" is any mapped label, entry or link button whose text holds a link the service returned.
  * "A QR code is shown" is read from a screenshot: three finder patterns (dark-light-dark-light-dark runs of
    1:1:3:1:1, across and down) of one size. D0 shows the reader finds them in a drawn code and not in noise, and
    H5c that the window showed none before the button was pressed. The reader was also tried on real codes from
    qrencode (3 and 6 pixel modules, scaled by 1.37): it finds dark-on-light codes only, which is what the contract
    asks for. The code is NOT decoded (see the plan's known gaps).
  * "Says why in words" is a text of at least 20 characters that was not on screen before the press.
  * The playing item and position are the controller's `layers.music.item` and `.position`.
Author-set limits: 5 s for the link and the QR code, 12 s for a refusal to be explained, 3 s for the position.
NOT EXERCISED: scanning the code with a phone, and the sound on the phone (criterion 19, by hand); the service's side
(tests/test_listening_o18s_oracles.py).

Writes OUTPUT/o18s-acceptance.json (judged by acceptance_verdict.py against expected/o18s.checks) and screenshots.
    scripts/listening-dev.sh acceptance OUT o18s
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

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-o18s', extra_args={'--repo': {'default': None}})
RESULTS = []
LABEL = 'Continue on phone'
LINK_S, REFUSAL_S, POSITION_S = 5., 12., 3.
DESKTOP_TOKEN = 'probe-desktop-token-3f9a1c7e5b2d4f60'
YT_ID = 'Zq8CanaryYT1'
MIXED = {'name': 'Evening mix',
         'sources': [{'source_id': 'library', 'reference': copy.deepcopy(o6_env.ALBUMS[0])},
                     {'source_id': 'youtube-video', 'id': 'youtube-video', 'name': 'A video', 'kind': 'video',
                      'url': 'https://www.youtube.com/watch?v=' + YT_ID}],
         'fallbacks': [], 'preferences': {}, 'end_policy': 'repeat', 'arc': 'none', 'generation': {'kind': 'collection'}}
STOPPING = {'transport', 'stop', 'quiet', 'leave', 'layer', 'enter', 'music', 'online', 'link', 'return', 'resume',
            'station.start', 'station.replay', 'station.play_next', 'station.hold', 'station.delete', 'station.update'}


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:800]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:800]), flush=True)


# ---------------------------------------------------------------------------------------------- the fake service

class FakeService:
    """Answers POST /desktop/handoff as the contract says ('ok'), or with 409 ('refuse'). Records every request."""

    def __init__(self):
        owner = self
        self.requests, self.mode = [], 'ok'

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                owner.requests.append({'method': self.command, 'path': self.path, 'raw': raw,
                                       'headers': {k.lower(): v for k, v in self.headers.items()}, 'at': time.monotonic()})
                path = self.path.split('?', 1)[0]
                if self.command == 'POST' and path == '/desktop/handoff':
                    if owner.mode == 'refuse':
                        status, body = 409, {'error': 'Nothing in this station may leave the machine that plays it.',
                                             'skipped': [{'source_id': 'radio', 'name': 'Radio', 'reason': 'stays on the desktop'}]}
                    else:
                        status, body = 200, {'station': 'handoff-probe', 'name': 'Evening mix', 'links': owner.links(),
                                             'starts': {'item': 'track-1', 'position': 0}, 'skipped': []}
                elif self.command == 'DELETE' and path == '/desktop/handoff':
                    status, body = 200, {'stopped': True}
                else:
                    status, body = 404, {'error': 'not found'}
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_PUT = answer

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = 'http://127.0.0.1:%d' % self.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def links(self):
        return {name: '%s/stream/handoff-probe/%s.mp3?token=probe-listener-7c1e9a' % (self.base, name) for name in ('full', 'music')}

    def handoffs(self, since=0):
        return [r for r in self.requests[since:] if r['method'] == 'POST' and r['path'].split('?', 1)[0] == '/desktop/handoff']

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def configure(env, service):
    """desktop-link.json and its 0600 token file, where the app (and Play here) looks for them."""
    folder = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room'
    folder.mkdir(parents=True, exist_ok=True)
    token = folder / 'desktop-token'
    token.write_text(DESKTOP_TOKEN + '\n')
    os.chmod(token, 0o600)
    (folder / 'desktop-link.json').write_text(json.dumps({'service': service.base, 'token_file': str(token)}))


# ---------------------------------------------------------------------------------------------- reading the window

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


def texts(env):
    """Every text a mapped widget shows (labels, entries, titles, link targets), without tooltips."""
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


def button(env):
    """The mapped "Continue on phone" button, or None."""
    for widget in mapped(env):
        if isinstance(widget, env.Gtk.Button):
            label = widget.get_label()
            if label is None:
                label = ' '.join(w.get_text() for w in env.widgets(widget) if isinstance(w, env.Gtk.Label) and w.get_text())
            if LABEL in ((label or '').strip(), (widget.get_tooltip_text() or '').strip()):
                return widget
    return None


def shown_links(env, links):
    return {name for name, link in links.items() if any(link in text for text in texts(env))}


def choose(env, word):
    """Activate a control labelled `word` (a toggle of a group, a toggle or check button, a row, a button). True if one was found."""
    for widget in mapped(env):
        group = getattr(env.Adw, 'ToggleGroup', None)
        if group is not None and isinstance(widget, group):
            for index in range(widget.get_n_toggles()):
                if (widget.get_toggle(index).get_label() or '').strip().lower() == word.lower():
                    widget.set_active(index)
                    return True
        label = getattr(widget, 'get_label', lambda: None)() if isinstance(widget, (env.Gtk.Button, env.Gtk.CheckButton)) else None
        if isinstance(label, str) and label.strip().lower() == word.lower():
            if isinstance(widget, (env.Gtk.ToggleButton, env.Gtk.CheckButton)):
                widget.set_active(True)
            else:
                widget.emit('clicked')
            return True
    return False


def dismiss(env, window):
    dialog = window.get_visible_dialog()
    if dialog is not None:
        dialog.force_close()
    for widget in list(mapped(env)):
        if isinstance(widget, env.Gtk.Popover):
            widget.popdown()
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


# ---------------------------------------------------------------------------------------------- the QR reader

def _runs(line):
    """[(start, length, dark)] of a boolean line."""
    import numpy as np
    edges = np.flatnonzero(np.diff(line.astype(np.int8))) + 1
    starts = np.concatenate(([0], edges))
    ends = np.concatenate((edges, [len(line)]))
    return [(int(a), int(b - a), bool(line[a])) for a, b in zip(starts, ends)]


def _finder(runs, index):
    """The module size if runs[index-2:index+3] are dark-light-dark-light-dark in 1:1:3:1:1, else None."""
    if index < 2 or index + 2 >= len(runs) or not runs[index][2]:
        return None
    five = runs[index - 2:index + 3]
    unit = sum(length for _, length, _ in five) / 7
    if unit < 2:
        return None
    for (_, length, _), modules in zip(five, (1, 1, 3, 1, 1)):
        if abs(length - modules * unit) > (.6 if modules == 1 else 1.) * unit:
            return None
    return unit


def _finder_at(dark, x, y, across):
    """The module size of a finder pattern whose centre run holds (x, y), read across or down; else None."""
    if not (0 <= y < dark.shape[0] and 0 <= x < dark.shape[1]):
        return None
    runs = _runs(dark[y] if across else dark[:, x])
    place = x if across else y
    at = next((i for i, (start, length, _) in enumerate(runs) if start <= place < start + length), None)
    return None if at is None else _finder(runs, at)


def finder_patterns(image):
    """The centres of QR finder patterns in a PIL image: [(x, y, module size)], one per pattern. A pattern must read
    1:1:3:1:1 on three lines across and three lines down through its 3x3 centre, all of one module size."""
    import numpy as np
    dark = np.asarray(image.convert('L')) < 128
    hits = []
    for y in range(0, dark.shape[0], 2):
        runs = _runs(dark[y])
        for index in range(2, len(runs) - 2):
            unit = _finder(runs, index)
            if unit is None:
                continue
            x = runs[index][0] + runs[index][1] // 2
            column = _runs(dark[:, x])
            at = next((i for i, (start, length, _) in enumerate(column) if start <= y < start + length), None)
            if at is None or _finder(column, at) is None:
                continue
            middle = int(column[at][0] + column[at][1] / 2)
            step = max(int(round(unit * .9)), 1)
            sizes = [_finder_at(dark, x, middle + shift, True) for shift in (-step, 0, step)]
            sizes += [_finder_at(dark, x + shift, middle, False) for shift in (-step, 0, step)]
            if all(size is not None and abs(size - unit) <= .35 * unit for size in sizes):
                hits.append((x, middle, unit))
    centres = []
    for x, y, unit in hits:
        if not any(abs(x - cx) <= 3 * cu and abs(y - cy) <= 3 * cu for cx, cy, cu in centres):
            centres.append((x, y, unit))
    return centres


def has_qr(image):
    centres = finder_patterns(image)
    return any(sum(1 for other in centres if abs(other[2] - one[2]) <= .3 * one[2]) >= 3 for one in centres)


def drawn_code(finders=True, scale=6, seed=18):
    """A 29x29 code-like picture: random modules, with or without the three finder patterns."""
    import numpy as np
    from PIL import Image
    modules = np.random.default_rng(seed).integers(0, 2, (29, 29)).astype(bool)
    if finders:
        pattern = np.ones((7, 7), dtype=bool)
        pattern[1:6, 1:6] = False
        pattern[2:5, 2:5] = True
        for row, column in ((0, 0), (0, 22), (22, 0)):
            modules[max(row - 1, 0):row + 8, max(column - 1, 0):column + 8] = False
            modules[row:row + 7, column:column + 7] = pattern
    picture = np.full(((29 + 8) * scale, (29 + 8) * scale), 255, dtype=np.uint8)
    picture[4 * scale:33 * scale, 4 * scale:33 * scale] = np.where(np.kron(modules, np.ones((scale, scale), dtype=bool)), 0, 255)
    canvas = np.full((400, 600), 70, dtype=np.uint8)
    canvas[40:40 + picture.shape[0], 180:180 + picture.shape[1]] = picture
    return Image.fromarray(canvas)


def screenshot(env, window, name):
    from PIL import Image
    return Image.open(env.shot(window, name))


# ---------------------------------------------------------------------------------------------- scenarios

def play_station(env, definition):
    name = definition['name']
    if not any(s['name'] == name for s in env.controller.stations()):
        env.service.execute('station.save', {'station': copy.deepcopy(definition)})
    station = next(s for s in env.controller.stations() if s['name'] == name)
    env.service.execute('station.start', {'id': station['id']})
    env.settle(1.5)
    return station


def press(env, window, service=None):
    """Press the button. Returns (pressed, texts before, the music layer at the press, the request count before)."""
    before, layer, count = texts(env), music(env), len(service.requests) if service else 0
    found = button(env)
    if found is None or not found.get_sensitive():
        return False, before, layer, count
    env.log.clear()
    found.emit('clicked')
    env.pump(.3)
    return True, before, layer, count


def explained(env, before, links):
    """A new text of at least 20 characters is on screen, and no link."""
    new = [text for text in texts(env) - before if len(text) >= 20 and '/stream/' not in text]
    return bool(new) and not shown_links(env, links), new[:3]


def unavailable(env, window, key, what, links, service=None, limit=REFUSAL_S):
    """The checks every "cannot continue" case shares."""
    found = button(env)
    tooltip = (found.get_tooltip_text() or '') if found is not None else ''
    if found is not None and not found.get_sensitive():
        # An insensitive button that says why in its tooltip is an explanation too.
        said, new = len(tooltip) >= 20 and tooltip != LABEL, [tooltip]
        check('%sa %s: the window says why in words' % (key, what), said, 'the button is insensitive; its tooltip is %r' % tooltip)
        check('%sb %s: no link and no QR code are shown' % (key, what), not shown_links(env, links), '')
        return
    pressed, before, _, _ = press(env, window, service)
    said = pressed and wait(env, lambda: explained(env, before, links)[0], limit)
    check('%sa %s: the window says why in words' % (key, what), said,
          'no "%s" button to press' % LABEL if not pressed else 'no new text of 20 characters appeared in %d s; new texts: %r'
          % (limit, sorted(texts(env) - before)[:5]))
    env.pump(1.)
    picture = screenshot(env, window, 'o18s-%s' % key.lower())
    check('%sb %s: no link and no QR code are shown' % (key, what), pressed and not shown_links(env, links) and not has_qr(picture),
          'links shown: %s, QR code: %s' % (sorted(shown_links(env, links)), has_qr(picture)))
    dismiss(env, window)


def run(env):
    check('D0 the QR reader finds the three finder patterns of a drawn code and none in the same picture without them',
          has_qr(drawn_code()) and len(finder_patterns(drawn_code())) == 3 and not finder_patterns(drawn_code(finders=False)),
          (finder_patterns(drawn_code()), finder_patterns(drawn_code(finders=False))))
    service = FakeService()
    links = service.links()
    station = play_station(env, MIXED)
    window = env.launch(page=None)
    window.show_now()
    env.pump(1.5)
    layer = music(env)
    check('P0 a station with a library source plays and Now is shown (probe premise)',
          bool(env.controller.active) and window.current_page() == 'now' and layer.get('item') in {t['id'] for t in o6_env.TRACKS},
          (window.current_page(), layer))
    check('H1 Now shows a "Continue on phone" button while a station plays', button(env) is not None,
          sorted(t for t in texts(env) if len(t) < 40)[:40])

    # U: no service configured
    unavailable(env, window, 'U1', 'with no service configured', links)

    # H: the handoff
    configure(env, service)
    env.pump(.5)
    quiet = screenshot(env, window, 'o18s-before')
    pressed, before, layer, count = press(env, window, service)
    pressed_at = time.monotonic()
    wait(env, lambda: service.handoffs(count) and shown_links(env, links), LINK_S)
    arrived = time.monotonic() - pressed_at
    requests = service.handoffs(count)
    request = requests[0] if requests else {'raw': b'', 'headers': {}, 'path': ''}
    try:
        body = json.loads(request['raw'] or b'{}')
    except ValueError:
        body = {}
    check('H2 pressing it sends one POST /desktop/handoff with the desktop token in the Authorization header',
          pressed and len(requests) == 1 and request['headers'].get('authorization') == 'Bearer ' + DESKTOP_TOKEN
          and DESKTOP_TOKEN not in request['path'] and DESKTOP_TOKEN.encode() not in request['raw'],
          'pressed %s, %d handoff requests, authorization present: %s' % (pressed, len(requests), 'authorization' in request['headers']))
    item, position = (body.get('item') or {}) if isinstance(body.get('item'), dict) else {}, body.get('position')
    check('H3 the request names the playing item and its position within 3 s',
          item.get('id') == layer.get('item') and item.get('provider') == 'jellyfin' and isinstance(position, (int, float))
          and abs(position - float(layer.get('position') or 0)) <= POSITION_S,
          'sent item %r at %r; playing %r at %r' % (item, position, layer.get('item'), layer.get('position')))
    sources = (body.get('station') or {}).get('sources') if isinstance(body.get('station'), dict) else None
    library = isinstance(sources, list) and sources and all(
        isinstance(s, dict) and isinstance(s.get('reference'), dict) and s['reference'].get('provider') == 'jellyfin'
        and not s.get('url') and not s.get('resolver') for s in sources)
    check('H4a the request carries the station\'s library source and nothing else', library
          and sources[0]['reference'].get('id') == o6_env.ALBUMS[0]['id'] and (body.get('station') or {}).get('name') == MIXED['name'], sources)
    raw = request['raw'].decode('utf-8', 'replace').lower()
    leaked = [word for word in (YT_ID.lower(), 'youtube', 'twitch', 'jellyfin.example.test', 'token_file', '"settings"', 'probe-user') if word in raw]
    check('H4b the request names no local-only source, setting or account', bool(requests) and not leaked, leaked)
    check('H5a a link the service returned is shown as text within 5 s', bool(shown_links(env, links)) and arrived <= LINK_S,
          'after %.1f s the texts with a link were %r' % (arrived, sorted(t for t in texts(env) if '://' in t)[:5]))
    env.pump(1.)
    picture = screenshot(env, window, 'o18s-handoff')
    check('H5b a QR code is shown with it', has_qr(picture), '%d finder patterns in the screenshot o18s-handoff.png' % len(finder_patterns(picture)))
    check('H5c no QR code was on screen before the button was pressed', not has_qr(quiet), finder_patterns(quiet))
    words = ' \n '.join(texts(env) - before).lower()
    check('H6a both variants are offered as "Full" and "Music only"', re.search(r'\bmusic only\b', words) and re.search(r'\bfull\b', words),
          sorted(texts(env) - before)[:20])
    both = shown_links(env, links) == {'full', 'music'}
    chosen = choose(env, 'Music only')
    env.pump(.8)
    check('H6b choosing "Music only" shows the music-only link (or both links are shown)', both or (chosen and 'music' in shown_links(env, links)),
          'a "Music only" control was found: %s; links shown: %s' % (chosen, sorted(shown_links(env, links))))
    everything = ' \n '.join(texts(env)).lower()
    check('H7 the words say "same programme" and never "in sync"', 'same programme' in words and not re.search(r'in[ -]sync|synchron', everything),
          sorted(texts(env) - before)[:20])
    env.pump(2.)
    after = music(env)
    stopping = [entry for entry in env.commands() if entry[0] in STOPPING]
    check('H8 the desktop\'s music keeps playing and no session action stops, pauses or changes it',
          pressed and bool(env.controller.active) and after.get('item') == layer.get('item') and after.get('status') == layer.get('status')
          and float(after.get('position') or 0) >= float(layer.get('position') or 0) and not stopping,
          'session actions %r; music before %r, after %r' % (stopping, layer, after))
    # H9 covers the interval from the press until the dialog is dismissed (the line after it): while the dialog shows
    # the link, the handoff is the window's only request. Reading the handoff's state afterwards, on Now, is PHC
    # criterion 18 (docs/plans/listening-room-phone-continuation.md; its probe check G19 limits the window to the
    # handoff routes). Interpretation recorded 2026-12-11 on the PHC implementer's escalation; the check is unchanged.
    others = [(r['method'], r['path'].split('?', 1)[0]) for r in service.requests[count:] if r not in requests]
    check('H9 the window asked the service for nothing else', bool(requests) and not others, others)
    dismiss(env, window)

    # D: the service is down
    service.stop()
    unavailable(env, window, 'D1', 'with the service down', links)

    # L: nothing playing may leave this machine
    service = FakeService()
    service.mode = 'refuse'
    configure(env, service)
    env.start_station_room()
    window.show_now()
    env.pump(1.5)
    check('P1 a radio station plays and Now is shown (probe premise)',
          bool(env.controller.active) and window.current_page() == 'now' and 'somafm' in json.dumps(env.controller.snapshot().get('active')).lower(),
          music(env))
    unavailable(env, window, 'L1', 'with a station that may not leave this machine', service.links(), service)
    sent = b' '.join(r['raw'] + r['path'].encode() for r in service.requests).lower()
    check('L1c the service was told nothing about the local-only source', button(env) is not None and b'somafm' not in sent and b'groove' not in sent,
          'no "%s" button, so nothing was tried' % LABEL if button(env) is None else sent[:300])
    service.stop()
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
        (out / 'o18s-acceptance.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
        os._exit(1 if failed else 0)


main()
