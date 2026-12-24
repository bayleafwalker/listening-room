"""The picture layer's vista in the main window, or popped out into a window of its own.

A vista never opens a separate player window while the app window runs. The window hosts the vista's
player (``embedded_video`` in mode ``ambience``, socket ``ambience-window.sock``), and the session's
picture layer plays through it:

* A local vista is Now's own scene: Now already decodes that loop (``next_widgets.shared_loop``), so
  the session only marks it (``user-data/listening/scene``) and nothing decodes it a second time.
  Pop out moves the same loop paintable into a "Vista · name" window.
* A vista from a link has no scene loop: the vista's player decodes it, Now shows it above the room's
  title like Watch, and Pop out moves that paintable.

Both have the same controls (Play/Pause, Seek, Volume (a vista is silent), Pop out / Bring back, Stop).
Pop out and Bring back go through the session's ``video placement`` action (it moves the vista when
no video plays), remembered as the ``video_placement`` setting Watch uses too; closing the popped window brings the vista back and keeps it playing.
The picture layer's Hyprland placement (Workspace 9, Here, On top, Small) places the popped window.
"""
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

import embedded_video
import next_model as model
import pixel_catalogue
from next_watching import VISIBILITY_MS, VideoControls, VideoWindow, on_screen, target
from next_widgets import label, name_it, shared_loop, texture_for

IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif', '.heic'}


class Vista:
    """Owns the vista on the window side: its player, Now's controls and stage, and the popped window."""

    def __init__(self, window):
        self.window = window
        self.player = None
        self.placement = 'window'
        self.popped = None
        self.closed = False
        self.loop = None            # the shared loop the popped window shows for a scene vista
        self.visibility = 0
        self.stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, visible=False)
        self.stage.add_css_class('video-stage')
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, vexpand=True)
        self.picture.add_css_class('video-picture')
        self.picture.set_halign(Gtk.Align.CENTER)
        name_it(self.picture, 'Vista')
        self.stage.append(self.picture)
        self.away = label('Vista showing in its own window', ['video-away'], xalign=.5)
        self.away.set_visible(False)
        self.stage.append(self.away)
        self.controls = self._controls()
        self.controls.set_halign(Gtk.Align.CENTER)
        self.controls.set_size_request(560, -1)
        self.stage.append(self.controls)
        for widget in (self.picture, window):
            widget.connect('map', lambda *_: self.refresh_target())
            widget.connect('unmap', lambda *_: self.refresh_target())
        GLib.idle_add(self.start_player)

    def _controls(self):
        controls = VideoControls(self)
        controls.volume.set_sensitive(False)
        controls.volume.set_tooltip_text('Volume: a vista has no sound')
        return controls

    def start_player(self):
        if self.closed or self.player is not None:
            return False
        self.player = embedded_video.create('ambience')
        if self.player is not None:
            self.player.connect('changed', lambda *_: self.player_changed())
            self.player.connect('placement', lambda _player, where: self.apply(where))
        return False

    # ---- state ---------------------------------------------------------------------------

    @property
    def scene(self):
        return self.player.scene if self.player is not None else None

    def playing(self):
        return self.player is not None and (self.scene is not None or not self.player.state['idle'])

    def state(self):
        """The controls' state: the player's for a link, the scene loop's for a scene vista."""
        scene = self.scene
        if scene is None:
            return self.player.state
        media = self._scene_media()
        duration = media.get_duration() / 1e6 if media is not None else 0
        return {'idle': False, 'pause': bool(scene.get('paused')), 'media-title': scene.get('name') or 'Vista',
                'time-pos': media.get_timestamp() / 1e6 if media is not None else 0, 'duration': duration,
                'seekable': media is not None and media.is_seekable(), 'volume': 0}

    def _scene_media(self):
        loop = self._scene_loop()
        return loop.media if loop is not None else None

    def _scene_loop(self):
        """Now's loop for the scene vista (the same one Now plays), or None for a still or reduced motion."""
        scene = self.scene
        if scene is None:
            return None
        now = self.window.scene
        if pixel_catalogue.focal(scene['url']):
            # A local image normally means a still. For a registered plate, share
            # exactly Now's live clock, including its reduced-motion/error fallback.
            if now.key and now.key[1] == scene['url']:
                return now.loop
            return None
        if Path(scene['url']).suffix.lower() in IMAGE_SUFFIXES:
            return None
        if now.loop is not None:
            return now.loop
        if not model.motion_allowed(self.window.snapshot or {}, self.window.system_animations):
            return None
        return shared_loop(scene['url'])

    def title(self):
        return 'Vista · ' + (self.state().get('media-title') or 'Vista')

    # ---- the player and Now ----------------------------------------------------------------

    def player_changed(self):
        if self.closed:
            return
        active = self.playing()
        scene = self.scene
        self.stage.set_visible(active)
        self.picture.set_visible(active and scene is None and self.placement != 'popped')
        self.stage.set_vexpand(active and scene is None)
        self.window.scene.hold(bool(scene and scene.get('paused')))
        self.window.scene.lend(bool(scene) and self.popped is not None)
        if not active:
            self._close_popped()        # stopped: the popped window goes, the placement stays
        else:
            if self.placement == 'popped' and self.popped is None:
                self.apply('popped')
            elif self.popped is not None:
                self._show_popped()
            self._update_controls()
            if not self.visibility:
                self.visibility = GLib.timeout_add(VISIBILITY_MS, self._tick)
        if not active and self.visibility:
            GLib.source_remove(self.visibility)
            self.visibility = 0
        if scene is None and active and self.picture.get_paintable() is None and self.popped is None:
            self.picture.set_paintable(self.player.paintable)
        self.refresh_target()

    def _tick(self):
        self._update_controls()
        self.refresh_target()
        return True

    def _update_controls(self):
        if not self.playing():
            return
        state = self.state()
        self.controls.update(state, self.placement)
        if self.popped is not None:
            self.popped.controls.update(state, self.placement)
            self.popped.set_title(self.title())

    def refresh_target(self):
        """Draw only what is on screen: the link player's frames, or the popped scene loop."""
        if self.player is None or self.closed:
            return
        if self.scene is None:
            picture = self.popped.picture if self.popped is not None else self.picture
            self.player.set_target(*target(picture, self.player.paintable.size, self.playing()))
            self._want_loop(None)
            return
        self.player.set_target(False, None)
        paused = bool(self.scene.get('paused'))
        if self.popped is not None and pixel_catalogue.focal(self.scene['url']):
            # The scene can finish loading, fail or become a still while popped.
            self._show_popped()
        self._want_loop(self._scene_loop() if self.popped is not None else None,
                        self.popped is not None and on_screen(self.popped.picture) and not paused)

    def _want_loop(self, loop, playing=False):
        if self.loop is not None and self.loop is not loop:
            self.loop.want(self, False)
        self.loop = loop
        if loop is not None:
            loop.want(self, playing)

    # ---- placement -----------------------------------------------------------------------

    def toggle_placement(self):
        if not self.playing():
            self.window.toast('No vista is showing')
            return
        # The session asks; the window moves when the request arrives (as for Watch).
        self.window.command('video', {'action': 'placement', 'placement': 'toggle'}, urgent=True)

    def apply(self, placement):
        """Show the vista where ``placement`` says, moving the same paintable."""
        if placement not in embedded_video.PLACEMENTS or self.closed or self.player is None:
            return
        self.placement = placement
        if placement == 'popped' and self.playing():
            if self.popped is None:
                self.popped = VideoWindow(self, title='Vista')
                self.popped.controls.volume.set_sensitive(False)
            self.picture.set_paintable(None)
            self._show_popped()
            self.window.scene.lend(self.scene is not None)    # moved, not copied: Now shows the still meanwhile
            self.popped.present()
        else:
            self._close_popped()
            if self.scene is None:
                self.picture.set_paintable(self.player.paintable)
        popped = placement == 'popped' and self.popped is not None
        self.picture.set_visible(self.playing() and self.scene is None and not popped)
        self.away.set_visible(popped)
        self.player.move(placement)
        self._update_controls()
        self.refresh_target()

    def _show_popped(self):
        if self.scene is None:
            paintable = self.player.paintable
        else:
            loop = self._scene_loop()
            paintable = loop.media if loop is not None else texture_for(self.scene['url']) or self.window.scene.still
        if self.popped.picture.get_paintable() is not paintable:
            self.popped.picture.set_paintable(paintable)
        self.popped.set_title(self.title())

    def popped_closed(self):
        """Closing the popped window brings the vista back into Now; it keeps playing."""
        if self.popped is None:
            return False
        self.apply('window')
        if self.playing():
            # The session's request must match where the vista is, or its next request (the same value as
            # before) would be no change to the player. Under Watch only the vista's own placement is recorded.
            arguments = {'action': 'placement', 'placement': 'window'}
            if self.window.watching.playing():
                arguments['target'] = 'vista'
            self.window.command('video', arguments, urgent=True)
        return False

    def _close_popped(self):
        popped, self.popped = self.popped, None
        if not self.closed:
            self.window.scene.lend(False)
        self._want_loop(None)
        if popped is not None:
            popped.picture.set_paintable(None)
            popped.destroy()

    # ---- transport (through the session's picture layer, so the room knows) -------------------

    def toggle_pause(self):
        self.window.command('layer', {'layer': 'picture', 'action': 'toggle'}, urgent=True, quiet=True)

    def seek(self, seconds):
        if self.scene is not None:
            media = self._scene_media()
            if media is not None and media.is_seekable():
                media.seek(int(seconds * 1e6))
        elif self.player is not None:
            self.player.seek(seconds)

    def set_volume(self, _value):
        pass                    # a vista is silent

    def stop(self):
        return self.window.command('layer', {'layer': 'picture', 'action': 'stop'}, urgent=True)

    def close(self):
        self.closed = True
        if self.visibility:
            GLib.source_remove(self.visibility)
            self.visibility = 0
        self._close_popped()
        if self.player is not None:
            self.player.close()
