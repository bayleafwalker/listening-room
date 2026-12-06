"""Probe "What you played" (Preferences > Recordings) with real GTK and the real controller.

Nothing touches the desktop session: the run re-executes itself on a private Xvfb and D-Bus, HOME/XDG_* live in a
temporary directory, and session commands go to an in-process controller with a fake backend.

  scripts/listening-dev.sh probe OUTDIR listening-o19h-history
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

parser = argparse.ArgumentParser()
parser.add_argument('--source', default=str(Path(__file__).resolve().parents[2] / 'src'))
parser.add_argument('--output', default='/tmp/listening-o19h-history')
args = parser.parse_args()

if 'DISPLAY' not in os.environ or os.environ.get('LISTENING_PROBE_ISOLATED') != '1':
    runtime = tempfile.mkdtemp(prefix='listening-history-runtime-')
    os.chmod(runtime, 0o700)
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS')}
    environment.update(XDG_RUNTIME_DIR=runtime, GDK_BACKEND='x11', GDK_DEBUG='no-portals', GSK_RENDERER='cairo',
                       LISTENING_PROBE_ISOLATED='1')
    command = ['xvfb-run', '-a', '-s', '-screen 0 1440x1000x24', 'dbus-run-session', sys.executable] + sys.argv
    try:
        sys.exit(subprocess.call(command, env=environment))
    finally:
        shutil.rmtree(runtime, ignore_errors=True)

sys.path.insert(0, str(Path(args.source).resolve()))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
output = Path(args.output)
output.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory(prefix='listening-history-') as folder:
    os.environ['HOME'] = folder
    for key, suffix in [('XDG_STATE_HOME', 'state'), ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
                        ('XDG_DATA_HOME', 'data')]:
        (Path(folder) / suffix).mkdir(mode=0o700)
        os.environ[key] = str(Path(folder) / suffix)
    os.environ['GTK_A11Y'] = 'none'

    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, GLib, Gtk

    import next_window
    import room_session
    import session_client
    import session_service
    from test_listening_session import FakeBackend
    from unittest.mock import patch

    FAILURES, LOG = [], []

    def check(label, ok, detail=''):
        print(('PASS ' if ok else 'FAIL ') + label + ((': ' + str(detail)) if detail and not ok else ''), flush=True)
        if not ok:
            FAILURES.append(label)

    controller = room_session.Controller(FakeBackend(), Path(folder) / 'controller')
    controller._home_action = lambda *_: None
    controller._route_preferred = lambda: None
    service = session_service.Service(controller)

    def request(action, arguments=None, *_args, **_kw):
        LOG.append(action)
        return service.execute(action, arguments or {})

    def played(mark, title, artist, at, by=None, **extra):
        fields = dict({'kind': 'track', 'title': title, 'artist': artist, 'album': None, 'genres': [], 'station': None,
                       'room': 'Midnight library', 'room_id': 'midnight-library', 'source_id': 'library',
                       'item': 'jellyfin:' + title, 'may_leave': True}, **extra)
        controller.history.record(fields, mark, at, by=by)

    now = time.time()
    played('chosen', 'Spiegel im Spiegel', 'Arvo Pärt', now - 86400 * 3)
    played('chosen', 'Für Alina', 'Arvo Pärt', now - 86400 * 2)
    played('chosen', 'Avril 14th', 'Aphex Twin', now - 7200)
    played('station', 'An Ending (Ascent)', 'Brian Eno', now - 3600, station='Late evening')
    played('other', 'Weightless', 'Marconi Union', now - 600, by='Claude Code')
    played('chosen', 'Xtal', 'Aphex Twin', now - 60)

    with patch.object(session_client, 'request', side_effect=request):
        app = next_window.NextApp()
        app.register(None)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        context = GLib.MainContext.default()

        def pump(seconds=.5):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                time.sleep(.01)

        def widgets(root):
            yield root
            child = root.get_first_child()
            while child:
                yield from widgets(child)
                child = child.get_next_sibling()

        def texts(root):
            return [value for widget in widgets(root) for getter in ('get_label', 'get_text', 'get_title', 'get_subtitle')
                    for value in [getattr(widget, getter, lambda: None)()] if isinstance(value, str) and value]

        def button(root, label, tooltip=None):
            return next((w for w in widgets(root) if isinstance(w, Gtk.Button) and w.get_label() == label
                         and (tooltip is None or w.get_tooltip_text() == tooltip)), None)

        def shot(name):
            from PIL import ImageGrab
            pump(.5)
            ImageGrab.grab(bbox=(0, 0, 1200, 800), xdisplay=os.environ['DISPLAY']).save(output / (name + '.png'))

        app.activate()
        pump(1.5)
        window = app.get_active_window()
        window.set_default_size(1200, 800)
        window.activate_action('win.preferences', None)
        pump(1.2)
        dialog = window.preferences
        mark = len(LOG)
        dialog.set_visible_page(dialog.pages['recordings'])
        pump(.6)
        check('showing Recordings reads no history', not [a for a in LOG[mark:] if a.startswith(('history', 'preferences'))])
        opener = next((w for w in widgets(dialog) if isinstance(w, Adw.ActionRow) and w.get_title() == 'What you played'), None)
        check('Recordings offers What you played', opener is not None)
        opener.button.emit('clicked')
        pump(1.2)
        seen = ' | '.join(texts(dialog))
        check('the inferred preferences are listed with their evidence count',
              'Arvo Pärt' in seen and 'Artist · chosen 2 times' in seen and 'Aphex Twin' in seen, seen[:600])
        check('artists that only a station or someone else played are not preferences',
              not any(w.get_title() in ('Brian Eno', 'Marconi Union') for w in widgets(dialog) if isinstance(w, Adw.ActionRow)))
        check('each play shows who started it',
              'Chosen by Claude Code' in seen and 'Played by Late evening' in seen and 'Chosen · Aphex Twin' in seen, seen[:900])
        check('the summary counts the marks', '4 chosen · 1 played by a station · 1 chosen by someone else' in seen)
        shot('history-1-open')

        button(dialog, 'Remove', 'Remove Arvo Pärt').emit('clicked')
        pump(1.2)
        seen = ' | '.join(texts(dialog))
        check('Remove switches a preference off and keeps it listed',
              'Artist · removed by you · chosen 2 times' in seen and controller.history.chosen_artists() == {'aphex twin'}, seen[:400])
        check('a removed preference offers Restore', button(dialog, 'Restore', 'Restore Arvo Pärt') is not None)
        shot('history-2-removed')

        row = next(w for w in widgets(dialog) if isinstance(w, Adw.ActionRow) and w.get_title() == 'Xtal')
        next(w for w in widgets(row) if isinstance(w, Gtk.DropDown)).set_selected(2)
        pump(1.2)
        seen = ' | '.join(texts(dialog))
        check('correcting who started a play changes the play and what is inferred',
              controller.history.listing(1)[0]['mark'] == 'other' and controller.history.chosen_artists() == set()
              and 'corrected by you' in seen, seen[:400])
        before = len(controller.history.plays)
        button(dialog, 'Forget', 'Forget this play of Weightless').emit('clicked')
        pump(1.2)
        check('Forget removes one play', len(controller.history.plays) == before - 1
              and 'Weightless' not in ' | '.join(texts(dialog)))
        check('nothing on the page starts or changes playback',
              set(LOG[mark:]) <= {'inspect', 'get', 'history.list', 'history.mark', 'history.forget', 'preferences.list',
                                  'preferences.correct', 'metadata.status', 'metadata.jobs', 'outputs', 'variants',
                                  'station.list', 'station.recent'}, sorted(set(LOG[mark:])))
        shot('history-3-corrected')
    controller.close()
    print('%d failed' % len(FAILURES))
    sys.exit(1 if FAILURES else 0)
