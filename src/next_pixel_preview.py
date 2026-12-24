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


def _render(previous, source, hidden, mask_id, tick):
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
    tick %= engine.frames
    return _Prepared(engine, source, key, mask), _texture(engine, engine.rgba(tick, hidden=hidden)), tick


class Preview:
    """All public methods and callbacks run on the GTK thread. Inputs are read-only snapshots."""

    def __init__(self, on_frame, on_error):
        self._on_frame, self._on_error = on_frame, on_error
        self._prepared = self._source = self._mask_id = None
        self._hidden = frozenset()
        self._visible = True
        self._closed = self._busy = self.playing = False
        self._version = self._timer = self.tick = 0

    def set_scene(self, engine, source=None):
        """Install the engine and optional matching drawable snapshot from open_scene."""
        self._prepared = _Prepared(engine, source) if engine is not None else None
        self._source, self._mask_id = source, None
        self._hidden = frozenset()
        self.seek(0)

    def update(self, source, hidden=(), mask_id=None):
        self._source, self._hidden, self._mask_id = source, frozenset(hidden), mask_id
        self._change()

    def play(self, playing):
        if self.playing != playing:
            self.playing = bool(playing)
            self.seek(self.tick)

    def seek(self, tick):
        self.tick = int(tick) % self._prepared.engine.frames if self._prepared else 0
        self._anchor_tick = self.tick
        self._anchor_time = GLib.get_monotonic_time()
        self._change()

    def set_visible(self, visible):
        if self._visible != visible:
            self._visible = bool(visible)
            self.seek(self.tick)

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
        mask_id, hidden, tick = self._mask_id, self._hidden, self.tick
        # Always sample the current tick. Slow rendering skips frames without
        # stretching the animation or building a queue of obsolete requests.
        fps = prepared.engine.fps
        elapsed = GLib.get_monotonic_time() - self._anchor_time
        steps = elapsed * fps // 1_000_000 if self.playing else 0
        due = self._anchor_time + (steps + 1) * 1_000_000 // fps
        if self.playing:
            tick = self._anchor_tick + steps
        self._busy = True
        run_async(lambda: _render(prepared, source, hidden, mask_id, tick),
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
        self._prepared, texture, self.tick = result
        if self.playing and old_rate != self._prepared.engine.fps:
            # Changing speed starts a new clock at this frame, without applying
            # the new speed retroactively to the whole preview session.
            self._anchor_tick = self.tick
            self._anchor_time = GLib.get_monotonic_time()
            due = self._anchor_time + 1_000_000 // self._prepared.engine.fps
        self._on_frame(texture, self.tick, self._prepared.mask)
        if self.playing and version == self._version:
            delay = max(1, (due - GLib.get_monotonic_time() + 999) // 1000)
            self._timer = GLib.timeout_add(delay, self._request)
