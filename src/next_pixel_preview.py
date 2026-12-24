"""A private, seekable editor clock over the same pixel renderer used by Now.

Only one request is outstanding. While it runs, a scrub or brush drag replaces
the desired state in memory. A late answer cannot repaint an older document.
"""
from dataclasses import dataclass

import gi
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GLib
import numpy as np

from next_async import error_text, pool, run_async
import pixel_documents
import pixel_scene

_workers = pool('pixel-preview')


@dataclass(frozen=True)
class _Prepared:
    engine: pixel_scene.Scene
    source: dict | None = None
    mask_key: tuple | None = None
    mask: Gdk.Texture | None = None


def _texture(engine, data):
    return Gdk.MemoryTexture.new(engine.width, engine.height, Gdk.MemoryFormat.R8G8B8A8,
                                 GLib.Bytes.new(data), engine.width * 4)


def world_ticks(world, fps):
    """Include every frame starting before the end of the history."""
    return (world.duration_ms * fps + 999) // 1000


def _render(previous, source, hidden, mask_id, world, tick):
    """Worker only. Snapshots and compiled programs are immutable once handed over."""
    engine = previous.engine
    if source is not None and source != previous.source:
        spec = pixel_documents.compile_spec(source, previous.source, engine.spec)
        engine = pixel_scene.Scene(spec, engine.indices, engine.palette, previous=engine)
    layer = next((item for item in engine.spec['layers'] if item['id'] == mask_id), None)
    key = mask = None
    if layer:
        key = tuple(layer.get(field) for field in ('id', 'path', 'area', 'exclude', 'select'))
        if key == previous.mask_key:
            mask = previous.mask
        else:
            tint = np.zeros((engine.height, engine.width, 4), dtype=np.uint8)
            tint[engine.mask(layer)] = [27, 247, 215, 143]
            mask = _texture(engine, tint.tobytes())
    if world is None:
        tick %= engine.frames
        rgba = engine.rgba(tick, hidden=hidden)
    else:
        if engine.fps != previous.engine.fps:
            # Keep elapsed time when an edit or Original changes the rate.
            tick = tick * engine.fps // previous.engine.fps
        # Round up to the first whole millisecond in this tick. Rounding
        # down would repeat the previous frame at most non-integral rates.
        elapsed_ms = (tick * 1000 + engine.fps - 1) // engine.fps
        rgba = engine.rgba_at(elapsed_ms, hidden=hidden, **world)
    return _Prepared(engine, source, key, mask), _texture(engine, rgba), tick


class Preview:
    """All public methods and callbacks run on the GTK thread. Inputs are read-only snapshots."""

    def __init__(self, on_frame, on_error):
        self._on_frame, self._on_error = on_frame, on_error
        self._prepared = self._source = self._mask_id = None
        self._world = None
        self._hidden = frozenset()
        self._visible = True
        self._closed = self._busy = self.playing = False
        self._version = self._timer = self.tick = self.position = 0

    def set_scene(self, engine, source=None):
        """Install the engine and optional matching drawable snapshot from open_scene."""
        self._prepared = _Prepared(engine, source) if engine is not None else None
        self._source, self._mask_id = source, None
        self._world = None
        self._hidden = frozenset()
        self.seek(0)

    def update(self, source, hidden=(), mask_id=None, *, world=None):
        """None selects the short loop. An options mapping samples the world."""
        self._source, self._hidden, self._mask_id = source, frozenset(hidden), mask_id
        switched = (world is None) != (self._world is None)
        self._world = None if world is None else dict(world)
        if switched:
            self.seek(self.position)
        else:
            self._change()

    def play(self, playing):
        if self.playing != playing:
            self.playing = bool(playing)
            self.seek(self.position)

    def _display_tick(self, position):
        if self._world is None:
            return position
        engine = self._prepared.engine
        ms = (position * 1000 + engine.fps - 1) // engine.fps
        return (ms % engine.world.duration_ms) * engine.fps // 1000

    def seek(self, tick):
        if self._prepared:
            engine = self._prepared.engine
            frames = engine.frames if self._world is None else world_ticks(engine.world, engine.fps)
            # A history need not contain an integral number of short loops.
            # Only wrap the ruler. Keep the local phase through play and pause.
            self.position = int(tick) if self._world is not None and tick >= 0 else int(tick) % frames
            self.tick = self._display_tick(self.position)
        else:
            self.tick = self.position = 0
        self._anchor_tick = self.position
        self._anchor_time = GLib.get_monotonic_time()
        self._change()

    def set_visible(self, visible):
        if self._visible != visible:
            self._visible = bool(visible)
            self.seek(self.position)

    def close(self):
        self._closed = True
        self.playing = False
        self._on_frame = self._on_error = None
        self.set_scene(None)

    def _change(self):
        self._version += 1
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self._request()

    def _request(self):
        self._timer = 0
        if self._closed or self._busy or not self._visible or self._prepared is None:
            return False
        version, prepared, source = self._version, self._prepared, self._source
        mask_id, hidden, world, tick = self._mask_id, self._hidden, self._world, self.position
        # Always sample the current tick. Slow rendering skips frames without
        # stretching the animation or building a queue of obsolete requests.
        fps = prepared.engine.fps
        elapsed = GLib.get_monotonic_time() - self._anchor_time
        steps = elapsed * fps // 1_000_000 if self.playing else 0
        due = self._anchor_time + (steps + 1) * 1_000_000 // fps
        if self.playing:
            tick = self._anchor_tick + steps
        self._busy = True
        run_async(lambda: _render(prepared, source, hidden, mask_id, world, tick),
                  lambda result: self._ready(version, due, result),
                  lambda error: self._ready(version, due, None, error), _workers)
        return False

    def _ready(self, version, due, result, error=None):
        self._busy = False
        if self._closed:
            return
        if version != self._version:
            self._request()
            return
        if error is not None:
            # Keep the last good picture. Another edit or undo will retry.
            self._on_error(error_text(error))
            return
        old_rate = self._prepared.engine.fps
        self._prepared, texture, self.position = result
        self.tick = self._display_tick(self.position)
        if self.playing and old_rate != self._prepared.engine.fps:
            # Changing speed starts a new clock at this frame, without applying
            # the new speed retroactively to the whole preview session.
            self._anchor_tick = self.position
            self._anchor_time = GLib.get_monotonic_time()
            due = self._anchor_time + 1_000_000 // self._prepared.engine.fps
        self._on_frame(texture, self.tick, self._prepared.mask)
        if self.playing and version == self._version:
            delay = max(1, (due - GLib.get_monotonic_time() + 999) // 1000)
            self._timer = GLib.timeout_add(delay, self._request)
