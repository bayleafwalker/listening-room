"""One live paintable per visible pixel scene, shared by Now, preview and the popped vista.

A frame samples UTC after loading. The next request waits for the main thread to accept
this one, so even a slow machine skips missed frames without building a queue. Only the
paintable is touched on the GTK thread. Preparation and rendering stay on the worker.
"""
from pathlib import Path
import threading
import time
import weakref

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk

from next_async import error_text, pool, run_async

_loops = weakref.WeakValueDictionary()
_workers = pool('pixel-scene', 2)   # two scenes can be on screen during a dissolve


def shared_loop(path):
    """The caller has already matched this plate to a bundled scene."""
    path = Path(path)
    loop = _loops.get(path)
    if loop is None:
        loop = _loops[path] = PixelLoop(path.parent)
    return loop


def _now_ms():
    return time.time_ns() // 1_000_000


def _render(directory, engine, cancelled):
    if cancelled.is_set():
        return None
    if engine is None:
        import pixel_scene
        engine = pixel_scene.load(directory)
    if cancelled.is_set():
        return None
    # Keep the media timestamp in the short loop. The authored history also
    # needs the unwrapped time, sampled once so both clocks agree at a seam.
    now = _now_ms()
    index = engine.frame_at(now)
    rgba = engine.rgba_at(now) if getattr(engine, 'world', None) is not None else engine.rgba(index)
    data = GLib.Bytes.new(rgba)
    texture = Gdk.MemoryTexture.new(engine.width, engine.height, Gdk.MemoryFormat.R8G8B8A8, data, engine.width * 4)
    return engine, index, texture


class PixelLoop(GObject.Object, Gdk.Paintable):
    """The small subset of the shared video-loop interface used by Scene and Vista."""
    error = GObject.Property(type=str)

    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.wanted = set()
        self.texture = self._engine = self._pending = None
        self._timer = self._index = 0

    @property
    def media(self):
        return self

    def get_error(self):
        return self.error or None

    def get_playing(self):
        return bool(self.wanted) and self.get_error() is None

    def get_duration(self):
        return self._engine.frames * 1_000_000 // self._engine.fps if self._engine else 0

    def get_timestamp(self):
        return self._index * 1_000_000 // self._engine.fps if self._engine else 0

    def is_seekable(self):
        return False

    def want(self, owner, playing):
        active = self.get_playing()
        (self.wanted.add if playing else self.wanted.discard)(id(owner))
        if self.get_playing():
            if not active and self._pending is None:
                self._request()
        else:
            if self._timer:
                GLib.source_remove(self._timer)
                self._timer = 0
            if self._pending is not None:
                self._pending.set()   # also discard a late answer if already visible again

    def _request(self):
        self._timer = 0
        directory, engine = self.directory, self._engine
        self._pending = cancelled = threading.Event()
        run_async(lambda: _render(directory, engine, cancelled), self._ready,
                  lambda error: self._ready(None, error), _workers)
        return False

    def _ready(self, result, error=None):
        cancelled, self._pending = self._pending, None
        if not self.get_playing():
            return
        if cancelled.is_set():
            self._request()
            return
        if error is not None:
            self.error = error_text(error)   # notify::error lets Scene fall back to the plate
            return
        first = self.texture is None
        self._engine, self._index, self.texture = result
        if first:
            self.invalidate_size()
        self.invalidate_contents()
        if self.get_playing() and self._pending is None:
            fps = self._engine.fps
            delay = (1000 - (_now_ms() * fps) % 1000 + fps - 1) // fps
            self._timer = GLib.timeout_add(delay, self._request)

    def do_get_intrinsic_width(self):
        return self._engine.width if self._engine else 0

    def do_get_intrinsic_height(self):
        return self._engine.height if self._engine else 0

    def do_get_intrinsic_aspect_ratio(self):
        return self._engine.width / self._engine.height if self._engine else 0.

    def do_snapshot(self, snapshot, width, height):
        if self.texture is None:
            return
        rect = Graphene.Rect().init(0, 0, width, height)
        if width >= self._engine.width and height >= self._engine.height:
            snapshot.append_scaled_texture(self.texture, Gsk.ScalingFilter.NEAREST, rect)
        else:
            snapshot.append_texture(self.texture, rect)
