"""The hour and season drawn over Now's scene (room_hours.py has the sun and the looks).

A separate layer above the Scene, so the scene widget itself is untouched: a static grade
(tint, a low-sun gradient from the top, a vignette) and, with motion allowed, slow seasonal
weather inside the painting's own windows and skies. It never takes input. The frame clock
runs only while it is shown on screen with motion and weather; the grade is recomputed at
most once a minute.
"""
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

import room_hours

FRAME_MS = 50          # 20 frames a second: snow and leaves are slow; nothing here needs more


def _rgba(r, g, b, a):
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = r, g, b, a
    return color


def _stop(offset, color):
    stop = Gsk.ColorStop()
    stop.offset = offset
    stop.color = color
    return stop


class HoursLayer(Gtk.Widget):
    def __init__(self, scene):
        super().__init__(accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.set_can_target(False)
        self.set_can_focus(False)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.scene = scene                  # read only: its picture's aspect, to find the painting's windows
        self.enabled = False
        self.motion = False
        self.view_id = None
        self.state = None                   # room_hours.state()
        self.computed = 0.0
        self.kind = None
        self.regions = []
        self.seeds = []
        self.started = time.monotonic()
        self.frames = 0                     # drawn frames, for the probes and inspect
        self.clock = 0                      # the frame timer, only while it is needed
        self.minute = 0                     # the once-a-minute grade refresh
        self.hidden = False                 # the window is minimised or suspended
        self.connect('map', HoursLayer._mapped)
        self.connect('unmap', HoursLayer._mapped)

    # -- state ---------------------------------------------------------------------------------

    def update(self, view_id, enabled, motion, now=None):
        """The scene on Now and whether to follow the hour (preference) and to move (motion)."""
        changed = (view_id, bool(enabled), bool(motion)) != (self.view_id, self.enabled, self.motion)
        self.view_id, self.enabled, self.motion = view_id, bool(enabled), bool(motion)
        if changed or now is not None or self.state is None:
            self.refresh(now)
        self._schedule()

    def refresh(self, now=None):
        self.state = room_hours.state(now)
        self.computed = time.monotonic()
        self.kind = room_hours.weather(self.state['season'], self.state['phase'])
        self.regions = room_hours.sky_regions(self.view_id) if self.view_id else []
        self.seeds = room_hours.particle_seeds(self.kind, self.regions)
        self.queue_draw()

    def set_hidden(self, hidden):
        self.hidden = bool(hidden)
        self._schedule()

    def animating(self):
        return bool(self.enabled and self.motion and self.seeds and self.get_mapped() and not self.hidden)

    def status(self):
        return {'enabled': self.enabled, 'motion': self.motion, 'view': self.view_id,
                'phase': (self.state or {}).get('phase'), 'season': (self.state or {}).get('season'),
                'weather': self.kind if self.seeds else None, 'particles': len(self.seeds),
                'animating': bool(self.clock), 'frames': self.frames}

    @staticmethod
    def _mapped(layer):
        layer._schedule()

    def _schedule(self):
        want = self.animating()
        if want and not self.clock:
            self.clock = GLib.timeout_add(FRAME_MS, HoursLayer._tick, self)
        elif not want and self.clock:
            GLib.source_remove(self.clock)
            self.clock = 0
        minute = self.enabled and self.get_mapped() and not self.hidden
        if minute and not self.minute:
            self.minute = GLib.timeout_add_seconds(60, HoursLayer._each_minute, self)
        elif not minute and self.minute:
            GLib.source_remove(self.minute)
            self.minute = 0
        self.queue_draw()

    @staticmethod
    def _tick(layer):
        layer.queue_draw()
        return True

    @staticmethod
    def _each_minute(layer):
        layer.refresh()
        layer._schedule()
        return True

    def close(self):
        self.enabled = False
        self._schedule()

    # -- drawing -------------------------------------------------------------------------------

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        if not self.enabled or not self.state or not width or not height:
            return
        bounds = Graphene.Rect().init(0, 0, width, height)
        look = room_hours.grade(self.state['phase'])
        if look['tint']:
            snapshot.append_color(_rgba(*look['tint']), bounds)
        if look['top']:
            (r, g, b, a), reach = look['top']
            snapshot.append_linear_gradient(
                Graphene.Rect().init(0, 0, width, height * reach), Graphene.Point().init(0, 0),
                Graphene.Point().init(0, height * reach), [_stop(0, _rgba(r, g, b, a)), _stop(1, _rgba(r, g, b, 0))])
        if look['vignette']:
            centre = Graphene.Point().init(width / 2, height / 2)
            snapshot.append_radial_gradient(
                bounds, centre, width * .72, height * .72, 0, 1,
                [_stop(0, _rgba(0, 0, 0, 0)), _stop(.5, _rgba(0, 0, 0, 0)), _stop(1, _rgba(0, 0, .02, look['vignette']))])
        if self.motion and self.seeds and not self.hidden:
            self._weather(snapshot, width, height)

    def _weather(self, snapshot, width, height):
        paintable = getattr(getattr(self.scene, 'picture', None), 'paintable', None)
        ratio = paintable.get_intrinsic_aspect_ratio() if paintable is not None else 0
        focal = getattr(getattr(self.scene, 'picture', None), 'focal', (.5, .42))
        ox, oy, draw_w, draw_h = room_hours.cover_rect(ratio or width / height, 1, width, height, focal)
        style = room_hours.PARTICLE_STYLE[self.kind]
        t = time.monotonic() - self.started
        dots = room_hours.particles(self.kind, self.regions, t, self.seeds)
        squash = .6 if self.kind == 'leaves' else 1
        for x, y, size, alpha, region in dots:
            if alpha <= .01:
                continue
            x0, y0, x1, y1 = self.regions[region]
            # Each dot is cut to its region by arithmetic, not a clip: nothing can reach past a window frame.
            left, top = ox + x0 * draw_w, oy + y0 * draw_h
            right, bottom = ox + x1 * draw_w, oy + y1 * draw_h
            radius = max(1.0, size * draw_h)
            cx, cy = ox + x * draw_w, oy + y * draw_h
            ax, ay = max(cx - radius, left), max(cy - radius * squash, top)
            bx, by = min(cx + radius, right), min(cy + radius * squash, bottom)
            if bx - ax < .5 or by - ay < .5:
                continue
            rect = Graphene.Rect().init(ax, ay, bx - ax, by - ay)
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(rect, min(radius, (bx - ax) / 2, (by - ay) / 2))
            snapshot.push_rounded_clip(rounded)
            snapshot.append_color(_rgba(*style['colour'], alpha), rect)
            snapshot.pop()
        self.frames += 1
