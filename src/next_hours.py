"""The hour and season drawn over Now's scene (room_hours.py has the sun and the looks).

A separate layer above the Scene, so the scene widget itself is untouched: with motion allowed,
seasonal weather in the painting's own open air (room_weather.py), and over it a static grade
(tint, a low-sun gradient from the top, a vignette), so the particles take the hour as the
painting does. Each depth layer of particles is drawn through its own mask (a GSK mask node), so
no particle pixel reaches a frame, mullion, figure or foreground object. It never takes input.
The frame clock runs only while it is shown on screen with motion and weather; the grade is
recomputed at most once a minute. A view's weather (every kind, for any season) is built off the GTK
thread when the view changes, and drawn once it is ready.
"""
from collections import OrderedDict
import threading
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

import room_hours
import room_weather

FRAME_MS = 50          # 20 frames a second; streaks carry the motion between frames (room_weather.EXPOSURE_S)
_SPRITES = OrderedDict()   # sprite key -> Gdk.Texture, least recently used first
SPRITE_CACHE = 4096        # 32x32 RGBA each: 16 MB at most
_MASKS = {}            # (maps id, layer) -> (maps, Gdk.Texture); the maps are kept so the id stays theirs


def _sprite(key):
    texture = _SPRITES.get(key)
    if texture is None:
        if len(_SPRITES) >= SPRITE_CACHE:
            _SPRITES.popitem(last=False)
        size = room_weather.SPRITE
        texture = Gdk.MemoryTexture.new(size, size, Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED,
                                        GLib.Bytes.new(room_weather.sprite_rgba(key)), size * 4)
        _SPRITES[key] = texture
    else:
        _SPRITES.move_to_end(key)
    return texture


def _mask(maps, index):
    found = _MASKS.get((id(maps), index))
    if found is None or found[0] is not maps:
        if len(_MASKS) > 16:
            _MASKS.clear()
        mask = (maps.layer_mask(index) * 255 + .5).astype('uint8')
        texture = Gdk.MemoryTexture.new(maps.width, maps.height, Gdk.MemoryFormat.A8, GLib.Bytes.new(mask.tobytes()), maps.width)
        found = _MASKS[(id(maps), index)] = (maps, texture)
    return found[1]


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
        self.weather = None                 # room_weather.Weather in this view's open air, or None
        self.built = (None, None)           # (view id, {kind: Weather or None}) once built off the GTK thread
        self.building = None                # the view id being built
        self.drawn = 0                      # particles drawn in the last frame
        self.started = time.monotonic()
        self.frames = 0                     # drawn frames, for the probes and inspect
        self.clock = 0                      # the frame-clock tick callback, only while it is needed
        self.last_frame = self.previous_tick = self.tick_interval = 0.0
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
        else:
            self._schedule()

    def refresh(self, now=None):
        """The hour now, and its weather if this view's is built (else it is built, and drawn when ready)."""
        self.state = room_hours.state(now)
        self.computed = time.monotonic()
        self.kind = room_hours.weather(self.state['season'], self.state['phase'])
        view, kinds = self.built
        if not self.view_id or not self.kind:
            self.weather = None
        elif view == self.view_id:
            self.weather = kinds.get(self.kind)
        else:
            self.weather = None
            self._build(self.view_id)
        if self.weather is None:
            self.drawn = 0
        self._schedule()            # the hour may have brought weather (or taken it): start or stop the clock

    def _build(self, view_id):
        """Every kind of weather for a view, built on a worker thread (maps and particles take a while)."""
        if self.building == view_id:
            return
        self.building = view_id

        def work():
            kinds = {kind: room_hours.weather_for(view_id, kind) for kind in room_weather.KINDS}
            GLib.idle_add(HoursLayer._built, self, view_id, kinds)
        threading.Thread(target=work, name='weather-%s' % view_id, daemon=True).start()

    @staticmethod
    def _built(layer, view_id, kinds):
        if layer.building == view_id:
            layer.building = None
        if view_id == layer.view_id:
            layer.built = (view_id, kinds)
            layer.refresh()
        return False

    def set_hidden(self, hidden):
        self.hidden = bool(hidden)
        self._schedule()

    def animating(self):
        return bool(self.enabled and self.motion and self.weather and self.get_mapped() and not self.hidden)

    def status(self):
        return {'enabled': self.enabled, 'motion': self.motion, 'view': self.view_id,
                'phase': (self.state or {}).get('phase'), 'season': (self.state or {}).get('season'),
                'weather': self.kind if self.weather else None, 'particles': self.weather.count if self.weather else 0,
                'maps': self.weather.maps.source if self.weather else None, 'drawn': self.drawn,
                'animating': bool(self.clock), 'frames': self.frames}

    @staticmethod
    def _mapped(layer):
        layer._schedule()

    def _schedule(self):
        want = self.animating()
        if want and not self.clock:
            self.last_frame = self.previous_tick = self.tick_interval = 0.0
            self.clock = self.add_tick_callback(HoursLayer._tick)
        elif not want and self.clock:
            self.remove_tick_callback(self.clock)
            self.clock = 0
        minute = self.enabled and self.get_mapped() and not self.hidden
        if minute and not self.minute:
            self.minute = GLib.timeout_add_seconds(60, HoursLayer._each_minute, self)
        elif not minute and self.minute:
            GLib.source_remove(self.minute)
            self.minute = 0
        self.queue_draw()

    @staticmethod
    def _tick(layer, clock):
        """On the window's frame clock (so a frame is drawn when the window paints, never a timer late): a new
        weather frame once FRAME_MS has passed, to the nearest of the clock's own frames."""
        now = clock.get_frame_time() / 1e6
        if layer.previous_tick:
            step = now - layer.previous_tick
            layer.tick_interval += (step - layer.tick_interval) * (.1 if layer.tick_interval else 1.0)
        layer.previous_tick = now
        if now - layer.last_frame >= FRAME_MS / 1000 - layer.tick_interval / 2:
            layer.last_frame = now
            layer.queue_draw()
        return GLib.SOURCE_CONTINUE

    @staticmethod
    def _each_minute(layer):
        layer.refresh()
        return True

    def close(self):
        self.enabled = False
        self._schedule()

    # -- drawing -------------------------------------------------------------------------------

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        if not self.enabled or not self.state or not width or not height:
            return
        if self.motion and self.weather and not self.hidden:
            self._weather(snapshot, width, height)
        else:
            self.drawn = 0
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

    def painting_box(self, width, height):
        """Where the painting lies in this widget: the picture's cover fit, then the painting inside its frame."""
        picture = getattr(self.scene, 'picture', None)
        paintable = getattr(picture, 'paintable', None)
        ratio = paintable.get_intrinsic_aspect_ratio() if paintable is not None else 0
        focal = getattr(picture, 'focal', (.5, .42))
        ox, oy, draw_w, draw_h = room_hours.cover_rect(ratio or self.weather.maps.aspect, 1, width, height, focal)
        px, py, pw, ph = room_weather.painting_box(draw_w, draw_h, self.weather.maps.aspect)
        return ox + px, oy + py, pw, ph

    def _weather(self, snapshot, width, height):
        """Each layer, far to near, through its own mask: the mask's coverage is the only place it can show."""
        maps = self.weather.maps
        box = self.painting_box(width, height)
        frame = Graphene.Rect().init(*box)
        groups = []         # far to near; neighbouring layers with the same mask share one mask node
        for index, items in self.weather.records(time.monotonic() - self.started, box):
            same = maps.mask_of(index)
            if groups and groups[-1][0] == same:
                groups[-1][1].extend(items)
            else:
                groups.append((same, list(items)))
        for index, items in groups:
            snapshot.push_mask(Gsk.MaskMode.ALPHA)
            snapshot.append_scaled_texture(_mask(maps, index), Gsk.ScalingFilter.TRILINEAR, frame)
            snapshot.pop()
            for cx, cy, side, key in items:
                snapshot.append_texture(_sprite(key), Graphene.Rect().init(cx - side / 2, cy - side / 2, side, side))
            snapshot.pop()
        self.drawn = sum(len(items) for _, items in groups)
        self.frames += 1
