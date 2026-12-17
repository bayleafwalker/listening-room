"""Watch: a YouTube video with sound, in the main window or popped out into its own window.

The controller's ``video`` action plays it (ambience mode ``video``) and pauses the room's Music and
Ambience the way Quiet does. When the window runs, the video plays in the window's own player
(``embedded_video``): Now shows it above the room's title with its controls (Play/Pause, Seek,
Volume, Pop out, Stop), and Pop out (Ctrl+Shift+P) moves the same playback into a window of its own;
Bring back, or closing that window, moves it back. Every move goes through the session's
``video placement`` action, which remembers it as the ``video_placement`` setting.

This module also owns the "Watching · title" chip with Stop watching on Now, and the Resume offer
once the video stops. Resume is never automatic; it is a toast button the listener presses.
"""
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gdk, Gtk

import embedded_video
from next_widgets import icon_button, label, name_it

VISIBILITY_MS = 500     # how often a playing video re-checks where it shows and at what size

CSS = '''
.next .video-stage { margin-bottom: 4px; }
.next .video-picture { background: #000000; box-shadow: 0 12px 36px rgba(0,0,0,.45); }
.next .video-controls { background: rgba(18,18,22,.62); border-radius: 24px; border: 1px solid rgba(255,255,255,.14);
                        padding: 4px 8px 4px 4px; }
.next .video-controls button.circular { min-width: 40px; min-height: 40px; padding: 0; }
.next .video-time { font-feature-settings: "tnum"; color: rgba(255,255,255,.82); font-size: 13px; }
.next .video-away { color: rgba(255,255,255,.82); font-size: 15px; }
window.next.video-window { background: #000000; }
'''


def clock(seconds):
    if seconds is None or seconds < 0:
        return '0:00'
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return ('%d:%02d:%02d' % (hours, rest // 60, rest % 60)) if hours else ('%d:%02d' % (rest // 60, rest % 60))


def on_screen(picture):
    """True when ``picture`` is mapped on a toplevel that is neither minimized nor suspended."""
    if not picture.get_mapped() or picture.get_paintable() is None:
        return False
    native = picture.get_native()
    surface = native.get_surface() if native is not None else None
    return not (isinstance(surface, Gdk.Toplevel)
                and surface.get_state() & (Gdk.ToplevelState.SUSPENDED | Gdk.ToplevelState.MINIMIZED))


def target(picture, video_size, playing):
    """(visible, device-pixel size) for a player's render thread: what ``picture`` shows the video at."""
    if not playing or not on_screen(picture):
        return False, None
    native = picture.get_native()
    surface = native.get_surface() if native is not None else None
    width, height = picture.get_width(), picture.get_height()
    video_w, video_h = video_size
    fit = min(width / video_w, height / video_h) if video_w and video_h else 0
    scale = surface.get_scale() if surface is not None else picture.get_scale_factor()
    size = (video_w * fit * scale, video_h * fit * scale) if fit > 0 else None
    return size is not None, size


class VideoControls(Gtk.Box):
    """Play/Pause, the seek bar with the times, Volume, Pop out (Bring back) and Stop, for one surface."""

    def __init__(self, watching):
        super().__init__(spacing=8, valign=Gtk.Align.CENTER)
        self.add_css_class('video-controls')
        self.watching = watching
        self.updating = False
        self.seeking = 0
        self.play = icon_button('media-playback-pause-symbolic', 'Pause', watching.toggle_pause, ['circular', 'flat'])
        self.append(self.play)
        self.elapsed = label('0:00', ['video-time'])
        self.append(self.elapsed)
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seek.set_hexpand(True)
        self.seek.set_draw_value(False)
        self.seek.add_css_class('volume-scale')
        name_it(self.seek, 'Seek')
        self.seek.connect('value-changed', self.seek_changed)
        self.append(self.seek)
        self.duration = label('0:00', ['video-time'])
        self.append(self.duration)
        self.append(Gtk.Image(icon_name='audio-volume-high-symbolic', margin_start=6))
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_size_request(110, -1)
        self.volume.set_draw_value(False)
        self.volume.add_css_class('volume-scale')
        self.volume.get_adjustment().set_page_increment(5)
        name_it(self.volume, 'Volume')
        self.volume.connect('value-changed', self.volume_changed)
        self.append(self.volume)
        self.pop = Gtk.Button(label='Pop out', valign=Gtk.Align.CENTER, margin_start=6)
        self.pop.add_css_class('pill')
        self.pop.add_css_class('flat')
        self.pop.set_tooltip_text('Pop out (Ctrl+Shift+P)')
        self.pop.connect('clicked', lambda *_: watching.toggle_placement())
        self.append(self.pop)
        self.stop = icon_button('media-playback-stop-symbolic', 'Stop', watching.stop, ['circular', 'flat'])
        self.append(self.stop)

    def update(self, state, placement):
        self.updating = True
        try:
            paused = bool(state.get('pause'))
            self.play.set_icon_name('media-playback-start-symbolic' if paused else 'media-playback-pause-symbolic')
            name_it(self.play, 'Play' if paused else 'Pause')
            duration = state.get('duration') or 0
            position = state.get('time-pos') or 0
            self.seek.set_sensitive(bool(state.get('seekable')) and duration > 0)
            if not self.seeking:
                self.seek.set_range(0, max(duration, 1))
                self.seek.set_value(min(position, max(duration, 1)))
            self.elapsed.set_text(clock(position))
            self.duration.set_text(clock(duration))
            if abs(self.volume.get_value() - (state.get('volume') or 0)) >= 1:
                self.volume.set_value(state.get('volume') or 0)
            popped = placement == 'popped'
            self.pop.set_label('Bring back' if popped else 'Pop out')
            self.pop.set_tooltip_text(('Bring back' if popped else 'Pop out') + ' (Ctrl+Shift+P)')
        finally:
            self.updating = False

    def seek_changed(self, scale):
        if self.updating:
            return
        # A drag sends one seek when it settles, not one per pixel.
        if self.seeking:
            GLib.source_remove(self.seeking)
        self.seeking = GLib.timeout_add(150, self._seek_now)

    def _seek_now(self):
        self.seeking = 0
        self.watching.seek(self.seek.get_value())
        return False

    def volume_changed(self, scale):
        if not self.updating:
            self.watching.set_volume(scale.get_value())


class VideoWindow(Gtk.Window):
    """The popped-out video: the same picture and controls in a window of its own."""

    def __init__(self, watching, title='Video'):
        super().__init__(application=watching.window.get_application(), title=title, default_width=960,
                         default_height=600)
        self.add_css_class('next')
        self.add_css_class('video-window')
        self.watching = watching
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, vexpand=True)
        name_it(self.picture, title)
        box.append(self.picture)
        self.controls = VideoControls(watching)
        self.controls.set_margin_start(12)
        self.controls.set_margin_end(12)
        self.controls.set_margin_top(10)
        self.controls.set_margin_bottom(12)
        box.append(self.controls)
        self.set_child(box)
        shortcuts = Gtk.ShortcutController(scope=Gtk.ShortcutScope.GLOBAL)
        # Pop out's key comes from the window's one shortcut table, so the popped window answers the same key.
        for accel in watching.window.shortcut_accels('win.')['video-pop']:
            shortcuts.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(accel),
                                                    Gtk.CallbackAction.new(lambda *_: watching.toggle_placement() or True)))
        shortcuts.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string('space'),
                                                Gtk.CallbackAction.new(lambda *_: watching.toggle_pause() or True)))
        self.add_controller(shortcuts)
        for widget in (self.picture, self):
            widget.connect('map', lambda *_: watching.refresh_target())
            widget.connect('unmap', lambda *_: watching.refresh_target())
        self.connect('close-request', lambda *_: watching.popped_closed())


class Watching:
    """Owns Watch on the window side: the chip, the in-window stage, the popped window and the player."""

    def __init__(self, window):
        self.window = window
        self.shown = None          # the video the chip shows (a snapshot ``video``), or None
        self.error = None          # the last ``errors.video`` already said
        self.alone = False         # Now shows the video with no room behind it
        self.player = None         # the window's own player (embedded_video), once started
        self.placement = 'window'
        self.popped = None         # the VideoWindow while popped out
        self.inhibit = 0
        self.visibility = 0
        self.closed = False
        self.chip = Gtk.Box(spacing=6, halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        self.chip.add_css_class('watching-chip')
        self.text = label('', ['source-chip'], ellipsize=True)
        self.text.set_max_width_chars(48)
        self.chip.append(self.text)
        self.stop_button = Gtk.Button(label='Stop watching', valign=Gtk.Align.CENTER)
        self.stop_button.add_css_class('pill')
        self.stop_button.connect('clicked', lambda *_: self.stop())
        self.chip.append(self.stop_button)
        self.chip.set_visible(False)
        # Now's stage: the picture (hidden while popped out), a line saying where it plays, and the controls.
        self.stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True, visible=False)
        self.stage.add_css_class('video-stage')
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, vexpand=True)
        self.picture.add_css_class('video-picture')
        self.picture.set_halign(Gtk.Align.CENTER)
        name_it(self.picture, 'Video')
        self.stage.append(self.picture)
        self.away = label('Playing in its own window', ['video-away'], xalign=.5)
        self.away.set_valign(Gtk.Align.END)
        self.away.set_vexpand(True)
        self.away.set_visible(False)
        self.stage.append(self.away)
        self.controls = VideoControls(self)
        self.controls.set_halign(Gtk.Align.CENTER)
        self.controls.set_size_request(560, -1)
        self.stage.append(self.controls)
        for widget in (self.picture, window):
            widget.connect('map', lambda *_: self.refresh_target())
            widget.connect('unmap', lambda *_: self.refresh_target())
        window.connect('notify::visible', lambda *_: self.refresh_target())
        GLib.idle_add(self.start_player)

    # ---- the player ----------------------------------------------------------------------

    def start_player(self):
        if self.closed or self.player is not None:
            return False
        self.player = embedded_video.create()
        if self.player is not None:
            self.picture.set_paintable(self.player.paintable)
            self.player.connect('changed', lambda *_: self.player_changed())
            self.player.connect('placement', lambda _player, where: self.apply(where))
        return False

    def playing(self):
        return self.player is not None and not self.player.state['idle']

    def player_changed(self):
        state = self.player.state
        active = not state['idle']
        self.stage.set_visible(active)
        if not active and self.popped is not None:
            self._close_popped()        # stopped or ended: the popped window goes, the placement stays
        if active:
            self.controls.update(state, self.placement)
            if self.popped is not None:
                self.popped.controls.update(state, self.placement)
                self.popped.set_title('Video · ' + (state.get('media-title') or 'Watch'))
            if self.placement == 'popped' and self.popped is None:
                self.apply('popped')
            if not self.visibility:
                self.visibility = GLib.timeout_add(VISIBILITY_MS, self._visibility_tick)
        elif self.visibility:
            GLib.source_remove(self.visibility)
            self.visibility = 0
        self._inhibit(active and not state.get('pause'))
        self.refresh_target()

    def _visibility_tick(self):
        self.refresh_target()
        return True

    def _inhibit(self, on):
        application = self.window.get_application()
        if application is None:
            return
        if on and not self.inhibit:
            self.inhibit = application.inhibit(self.window, Gtk.ApplicationInhibitFlags.IDLE, 'Watching a video')
        elif not on and self.inhibit:
            application.uninhibit(self.inhibit)
            self.inhibit = 0

    def refresh_target(self):
        """Tell the render thread whether a surface shows the video, and at what pixel size."""
        if self.player is None or self.closed:
            return
        picture = self.popped.picture if self.popped is not None else self.picture
        self.player.set_target(*target(picture, self.player.paintable.size, self.playing()))

    # ---- placement -----------------------------------------------------------------------

    def toggle_placement(self):
        """Pop out or Bring back (the button and Ctrl+Shift+P): the session moves it and remembers the choice."""
        if not self.playing() and not self.shown:
            self.window.toast('No video is playing')
            return
        # The session is the only one that asks for a placement: the window moves when its request arrives
        # (user-data/listening/placement), so two quick presses toggle twice and never bounce.
        self.window.command('video', {'action': 'placement', 'placement': 'toggle'}, urgent=True)

    def apply(self, placement):
        """Show the video where ``placement`` says: the same paintable, so the playback never stops."""
        if placement not in embedded_video.PLACEMENTS or self.closed:
            return
        self.placement = placement
        player = self.player
        if player is None:
            return
        if placement == 'popped' and self.playing():
            if self.popped is None:
                self.popped = VideoWindow(self)
            self.picture.set_paintable(None)
            self.popped.picture.set_paintable(player.paintable)
            self.popped.set_title('Video · ' + (player.state.get('media-title') or 'Watch'))
            self.popped.present()
        else:
            self.picture.set_paintable(player.paintable)
            self._close_popped()
        popped = placement == 'popped' and self.popped is not None
        self.picture.set_visible(not popped)
        self.away.set_visible(popped)
        player.move(placement)
        self.controls.update(player.state, placement)
        if self.popped is not None:
            self.popped.controls.update(player.state, placement)
        if self.alone and self.shown:
            self.render_without_room(self.window.snapshot or {}, self.shown)
        self.refresh_target()

    def popped_closed(self):
        """Closing the popped window brings the video back into the main window; it keeps playing."""
        if self.popped is None:
            return False
        self.apply('window')
        if self.playing():
            self.window.command('video', {'action': 'placement', 'placement': 'window'}, urgent=True)
            if not self.window.get_visible():
                self.window.present()
        return False

    def _close_popped(self):
        popped, self.popped = self.popped, None
        if popped is not None:
            popped.picture.set_paintable(None)
            popped.destroy()

    # ---- transport -----------------------------------------------------------------------

    def toggle_pause(self):
        if self.player is not None:
            self.player.toggle_pause()

    def seek(self, seconds):
        self.window.command('video', {'action': 'seek', 'position': float(seconds)}, urgent=True, quiet=True)

    def set_volume(self, value):
        if self.player is not None:
            self.player.set_volume(value)

    # ---- actions -------------------------------------------------------------------------

    def watch(self, item):
        """Play ``item`` (a YouTube row or link). Returns the command's Ticket."""
        url = (item or {}).get('url') or ''
        name = (item or {}).get('name') or 'YouTube video'
        room = (self.window.snapshot or {}).get('active')
        ticket = self.window.command('video', {'action': 'start', 'url': url, 'name': name})
        if room:
            # The room pauses; Now says so, with Stop watching.
            self.window.show_page('now')
            self.window.toast('Watching %s. %s is paused.' % (name, room.get('name') or 'The room'))
        else:
            # Nothing else changes; Now carries the video and Stop watching when the listener goes there.
            self.window.toast('Watching ' + name, 'Show in Now', self.window.show_now)
        return ticket

    def stop(self):
        return self.window.command('video', {'action': 'stop'}, urgent=True)

    def close(self):
        """The window is closing for good: the player and its popped window go with it."""
        self.closed = True
        if self.visibility:
            GLib.source_remove(self.visibility)
            self.visibility = 0
        self._inhibit(False)
        self._close_popped()
        if self.player is not None:
            self.player.close()

    # ---- snapshot ------------------------------------------------------------------------

    def update(self, snapshot):
        snapshot = snapshot or {}
        video = snapshot.get('video') if isinstance(snapshot.get('video'), dict) else None
        before, self.shown = self.shown, video
        self.chip.set_visible(bool(video))
        if video:
            self.text.set_text('Watching · ' + (video.get('name') or 'YouTube video')
                               + (' · Paused' if video.get('status') == 'Paused' else ''))
            self.text.set_tooltip_text(video.get('name') or '')
            if video.get('placement') in embedded_video.PLACEMENTS and video['placement'] != self.placement \
                    and self.player is None:
                self.placement = video['placement']
        self.render_without_room(snapshot, video)
        error = (snapshot.get('errors') or {}).get('video')
        if error and error != self.error:
            self.window.error_toast(error)
        self.error = error
        if before and not video:
            self.stopped(snapshot)

    def render_without_room(self, snapshot, video):
        """Now while a video plays with no room: the chip and Stop watching, and no room controls."""
        window = self.window
        alone = bool(video) and not snapshot.get('active') and not window.pending
        window.controls.set_visible(not alone)
        if not alone:
            if self.alone and window.current_page() == 'now' and not snapshot.get('active'):
                window.show_rooms()           # the video stopped and there is no room to show
            self.alone = False
            return
        self.alone = True
        window.chip.set_visible(False)
        window.changed_chip.set_visible(False)
        window.choose_scene.set_visible(False)
        window.room_name.set_text(video.get('name') or 'YouTube video')
        if self.player is None:
            where = 'in its own window'
        else:
            where = 'in its own window' if self.placement == 'popped' else 'here'
        window.now_line.set_text('Playing with sound %s. No room is playing.' % where)
        window.now_detail.set_visible(False)
        # Nothing of the last room stays behind the video's chip: no scene art, no room accent.
        window.scene.show_room({'still': None, 'poster': None, 'loop': None}, False)
        window.apply_accent(None)

    def stopped(self, snapshot):
        """The video stopped (window closed, video ended or Stop watching): offer Resume, never resume."""
        room = snapshot.get('active')
        offer = snapshot.get('resume_offer')
        if not room or not offer or offer.get('session_id') != room.get('id'):
            return
        name = room.get('name') or 'the room'
        self.window.toast('Resume %s?' % name, 'Resume', lambda: self.window.command('resume'))
