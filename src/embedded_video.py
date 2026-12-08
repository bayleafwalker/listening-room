"""The window's own video player: Watch plays here, in the main window or popped out.

One libmpv core lives in the GTK process for the life of the window. It listens on the private
socket ``$XDG_RUNTIME_DIR/listening-hub/video-window.sock`` with mpv's ordinary JSON IPC, so the
session controller starts, stops, seeks and reads it exactly as it drives a player unit
(``ambience``). Its frames come from mpv's software render API on a render thread, as
GdkMemoryTextures, into one ``VideoPaintable``. Any Gtk.Picture can show that paintable, so moving
the video between the main window and its own window moves only the paintable: the stream, its
decoder and its audio are untouched.

Nothing is drawn while no picture showing it is mapped on a visible surface: the render thread
then tells mpv to skip the frame (mpv keeps its timing and the audio plays on).

The session asks for a placement by setting ``user-data/listening/placement``; the player reports
what it does in ``user-data/listening/report`` (JSON: placement, rendering, frames, last_move),
which ``ambience.state('video')`` reads into the snapshot.
"""
import ctypes
import fcntl
import json
import os
import shutil
import threading
import time

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, GObject, Graphene, Gtk

import libmpv

PLACEMENTS = ('window', 'popped')
REPORT_SECONDS = .5          # how often the report property is refreshed while a video plays
GAP_SAMPLE_SECONDS = .4      # how long after a move the audio clock is compared with the wall clock
EXIT_WAIT_SECONDS = 5        # at exit, how long the players get to tear down before the process ends anyway
MAX_RENDER_WIDTH = 1920      # frames are drawn at the picture's pixel size, never above the video's own size


def enabled():
    return os.environ.get('LISTENING_EMBEDDED_VIDEO', '1') != '0'


def options(socket_path, mode='video'):
    """libmpv options: the standalone player window's, with the window as the video output. A vista
    (mode ``ambience``) is silent and loops."""
    result = {
        'vo': 'libmpv', 'idle': 'yes', 'keep-open': 'yes', 'config': 'no', 'terminal': 'no',
        'input-default-bindings': 'no', 'input-vo-keyboard': 'no', 'osc': 'no', 'osd-level': '0',
        'audio-client-name': 'ListeningRoomPicture', 'hwdec': 'auto-copy-safe', 'keepaspect': 'no',
        'vd-lavc-threads': '4', 'image-display-duration': 'inf', 'ytdl': 'yes',
        'ytdl-format': 'bestvideo[height<=1080]+bestaudio/best[height<=1080]/best',
        'input-ipc-server': str(socket_path),
    }
    if mode == 'ambience':
        result.update({'aid': 'no', 'mute': 'yes', 'loop-file': 'inf', 'audio-client-name': 'ListeningRoomVista',
                       'ytdl-format': 'bestvideo[height<=1080]/best[height<=1080]/best'})
    resolver = shutil.which('yt-dlp')
    if resolver:
        result['script-opts'] = 'ytdl_hook-ytdl_path=' + resolver
    return result


class VideoPaintable(GObject.Object, Gdk.Paintable):
    """The current frame. ``drawn`` is the size it was last asked to draw at (logical pixels)."""

    def __init__(self):
        super().__init__()
        self.texture = None
        self.size = (16, 9)
        self.drawn = None

    def show(self, texture):
        self.texture = texture
        self.invalidate_contents()

    def resize(self, width, height):
        if (width, height) != self.size and width > 0 and height > 0:
            self.size = (width, height)
            self.invalidate_size()

    def clear(self):
        self.texture = None
        self.invalidate_contents()

    def do_snapshot(self, snapshot, width, height):
        self.drawn = (width, height)
        rect = Graphene.Rect().init(0, 0, width, height)
        if self.texture is None:
            snapshot.append_color(Gdk.RGBA(red=0, green=0, blue=0, alpha=1), rect)
        else:
            snapshot.append_texture(self.texture, rect)

    def do_get_intrinsic_width(self):
        return self.size[0]

    def do_get_intrinsic_height(self):
        return self.size[1]

    def do_get_intrinsic_aspect_ratio(self):
        return self.size[0] / self.size[1]

    def do_get_flags(self):
        return 0


class EmbeddedPlayer(GObject.Object):
    """The libmpv core, its render thread and the paintable. Created and used on the GTK thread.

    Signals: ``changed`` (the state dict changed), ``placement`` (the session asked for a placement)."""

    __gsignals__ = {'changed': (GObject.SignalFlags.RUN_FIRST, None, ()),
                    'placement': (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self, runtime, mode='video'):
        super().__init__()
        self.mode = mode
        self.scene = None            # a vista Now's own scene shows (ambience), set by the session
        self.paintable = VideoPaintable()
        self.state = {'idle': True, 'pause': False, 'time-pos': None, 'duration': None, 'volume': 100.,
                      'mute': False, 'media-title': '', 'seekable': False, 'eof-reached': False}
        self.placement = 'window'
        self.rendered = 0            # frames the render thread drew
        self.shown = 0               # frames the GTK thread put on screen
        self.replaced = 0            # frames drawn but replaced by a newer one before the GTK thread showed them
        self.skipped = 0
        self.last_move = None
        self.visible = False         # a picture showing the paintable is mapped on a visible surface
        self._target = None          # (width, height) in device pixels, or None: skip frames
        self._redraw = False
        self._closing = False
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._pending = None
        self._drain_queued = False
        self._report_source = 0
        self._report_last = None
        self._entry = None
        self._processing = False
        self._dropped = 0
        self._drop_base = 0
        self._clock = None           # (time-pos, monotonic time it was seen), from the observed time-pos
        self._lockfile = None
        import ambience
        name = ambience.HOST_SOCKETS[mode][:-len('.sock')]
        lock = os.open(runtime / (name + '.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock)
            raise libmpv.Error('another window already hosts this player') from None
        self._lockfile = lock
        socket_path = runtime / ambience.HOST_SOCKETS[mode]
        socket_path.unlink(missing_ok=True)
        # The socket is served from the start; the session uses this player only once it says
        # user-data/listening/host=window, which is set after the renderer exists (a load before would lose the video).
        try:
            self.mpv = libmpv.Handle(options(socket_path, mode))
        except libmpv.Error:
            self._unlock()
            raise
        try:
            self._start()
        except BaseException:
            self.close()        # the core, the render thread and the lock go: nothing leaks from a failed start
            raise

    def _start(self):
        for name, kind in (('idle-active', bool), ('pause', bool), ('time-pos', float), ('duration', float),
                           ('volume', float), ('mute', bool), ('media-title', str), ('seekable', bool),
                           ('eof-reached', bool), ('dwidth', float), ('dheight', float),
                           ('user-data/listening/placement', str), ('user-data/listening/scene', str),
                           ('user-data/listening/epoch', str), ('frame-drop-count', float)):
            self.mpv.observe(name, kind)
        self.mpv.on_wakeup(self._wakeup)
        ready = threading.Event()
        self._error = None
        self._thread = threading.Thread(target=self._render_loop, args=(ready,), name='embedded-video', daemon=True)
        self._thread.start()
        ready.wait(5)
        if self._error or not ready.is_set():
            raise libmpv.Error(self._error or 'the video renderer did not start')
        self._publish()
        self.mpv.set_async('user-data/listening/host', 'window')

    # ---- render thread ---------------------------------------------------------------------

    def _render_loop(self, ready):
        try:
            renderer = libmpv.SoftwareRenderer(self.mpv, self._wake.set)
        except libmpv.Error as error:
            self._error = str(error)
            ready.set()
            return
        ready.set()
        buffer, capacity = None, 0
        try:
            while True:
                self._wake.wait()
                self._wake.clear()
                if self._closing:
                    break
                due = renderer.frame_due()
                with self._lock:
                    target, redraw, self._redraw = self._target, self._redraw, False
                if not due and not (redraw and target):
                    continue
                if target is None:
                    renderer.skip()
                    self.skipped += 1
                    continue
                width, height = target
                stride = (width * 4 + 63) // 64 * 64
                if capacity < stride * height + 64:
                    capacity = stride * height + 64
                    buffer = (ctypes.c_uint8 * capacity)()
                renderer.render(width, height, buffer, stride)
                # The buffer is reused, so the texture needs its own bytes. PyGObject takes a bytes object without
                # a Python-level walk; any other buffer is converted element by element (seconds a frame at 1080p).
                data = GLib.Bytes.new(ctypes.string_at(buffer, stride * height))
                texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8X8, data, stride)
                with self._lock:
                    self.rendered += 1
                    queued, self._pending = self._pending is not None, texture
                    if queued:
                        self.replaced += 1      # the GTK thread never showed the one before: a dropped frame
                if not queued:
                    GLib.idle_add(self._show, priority=GLib.PRIORITY_DEFAULT)
        except libmpv.Error:
            pass
        finally:
            renderer.free()

    def _show(self):
        with self._lock:
            texture, self._pending = self._pending, None
        if texture is not None and not self._closing and self.visible:
            self.paintable.show(texture)
            self.shown += 1
        elif texture is not None:
            with self._lock:
                self.replaced += 1      # drawn, then hidden or closed before it could show: a dropped frame
        return False

    # ---- GTK thread --------------------------------------------------------------------------

    def set_target(self, visible, size):
        """What the render thread draws: ``size`` (device pixels) while visible, else nothing."""
        target = None
        if visible and size:
            width, height = size
            video_w, video_h = self.paintable.size
            if video_w > 16:
                scale = min(1., video_w / max(width, 1), video_h / max(height, 1), MAX_RENDER_WIDTH / max(width, 1))
                width, height = width * scale, height * scale
            target = (max(16, int(round(width))) & ~1, max(16, int(round(height))) & ~1)
        changed = (bool(target) != self.visible)
        self.visible = bool(target)
        with self._lock:
            if target != self._target:
                self._target, self._redraw = target, True
                self._wake.set()
        if changed:
            self._publish()

    def _wakeup(self):
        with self._lock:
            if self._drain_queued:
                return
            self._drain_queued = True
        GLib.idle_add(self._drain)

    def _drain(self):
        with self._lock:
            self._drain_queued = False
        if self._closing:
            return False
        self._process()
        return False

    def _process(self):
        """Handle every pending event. Nothing here waits for mpv's core: the GTK thread never blocks on playback."""
        if self._processing or self._closing:
            return
        self._processing = True
        try:
            self._process_events()
        finally:
            self._processing = False

    def _process_events(self):
        changed = False
        for kind, value in self.mpv.events():
            if kind == 'property':
                name, value = value
                if name == 'user-data/listening/placement':
                    try:
                        value = json.loads(value)      # user data reads back as JSON text
                    except (TypeError, ValueError):
                        pass
                    if value in PLACEMENTS and value != self.placement:
                        self.emit('placement', value)
                    continue
                if name == 'user-data/listening/scene':
                    try:
                        value = json.loads(value) if value else None
                        if isinstance(value, str):      # the session sets JSON text; it reads back quoted
                            value = json.loads(value)
                    except (TypeError, ValueError):
                        value = None
                    value = value if isinstance(value, dict) and value.get('url') else None
                    if value != self.scene:
                        self.scene = value
                        changed = True
                    continue
                if name == 'user-data/listening/epoch':
                    try:
                        value = json.loads(value) if value else None
                    except (TypeError, ValueError):
                        pass
                    if value != self._entry:     # the session starts a new entry: counters are per video
                        self._entry = value
                        self._reset_counts()
                        changed = True
                    continue
                if name == 'frame-drop-count':
                    self._dropped = int(value or 0)
                    if self._dropped < self._drop_base:
                        self._drop_base = 0     # mpv started counting again (a new file): count from zero
                    continue
                if name == 'time-pos':
                    self._clock = (value, time.monotonic()) if value is not None else None
                if name in ('dwidth', 'dheight'):
                    if value:
                        width, height = self.paintable.size
                        size = (int(value), height) if name == 'dwidth' else (width, int(value))
                        if size != (width, height):
                            self.paintable.resize(*size)
                            changed = True
                    continue
                key = 'idle' if name == 'idle-active' else name
                if self.state.get(key) != value:
                    if key == 'time-pos' and value is not None and self.state.get(key) is not None \
                            and abs(value - self.state[key]) < .25:
                        self.state[key] = value
                        continue
                    self.state[key] = value
                    changed = True
            elif kind == 'start-file':
                self._reset_counts()
                self.paintable.clear()
                changed = True
        if changed:
            if self.state['idle']:
                self.paintable.clear()
            self._schedule_reports()
            self.emit('changed')

    def _reset_counts(self):
        with self._lock:
            self.rendered = self.shown = self.replaced = self.skipped = 0
        self._drop_base = self._dropped     # mpv's own count runs on across entries
        self.last_move = None

    def _schedule_reports(self):
        playing = not self.state['idle']
        if playing and not self._report_source:
            self._report_source = GLib.timeout_add(int(REPORT_SECONDS * 1000), self._report_tick)
        elif not playing and self._report_source:
            GLib.source_remove(self._report_source)
            self._report_source = 0
        self._publish()

    def _report_tick(self):
        self._publish()
        return True

    def _publish(self):
        if self._closing:
            return
        # ``entry`` names the session's epoch these counts belong to: a report from before a new entry is
        # never read as the new one's (ambience compares it), and nothing here drains events.
        with self._lock:
            dropped = self.replaced + max(0, self._dropped - self._drop_base)
            frames = {'shown': self.shown, 'dropped': dropped, 'rendered': self.rendered, 'skipped': self.skipped}
        report = {'placement': self.placement, 'rendering': self.visible and not self.state['idle'],
                  'frames': frames, 'last_move': self.last_move, 'entry': self._entry}
        if report != self._report_last:
            self._report_last = report
            try:
                self.mpv.set_async('user-data/listening/report', json.dumps(report))
            except libmpv.Error:
                pass

    def move(self, placement):
        """Record a move to ``placement`` (the caller moved the paintable) and measure what it cost: the
        position before and after and how far playback fell behind the wall clock across it. Only observed
        values are read: the GTK thread never waits for mpv's core."""
        if placement not in PLACEMENTS or placement == self.placement:
            return
        before, self.placement = self.placement, placement     # reported in ``report``; the session owns the request
        if self.state['idle']:
            self._publish()
            return
        position = self._position()
        paused = bool(self.state.get('pause'))
        started = time.monotonic()
        report = {'from': before, 'to': placement, 'restarted': False, 'audio_gap_ms': 0, 'position_shift_s': 0.}
        self.last_move = report

        def measure():
            if self._closing or self.last_move is not report:
                return False
            elapsed = time.monotonic() - started
            now_position = self._position()
            playing = not paused and not self.state.get('pause')
            if position is not None and now_position is not None:
                expected = elapsed if playing else 0.
                report['position_shift_s'] = round(now_position - position - expected, 3)
                if playing:     # time-pos follows the audio clock: what it fell behind is the gap
                    report['audio_gap_ms'] = max(0, int(round((elapsed - (now_position - position)) * 1000)))
            self._report_last = None
            self._publish()
            return False
        GLib.timeout_add(int(GAP_SAMPLE_SECONDS * 1000), measure)
        self._report_last = None
        self._publish()

    def _position(self):
        """The playback position now, from the last observed time-pos (moved on by the time since, when playing)."""
        if self._clock is None:
            return None
        position, seen = self._clock
        return position + (time.monotonic() - seen if not self.state.get('pause') else 0.)

    def command(self, *args):
        if self._closing:
            return
        try:
            self.mpv.command_async(*args)
        except libmpv.Error:
            pass

    def toggle_pause(self):
        self.command('cycle', 'pause')

    def seek(self, seconds):
        self.command('seek', '%.3f' % max(0., seconds), 'absolute')

    def set_volume(self, value):
        if self._closing:
            return
        try:
            self.mpv.set_async('volume', '%.1f' % float(value))
        except libmpv.Error:
            pass

    def close(self):
        if self._closing:
            return
        self._closing = True
        if self._report_source:
            GLib.source_remove(self._report_source)
            self._report_source = 0
        self._wake.set()
        # Off the GTK thread: the core is destroyed only after the render thread (and its render context) ended;
        # libmpv forbids destroying a core whose render context lives. A core stuck opening a stream only delays it.
        self._teardown = threading.Thread(target=self._finish, name='embedded-video-close', daemon=True)
        self._teardown.start()

    def _finish(self):
        thread = getattr(self, '_thread', None)
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        mpv = getattr(self, 'mpv', None)
        if mpv is not None:
            mpv.destroy()       # stops the video and its audio; the socket goes with it
        self._unlock()

    def wait_closed(self, seconds=None):
        """True once close() finished tearing down (the core destroyed, the lock released)."""
        teardown = getattr(self, '_teardown', None)
        if teardown is not None:
            teardown.join(seconds)
            return not teardown.is_alive()
        return self._closing

    def _unlock(self):
        if self._lockfile is not None:
            os.close(self._lockfile)
            self._lockfile = None


_players = []


def _close_all():
    """At exit, before the interpreter goes: mpv's threads must not call back into a finalizing Python."""
    for player in list(_players):
        player.close()
    deadline = time.monotonic() + EXIT_WAIT_SECONDS
    for player in list(_players):
        # A core that will not stop in time is left to the process's exit (never destroyed under a live renderer).
        player.wait_closed(max(0., deadline - time.monotonic()))


import atexit  # noqa: E402
atexit.register(_close_all)


def create(mode='video'):
    """The window's player for Watch (``video``) or a vista (``ambience``), or None (no runtime
    directory, no libmpv, or another window hosts it)."""
    if not enabled():
        return None
    try:
        import ambience
        runtime = ambience._runtime()
        player = EmbeddedPlayer(runtime, mode)
    except (libmpv.Unavailable, libmpv.Error, OSError, ValueError) as error:
        print('listening-room: video plays in a separate window (%s)' % error, flush=True)
        return None
    _players.append(player)
    return player
