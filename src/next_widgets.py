"""Small GTK/libadwaita building blocks for the next Listening Room window."""
import collections
import os
import threading
import time
import weakref

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk

import living_light
import next_model
import pixel_catalogue
import poster_cards
import scene_shedding
from next_async import pool, run_async

TEXTURE_LIMIT = 64          # decoded images kept; the least recently shown goes first
_TEXTURES = collections.OrderedDict()
CARD_SIZE = poster_cards.CARD_SIZE
_ART = {'pool': None, 'waiting': {}}   # the decoding threads, and art key -> pictures waiting for it
_STYLES = {}                # stylesheet text -> its provider, installed once
_UNSET = object()


def texture_for(path):
    """One Gdk.Texture per image file, reused across polls; None when it cannot be read.

    Decoding and uploading the same art on every poll costs time and GPU memory."""
    if not path:
        return None
    try:
        key = (path, os.stat(path).st_mtime_ns)
    except OSError:
        return None
    texture = _TEXTURES.get(key)
    if texture is None:
        try:
            texture = Gdk.Texture.new_from_filename(path)
        except GLib.Error:
            return None
        _TEXTURES[key] = texture
        while len(_TEXTURES) > TEXTURE_LIMIT:
            _TEXTURES.popitem(last=False)
    else:
        _TEXTURES.move_to_end(key)
    return texture


def show_texture(picture, path):
    """Point a picture at an image file's texture, leaving it alone when nothing changed."""
    texture = texture_for(path)
    picture._art_key = None
    _show(picture, texture)
    return texture


def _show(picture, texture):
    # Not every picture widget here has get_paintable (FocalPicture only sets), so
    # remember what was shown on the widget itself.
    if getattr(picture, '_shown_texture', _UNSET) is not texture:
        picture.set_paintable(texture)
        picture._shown_texture = texture


def show_art(picture, path, size=None):
    """Point a picture at image art without decoding it on the GTK thread.

    Art decoded before shows at once. Otherwise the picture keeps what it shows (a new card shows its
    plain background) while a worker decodes the file, then shows the texture; the GTK thread only
    hands it over. With ``size`` the art is decoded at about that size: the build's pre-scaled
    ``.card.jpg`` when there is one, else the file scaled on the worker. A later call for the same
    picture wins over a decode still in flight."""
    try:
        key = (path, os.stat(path).st_mtime_ns, size) if path else None
    except OSError:
        key = None
    picture._art_key = key
    if key is None:
        _show(picture, None)
        return
    texture = _TEXTURES.get(key)
    if texture is not None:
        _TEXTURES.move_to_end(key)
        _show(picture, texture)
        return
    waiting = _ART['waiting']
    if key in waiting:
        waiting[key].append(picture)
        return
    waiting[key] = [picture]
    if _ART['pool'] is None:
        _ART['pool'] = pool('art', 2)
    run_async(lambda: decode_art(path, size), lambda texture: _art_ready(key, texture),
              lambda _error: _art_ready(key, None), _ART['pool'])


def decode_art(path, size=None):
    """A texture for an image file, at about ``size`` when given. Runs on a worker: GdkTexture loading is
    thread-safe, and nothing here touches a widget."""
    if size is None:
        return Gdk.Texture.new_from_filename(path)
    card = poster_cards.card_file(path) if tuple(size) == CARD_SIZE else None
    if card is not None:
        return Gdk.Texture.new_from_filename(card)
    try:
        width, height, alpha, pixels = poster_cards.scaled(path, size)
    except Exception:       # no Pillow, or a format only GTK reads: the whole image, still off the GTK thread
        return Gdk.Texture.new_from_filename(path)
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8A8 if alpha else Gdk.MemoryFormat.R8G8B8,
                                 GLib.Bytes.new(pixels), width * (4 if alpha else 3))


def _art_ready(key, texture):
    if texture is not None:
        _TEXTURES[key] = texture
        while len(_TEXTURES) > TEXTURE_LIMIT:
            _TEXTURES.popitem(last=False)
    for picture in _ART['waiting'].pop(key, ()):
        if getattr(picture, '_art_key', None) == key:
            _show(picture, texture)


def choose_renderer(environ=None, nvidia_marker='/proc/driver/nvidia/version'):
    """Use GTK's OpenGL renderer on the NVIDIA proprietary driver.

    GTK's Vulkan renderer crashes inside that driver while uploading textures
    (gsk_vulkan_direct_allocator_alloc). An explicit GSK_RENDERER always wins."""
    environ = os.environ if environ is None else environ
    if not environ.get('GSK_RENDERER') and os.path.exists(nvidia_marker):
        environ['GSK_RENDERER'] = 'ngl'
    return environ.get('GSK_RENDERER')

CSS = '''
window.next { background: #17171a; color: #ffffff; }
window.next headerbar { background: #1f1f23; color: #ffffff; box-shadow: none; }
window.next.in-now headerbar { background: transparent; border: none; }
window.next.in-now button.header-pill, window.next.in-now menubutton.header-pill > button
  { background: rgba(18,18,22,.62); border-radius: 20px; min-height: 40px; min-width: 40px; color: #fff; }
window.next.in-now button.header-pill:hover, window.next.in-now menubutton.header-pill > button:hover { background: rgba(60,60,66,.8); }
window.next button:focus:focus-visible, window.next scale:focus:focus-visible, window.next row:focus:focus-visible,
window.next flowboxchild:focus:focus-visible, window.next menubutton > button:focus:focus-visible, window.next togglebutton:focus:focus-visible
  { outline: 3px solid #ffffff; outline-offset: -3px; }
window.next button.play-button:focus:focus-visible, window.next button.suggested-action:focus:focus-visible,
window.next button.accent-fill:focus:focus-visible, window.next button.mini-play:focus:focus-visible,
window.next button.mini-return:focus:focus-visible
  { outline: 3px solid #111114; outline-offset: -6px; }
.next .scrim-top { background-image: linear-gradient(rgba(8,8,10,.66), rgba(8,8,10,0)); }
.next .scrim-bottom { background-image: linear-gradient(rgba(8,8,10,0), rgba(8,8,10,.82) 50%, rgba(8,8,10,.95)); }
.next .scrim-bottom.title-only {
  background-image: radial-gradient(ellipse farthest-side at 0% 100%, rgba(8,8,10,.94), rgba(8,8,10,.82) 62%, rgba(8,8,10,0) 92%);
}
.next .scene-fallback { background: #0b0c0f; }
.next .room-name { font-family: "Newsreader", "Source Serif 4", "Noto Serif", Georgia, serif; font-size: 64px; font-weight: 400; color: #ffffff; }
.next.compact .room-name { font-size: 40px; }
.next .now-line { font-size: 18px; color: rgba(255,255,255,.94); }
.next .now-detail { font-size: 18px; color: rgba(255,255,255,.76); }
.next .source-chip { background: rgba(255,255,255,.16); color: #ffffff; border-radius: 12px; padding: 2px 10px; font-weight: 600; font-size: 12px; }
.next .caption-text { background: rgba(8,8,10,.88); color: #ffffff; border-radius: 12px; padding: 10px 16px; font-size: 20px; }
.next .caption-text.caption-long { font-size: 15px; }
.next .glass { background: rgba(18,18,22,.62); color: #ffffff; border-radius: 24px; border: 1px solid rgba(255,255,255,.14); }
.next .glass:hover { background: rgba(48,48,54,.82); }
.next .mix-button { padding: 0 18px 0 14px; min-height: 48px; }
.next .mix-summary { color: rgba(255,255,255,.8); }
.next .mix-marker { background: #ffb4a2; border-radius: 5px; min-width: 10px; min-height: 10px; }
.next .play-button { background: #ffffff; color: #121214; border-radius: 36px; min-width: 72px; min-height: 72px; padding: 0; box-shadow: 0 8px 28px rgba(0,0,0,.35); }
.next .play-button:hover { background: #e9e9ee; }
.next .skip-button { background: rgba(18,18,22,.62); color: #fff; border-radius: 28px; min-width: 56px; min-height: 56px; padding: 0; }
.next .volume-scale trough { min-height: 6px; background: rgba(255,255,255,.28); }
.next .volume-scale highlight { background: #ffffff; }
.next .banner-card { background: rgba(38,26,24,.94); color: #ffffff; border-radius: 14px; border: 1px solid rgba(255,180,160,.5); padding: 10px 14px; }
.next .banner-card .banner-title { font-weight: 700; }
.next .banner-card .banner-detail { color: rgba(255,255,255,.82); }
.next .offline-banner { background: rgba(38,26,24,.96); color: #ffffff; border-radius: 12px; border: 1px solid rgba(255,180,160,.5); padding: 8px 12px; }
.next .offline-banner .banner-title { font-weight: 700; }
.next .error-details, .next .error-details label { color: rgba(255,255,255,.78); font-size: 13px; }
.next .room-changed { background: rgba(255,255,255,.16); color: #ffffff; border-radius: 999px; padding: 2px 10px; font-size: 13px; font-weight: 600; }
.next.offline .play-button, .next.offline .bar-play { opacity: .45; }
.next .timer-chip { background: rgba(255,255,255,.16); border-radius: 20px; padding: 0 14px; font-weight: 600; }
.next .hero { border-radius: 18px; background: #0b0c0f; }
.next .hero-title { font-family: "Newsreader", "Source Serif 4", "Noto Serif", Georgia, serif; font-size: 44px; color: #ffffff; }
.next.compact .hero-title { font-size: 32px; }
.next .hero-detail { color: rgba(255,255,255,.88); font-size: 16px; }
.next .hero-when { color: #ffffff; font-weight: 600; font-size: 12px; }
.next .hero-hour { background: rgba(0,0,0,.75); border-radius: 8px; padding: 3px 10px; }   /* over bare art, not the scrim */
.next .room-card { border-radius: 14px; background: #1f1f23; }
.next .room-card-title { font-weight: 600; color: #ffffff; }
.next .room-card-sub, .next .dim-label { color: rgba(255,255,255,.72); }
.next .yours-tag { background: rgba(255,255,255,.14); border-radius: 8px; padding: 0 7px; font-size: 11px; font-weight: 700; }
.next .mix-sheet-title { font-size: 20px; font-weight: 600; }
.next .mix-room { font-family: "Newsreader", "Source Serif 4", "Noto Serif", Georgia, serif; font-size: 18px; }
.next .layer-tile { border-radius: 12px; min-width: 44px; min-height: 44px; background: rgba(255,255,255,.1); }
.next .layer-title { font-weight: 600; font-size: 15px; }
.next .layer-row { padding: 12px 0; border-top: 1px solid rgba(255,255,255,.08); }
'''

def install_css(display, css=None, priority=0):
    """Add a stylesheet (this module's CSS by default) to the display once; later calls return the same
    provider. ``priority`` is added to GTK's application priority, so later layers can override."""
    css = CSS if css is None else css
    provider = _STYLES.get(css)
    if provider is None:
        provider = _STYLES[css] = Gtk.CssProvider()
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + priority)
    return provider


def tint(accent):
    """A light tint of the room accent: the only form used for accent-coloured text."""
    rgb = [int(next_model.accent(accent)[i:i + 2], 16) for i in (1, 3, 5)]
    return '#' + ''.join('%02x' % round(c + (255 - c) * .55) for c in rgb)


def accent_css(accent):
    """Room accent for primary actions, slider fills and chips; text uses the tint."""
    accent = next_model.accent(accent)
    return ('.next .suggested-action, .next .accent-fill { background: %s; color: #111114; }'
            ' .next .mix-room { color: %s; }'
            ' .next scale.accented highlight { background: %s; }') % (accent, tint(accent), accent)


def name_it(widget, name, tooltip=None):
    """Give an icon-only control one stable accessible name and a matching tooltip."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [name])
    widget.set_tooltip_text(name if tooltip is None else tooltip)
    return widget


def icon_button(icon, name, callback=None, css=()):
    button = Gtk.Button(icon_name=icon)
    name_it(button, name)
    for cls in css:
        button.add_css_class(cls)
    if callback:
        button.connect('clicked', lambda *_: callback())
    return button


def label(text='', css=(), xalign=0., wrap=False, ellipsize=False):
    widget = Gtk.Label(label=text, xalign=xalign)
    widget.set_wrap(wrap)
    if ellipsize:
        widget.set_ellipsize(3)
    for cls in css:
        widget.add_css_class(cls)
    return widget


class FocalPicture(Gtk.Widget):
    """Cover-fit paintable with a focal point, so tall crops keep the subject."""
    def __init__(self, focal=(.5, .42)):
        super().__init__(accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.paintable = None
        self.invalidated = 0
        self.focal = focal
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_overflow(Gtk.Overflow.HIDDEN)

    def set_paintable(self, paintable):
        # The handler lives on the paintable (a cached texture or a shared loop that outlives this
        # picture): connect only when it can change, pass no closure over self, and never leave one.
        if self.invalidated:
            self.paintable.disconnect(self.invalidated)
            self.invalidated = 0
        self.paintable = paintable
        if paintable is not None and not paintable.get_flags() & Gdk.PaintableFlags.CONTENTS:
            self.invalidated = paintable.connect('invalidate-contents', FocalPicture._changed, self)
        self.queue_draw()

    @staticmethod
    def _changed(_paintable, picture):
        picture.queue_draw()

    def do_measure(self, orientation, for_size):
        return 0, 0, -1, -1

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        paintable = self.paintable
        if paintable is None or not width or not height:
            return
        ratio = paintable.get_intrinsic_aspect_ratio() or (width / height)
        draw_w, draw_h = (width, width / ratio) if width / ratio >= height else (height * ratio, height)
        x = -(draw_w - width) * self.focal[0]
        y = -(draw_h - height) * self.focal[1]
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        paintable.snapshot(snapshot, draw_w, draw_h)
        snapshot.restore()


class ScenePicture(FocalPicture):
    """A scene layer: the picture, and Living light's small zone tiles drawn over it.

    Drawing the glow in the picture's own snapshot (rather than as a separate
    full-window overlay) piggybacks on the frames a playing loop already draws.
    Only each zone's core is blended, and at one of living_light.LEVELS baked
    opacities: no opacity group, so the cost stays the few tile pixels. The
    tiles are cover-fitted exactly like the picture beneath them. A loop that
    has no frame yet shows `fallback` (the room's still) instead of nothing.
    """
    def __init__(self, focal=(.5, .42)):
        super().__init__(focal)
        self.fallback = None
        self.tiles = []           # [(premultiplied RGBA bytes, (width, height), rect in source pixels)]
        self.source_size = (0, 0)
        self.level = 0
        self._nodes = {}          # (level, width, height) -> the glow's render node
        self._screen = None       # ((width, height), the tiles resampled to that size)
        self.patches = []         # [(Gdk.Texture, (left, top, right, bottom) in painting units)] drawn over it

    def set_patches(self, patches):
        """Small pieces of painting drawn over the scene, cover-fitted like it: Advent window's unlit candles
        (advent_candles.py). They take the hour's grade and the weather as the painting does."""
        self.patches = [(Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(rgba), w * 4), box)
                        for rgba, (w, h), box in patches or ()]
        self.queue_draw()

    def set_tiles(self, source_size, tiles):
        self.source_size = tuple(source_size or (0, 0))
        self.tiles = list(tiles or [])
        self._nodes = {}
        self._screen = None
        if self.level:
            self.queue_draw()

    def set_light_level(self, level):
        level = max(0, min(living_light.LEVELS, int(level)))
        if level == self.level:
            return
        self.level = level
        if not self.tiles:
            return
        paintable = self.paintable
        # A playing loop invalidates itself; adding our own queue_draw would
        # make the window paint extra frames for no reason. Still art needs it.
        if paintable is None or paintable.get_flags() & Gdk.PaintableFlags.CONTENTS:
            self.queue_draw()

    def _light_node(self, width, height):
        """The glow at the current level for this size: one render node, built once per level and size.

        Each tile is resampled once to its on-screen pixels (living_light.screen_tiles), so a frame only
        blends pixel-aligned, unscaled textures in the renderer's native byte order: no filtering, no
        conversion and no Python per tile per frame."""
        key = (self.level, width, height)
        node = self._nodes.get(key)
        if node is not None:
            return node
        if self._screen is None or self._screen[0] != (width, height):
            self._nodes.clear()
            self._screen = ((width, height), living_light.screen_tiles(
                self.tiles, self.source_size, width, height, self.focal))
        nodes = []
        for alpha, (tile_w, tile_h), (left, top) in self._screen[1]:
            texture = Gdk.MemoryTexture.new(tile_w, tile_h, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                            GLib.Bytes.new(living_light.scaled_rgba(alpha, self.level)), tile_w * 4)
            nodes.append(Gsk.TextureNode.new(texture, Graphene.Rect().init(left, top, tile_w, tile_h)))
        node = self._nodes[key] = Gsk.ContainerNode.new(nodes)
        return node

    def do_snapshot(self, snapshot):
        paintable = self.paintable
        if (self.fallback is not None and paintable is not None and paintable is not self.fallback
                and not paintable.get_flags() & Gdk.PaintableFlags.CONTENTS
                and not paintable.get_intrinsic_width()):
            # The loop has no frame yet (it is still prerolling): never draw an empty layer.
            self.paintable = self.fallback
            try:
                super().do_snapshot(snapshot)
            finally:
                self.paintable = paintable
        else:
            super().do_snapshot(snapshot)
        width, height = self.get_width(), self.get_height()
        if self.level and self.tiles and self.source_size[0] and self.source_size[1] and width and height:
            snapshot.append_node(self._light_node(width, height))
        if self.patches and width and height:
            self._draw_patches(snapshot, width, height)

    def _draw_patches(self, snapshot, width, height):
        # A loop has no size until its first frame (preroll): the still's, which is the same painting.
        ratio = next((p.get_intrinsic_aspect_ratio() for p in (self.paintable, getattr(self, 'fallback', None))
                      if p is not None and p.get_intrinsic_aspect_ratio()), 0)
        if not ratio:
            return
        # The cover fit FocalPicture draws (room_hours.cover_rect).
        draw_w, draw_h = (width, width / ratio) if width / ratio >= height else (height * ratio, height)
        left, top = -(draw_w - width) * self.focal[0], -(draw_h - height) * self.focal[1]
        for texture, (x0, y0, x1, y1) in self.patches:
            snapshot.append_texture(texture, Graphene.Rect().init(left + x0 * draw_w, top + y0 * draw_h,
                                                                   (x1 - x0) * draw_w, (y1 - y0) * draw_h))


class Afterimage(Gtk.Widget):
    """A still image of another widget as it last looked, drawn at its own size from the bottom-left corner."""
    def __init__(self):
        super().__init__(can_target=False, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.image, self.size = None, (0, 0)

    def hold(self, image, size):
        self.image, self.size = image, size
        self.queue_draw()

    def clear(self):
        self.image = None
        self.queue_draw()

    def do_measure(self, orientation, for_size):
        return 0, 0, -1, -1

    def do_snapshot(self, snapshot):
        width, height = self.size
        if self.image is None or not width or not height:
            return
        snapshot.save()
        snapshot.translate(Graphene.Point().init(0, self.get_height() - height))
        self.image.snapshot(snapshot, width, height)
        snapshot.restore()


class TitleDissolve:
    """Cross-dissolves a block of text (Now's room title) along with the scene's room change.

    `overlay` wraps `live` and carries an Afterimage of the old text over it: the old title fades out as
    the new one fades in, at the scene's own progress, so no frame of the change shows a cut."""
    def __init__(self, live):
        self.live = live
        self.after = Afterimage()
        self.overlay = Gtk.Overlay()
        self.overlay.set_child(live)
        self.overlay.add_overlay(self.after)

    def started(self):
        width, height = self.live.get_width(), self.live.get_height()
        if not self.live.get_mapped() or not width or not height:
            return
        self.after.hold(Gtk.WidgetPaintable.new(self.live).get_current_image(), (width, height))
        self.after.set_opacity(1.)
        self.live.set_opacity(0.)

    def progress(self, fraction):
        if self.after.image is not None:
            self.after.set_opacity(1. - fraction)
            self.live.set_opacity(fraction)

    def finished(self):
        self.after.clear()
        self.live.set_opacity(1.)


_GST = {'lock': threading.Lock(), 'waiting': []}   # 'ready' once GStreamer is checked; scenes waiting for it


def gst_ready(wait=True):
    """Whether GStreamer playback is there (Gtk.MediaFile aborts the process without it).

    Loading GStreamer scans its plugin registry, which takes seconds on a fresh cache (a first start,
    or after an upgrade), so the window starts it on a worker (warm_gst). With wait=False this never
    blocks: None means "not known yet"."""
    if 'ready' not in _GST:
        if not wait:
            warm_gst()
            return None
        thread = _GST.get('thread')
        if thread is not None:
            thread.join()
        else:
            _load_gst()
    return _GST['ready']


def warm_gst():
    """Load GStreamer on a worker thread, once; scenes that asked meanwhile are shown again when it is."""
    with _GST['lock']:
        if 'thread' in _GST or 'ready' in _GST:
            return
        _GST['thread'] = threading.Thread(target=_load_gst, args=(True,), name='gst-warm', daemon=True)
    _GST['thread'].start()


DMABUF_WARM_MS = 1000


def _warm_dmabuf():
    """GTK's video sink asks the display for its dmabuf formats, and the first ask sets up a Vulkan
    instance on the GTK thread (about 200 ms with software rendering). Ask once while the window is idle
    after opening, so the first room preview does not pay it."""
    display = Gdk.Display.get_default()
    if display is not None and hasattr(display, 'get_dmabuf_formats'):
        display.get_dmabuf_formats()
    return False


def _load_gst(notify=False):
    ready = False
    try:
        gi.require_version('Gst', '1.0')
        from gi.repository import Gst
        Gst.init(None)
        ready = Gst.ElementFactory.find('playbin3') is not None
        if ready:
            bound_decoders(Gst)
    except (ValueError, ImportError, GLib.Error):
        ready = False
    _GST['ready'] = ready
    if notify:
        GLib.idle_add(_gst_known)


def _gst_known():
    if _GST['ready']:
        GLib.timeout_add(DMABUF_WARM_MS, _warm_dmabuf, priority=GLib.PRIORITY_LOW)
    waiting, _GST['waiting'] = _GST['waiting'], []
    for scene, assets, motion in waiting:
        if scene.key == (assets.get('still'), assets.get('loop'), bool(motion)) and not scene.closed:
            scene.key = None
            scene.show_room(assets, motion)
    return False


# Scene loops and GStreamer. Clearing or finalizing a Gtk.MediaFile drops GTK's reference on its
# GstPlay. If GstPlay's own thread is posting a message at that moment (preroll, the position tick, a
# state change, or the stop that clear() itself requests), that thread holds the last reference: the
# player frees itself on its own thread, gst_play_main keeps using it and the window segfaults
# (g_object_unref <- gst_play_main). Each pipeline also leaves a GL display and context thread behind
# for good. So there is one Gtk.MediaFile per loop file for the life of the process, shared by the
# Scenes that show it and only ever played or paused, never cleared: the cost is bounded by the
# number of loops (LOOP_LIMIT) and flat once each has been shown.
#
# Most of what a loop cost was its decoder: libav's H.264 decoder starts one frame thread per core by
# default, each holding its own frames (about 120 MB per 1440x810 4:4:4 loop on 16 cores). One thread
# decodes a 24 fps scene loop in real time, so every libav video decoder the process creates is capped
# (bound_decoders). What remains per loop, paused or playing, is its reference frames and GTK's GL video
# sink: about 40 MB with software GL.
#
# A loop that no Scene has wanted for RELEASE_MS is stopped as well (GstPlay's own gst_play_stop: the
# pipeline goes to READY). That ends its streaming threads (source, typefind, demuxer, queues, decoder)
# and frees the decoder with its frames. Once it is at READY, GTK's video sink is taken out of the pipeline
# too (_load_shed), and the heap is trimmed after. The MediaFile, its GstPlay and the GstPlay thread stay:
# neither is unreffed, cleared or finalized, so this is not a teardown. Wanted again, the player gets a new
# sink and the loop prerolls from the start on its own threads while the picture keeps the last frame.
# Each stop leaves the old file source referenced (not by this code), so its file is closed (_sweep).
DECODER_THREADS = 1
LOOP_LIMIT = 12           # loop files that may hold a pipeline: the catalogue's, plus a few of your own
EXIT_PAUSE_MS = 1000      # at exit, how long the loops may take to come to rest
RELEASE_MS = 1000         # an unwanted loop waits this long before it stops (leaving a preview to enter keeps it)
TRIM_MS = 500             # after a release: close old sources' files and trim the heap (looked at again until done)
WARM_MS = 1000            # after the first shed: GDK's download set-up waits for this long without input, repaint
                          # or a change to which loops play
WARM_POLL_MS = 250
SETTLE_MS = 1000          # a shed sink's GL context still held by others (frames, a hardware decoder) is looked at
                          # again after this until only the leaked reference and ours are left (_Leaked)...
SETTLE_MAX_MS = 30000     # ... doubling the wait up to this while nothing can be dropped
SWEEP_TRIES = 20          # ... at most this many times (10 s)
_LOOPS = {}               # loop path -> _Loop
END_SLACK_US = 250_000    # a loop's timestamp this close to its duration is at the end of the stream
SHED_GTK = (4, 24, 0)      # the GTK whose video sink leaks its GL context (see _load_shed); others keep the sink
GST_MEDIA_FILE_FIELDS = 5  # GtkGstMediaFile's own fields after its parent (GTK 4.24), the GstPlay first
_PLAY = {}                # GstPlay/GStreamer calls through ctypes (_load_play) and the release sweep's work, or 'off'


def bound_decoders(Gst):
    """Cap the threads of every libav video decoder any pipeline in this process adds (once per process).

    Gtk.MediaFile does not expose its pipeline, so this hooks GstBin::element-added for every bin and
    caps a decoder when decodebin adds it, before it starts. PyGObject's own emission hooks corrupt
    the emission (GObject.add_emission_hook, 3.58), so the hook is GObject's public C API through ctypes.
    Without it the loops still play, only with libav's default of one thread per core."""
    if _GST.get('hook') is not None:
        return
    try:
        import ctypes
        gobject = ctypes.CDLL('libgobject-2.0.so.0')
        gst = ctypes.CDLL('libgstreamer-1.0.so.0')
    except OSError:
        _GST['hook'] = False
        return
    gobject.g_type_from_name.restype = ctypes.c_size_t
    gobject.g_value_get_object.restype = ctypes.c_void_p
    gobject.g_value_get_object.argtypes = [ctypes.c_void_p]
    gobject.g_signal_lookup.restype = ctypes.c_uint
    gobject.g_signal_lookup.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    gobject.g_signal_add_emission_hook.restype = ctypes.c_ulong
    gobject.g_signal_add_emission_hook.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                                   ctypes.c_void_p, ctypes.c_void_p]
    gobject.g_object_class_find_property.restype = ctypes.c_void_p
    gobject.g_object_class_find_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    gst.gst_element_get_factory.restype = ctypes.c_void_p
    gst.gst_element_get_factory.argtypes = [ctypes.c_void_p]
    gst.gst_element_factory_get_metadata.restype = ctypes.c_char_p
    gst.gst_element_factory_get_metadata.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    gst.gst_object_get_name.restype = ctypes.c_void_p
    gst.gst_object_get_name.argtypes = [ctypes.c_void_p]
    value_size = ctypes.sizeof(ctypes.c_size_t) + 2 * 8     # GValue: a GType and two 64-bit data words

    def cap(element):
        factory = gst.gst_element_get_factory(element)
        if not factory:
            return
        name = gst.gst_object_get_name(factory)
        decoder = ctypes.string_at(name).startswith(b'avdec_') if name else False
        gobject.g_free(ctypes.c_void_p(name))
        if (decoder and b'Video' in (gst.gst_element_factory_get_metadata(factory, b'klass') or b'') and
                gobject.g_object_class_find_property(ctypes.c_void_p.from_address(element), b'max-threads')):
            gobject.g_object_set(ctypes.c_void_p(element), b'max-threads', ctypes.c_int(DECODER_THREADS),
                                 ctypes.c_void_p(None))

    def added(_hint, count, values, _data):
        try:
            element = gobject.g_value_get_object(values + value_size) if count >= 2 else None
            if element:
                cap(element)
        except Exception:   # never let a failure here unhook the cap (a False return removes the hook)
            pass
        return 1

    hook = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p)(added)
    signal = gobject.g_signal_lookup(b'element-added', gobject.g_type_from_name(b'GstBin'))
    if not signal:
        _GST['hook'] = False
        return
    hook_id = gobject.g_signal_add_emission_hook(signal, 0, ctypes.cast(hook, ctypes.c_void_p), None, None)
    _GST['hook'] = hook     # held for the life of the process, like the loops
    # No Python callback may run once the interpreter is finalizing.
    import atexit
    atexit.register(gobject.g_signal_remove_emission_hook, ctypes.c_uint(signal), ctypes.c_ulong(hook_id))


class _Loop:
    def __init__(self, path):
        self.media = Gtk.MediaFile.new_for_filename(path)
        self.media.set_loop(True)
        self.media.set_muted(True)
        self.wanted = set()   # ids of the Scenes that want it playing now
        self.seam = 0         # the end-of-stream watch, connected while the loop plays
        self.wrap = 0         # the timeout that seeks back to the start when the stream ends
        self.player = gst_player(self.media)   # its GstPlay (borrowed, never reffed), or None: never released
        self.releasing = 0    # the timeout that stops it once nobody wants it
        self.released = False
        self.renderer = None  # its GtkGstPaintable (reffed) once its video sink was dropped
        self.shed = False     # its video sink is dropped: renewed before it plays again

    def want(self, scene, playing):
        (self.wanted.add if playing else self.wanted.discard)(id(scene))
        _Warm.busy()
        if self.wanted:
            if self.releasing:
                GLib.source_remove(self.releasing)
                self.releasing = 0
            if not self.seam:
                self.seam = self.media.connect('notify::timestamp', self._near_end)
            self.released = False
            if self.shed:
                self.shed = False
                _PLAY['renew'](self.player, self.renderer)
                scene_shedding.resumed()
            self.media.play()
        else:
            self.media.pause()
            if self.seam:
                self.media.disconnect(self.seam)
                self.seam = 0
            if self.wrap:
                GLib.source_remove(self.wrap)
                self.wrap = 0
            if self.player and not self.released and not self.releasing:
                self.releasing = GLib.timeout_add(RELEASE_MS, _Loop._release, self)

    @staticmethod
    def _release(loop):
        """Nobody wanted the loop for RELEASE_MS: stop its pipeline, keeping the player and the MediaFile."""
        loop.releasing = 0
        if not loop.wanted and not loop.released:
            loop.released = True
            source = _PLAY['source'](loop.player)
            _PLAY['stop'](loop.player)
            _PLAY['stopping'].append(loop)
            if source:
                _PLAY['sources'].append(source)
            _after_release()
        return False

    def _near_end(self, media, _spec):
        """set_loop(True) does not loop here (GTK 4.24, GStreamer 1.28): at the end of the stream the
        timestamp stops, still "playing" and not ended. It may stop at the duration or just short of it
        (3999 ms of a 4000 ms file), and no further notify comes. So once the timestamp is within
        END_SLACK_US of the end, the loop seeks back to the start itself when the remaining time has
        passed, on the same pipeline; the seek is asynchronous (GstPlay's thread)."""
        duration = media.get_duration()
        left = duration - media.get_timestamp()
        if duration <= 0 or left > END_SLACK_US or self.wrap or media.is_seeking():
            return
        self.wrap = GLib.timeout_add(max(0, left) // 1000, self._restart)

    def _restart(self):
        self.wrap = 0
        if self.wanted:
            if self.media.is_seeking():      # no notify may follow: try again shortly rather than freeze
                self.wrap = GLib.timeout_add(50, self._restart)
            else:
                self.media.seek(0)
        return False


def gst_player(media):
    """The GstPlay behind a GStreamer Gtk.MediaFile, or None when it cannot be found safely.

    GTK does not expose it. In GTK 4.24 GtkGstMediaFile's instance is its GtkMediaFile parent followed by
    the GstPlay and four more pointer-sized fields, so the pointer is read there only when the instance
    has exactly that size (another layout: None, and the loops stay paused as before), and used only when
    GObject confirms it is a GstPlay. The pointer is borrowed: the MediaFile holds the only reference for
    the life of the process (it is never cleared)."""
    if _PLAY.get('off'):
        return None
    import ctypes
    if 'stop' not in _PLAY:
        try:
            _load_play(ctypes)
        except (OSError, AttributeError):
            _PLAY['off'] = True      # loops then stay paused, never stopped, as before
            scene_shedding.decided('no_player')
            return None
    from gi.repository import GObject
    try:
        offset = GObject.type_query(Gtk.MediaFile.__gtype__).instance_size
        own = GObject.type_query(type(media).__gtype__)
        if (not own.type_name.startswith('GtkGstMediaFile') or
                own.instance_size != offset + GST_MEDIA_FILE_FIELDS * ctypes.sizeof(ctypes.c_void_p)):
            return None
        player = ctypes.c_void_p.from_address(_PLAY['address'](media.__gpointer__, None) + offset).value
    except (AttributeError, TypeError, ValueError):
        return None
    return player if player and _PLAY['is_a'](player, _PLAY['type']) else None


def _load_play(ctypes):
    """GstPlay, GStreamer and GIO calls through ctypes (PyGObject does not wrap the pointers involved)."""
    gobject = ctypes.CDLL('libgobject-2.0.so.0')
    gst = ctypes.CDLL('libgstreamer-1.0.so.0')
    gio = ctypes.CDLL('libgio-2.0.so.0')
    play = ctypes.CDLL('libgstplay-1.0.so.0')
    pointer, pointers = ctypes.c_void_p, [ctypes.c_void_p]
    play.gst_play_get_type.restype = ctypes.c_size_t
    play.gst_play_stop.argtypes = pointers
    play.gst_play_get_pipeline.argtypes, play.gst_play_get_pipeline.restype = pointers, pointer
    gobject.g_type_check_instance_is_a.argtypes = [pointer, ctypes.c_size_t]
    gobject.g_value_get_object.argtypes, gobject.g_value_get_object.restype = pointers, pointer
    gobject.g_value_reset.argtypes = gobject.g_value_unset.argtypes = pointers
    gobject.g_object_unref.argtypes = pointers
    gobject.g_type_name_from_instance.argtypes, gobject.g_type_name_from_instance.restype = pointers, ctypes.c_char_p
    gst.gst_bin_iterate_recurse.argtypes, gst.gst_bin_iterate_recurse.restype = pointers, pointer
    gst.gst_iterator_next.argtypes = [pointer, pointer]
    gst.gst_iterator_free.argtypes = pointers
    gst.gst_object_ref.argtypes, gst.gst_object_ref.restype = pointers, pointer
    gst.gst_object_unref.argtypes = pointers
    gst.gst_object_get_parent.argtypes, gst.gst_object_get_parent.restype = pointers, pointer
    gst.gst_element_get_state.argtypes = [pointer, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                          ctypes.c_uint64]
    gio.g_input_stream_close.argtypes = [pointer, pointer, pointer]
    address = ctypes.pythonapi.PyCapsule_GetPointer
    address.restype, address.argtypes = pointer, [ctypes.py_object, ctypes.c_char_p]

    def source(player):
        """The stream source GTK gave this player's pipeline and the stream it reads, both reffed, or None."""
        pipeline = play.gst_play_get_pipeline(player)
        if not pipeline:
            return None
        found, value = None, (ctypes.c_uint64 * 3)()      # a GValue
        elements = gst.gst_bin_iterate_recurse(pipeline)
        while found is None and gst.gst_iterator_next(elements, value) == 1:      # GST_ITERATOR_OK
            element = gobject.g_value_get_object(value)
            if element and gobject.g_type_name_from_instance(element) == b'GstGioStreamSrc':
                stream = ctypes.c_void_p()
                gobject.g_object_get(ctypes.c_void_p(element), b'stream', ctypes.byref(stream), None)
                found = (player, gst.gst_object_ref(element), stream.value) if stream.value else None
            gobject.g_value_reset(value)
        gobject.g_value_unset(value)
        gst.gst_iterator_free(elements)
        gst.gst_object_unref(pipeline)
        return found

    def close(held, give_up=False):
        """Close a stopped pipeline's old source's stream once that source is at NULL and no longer inside
        the player's pipeline (then nothing can read it); True when done with it. Giving up lets go of it
        unclosed."""
        player, element, stream = held
        state, pending = ctypes.c_int(), ctypes.c_int()
        gst.gst_element_get_state(element, ctypes.byref(state), ctypes.byref(pending), 0)
        root = gst.gst_object_ref(element)
        while True:                                # the outermost bin it is still inside, reffed
            parent = gst.gst_object_get_parent(root)
            if not parent:
                break
            gst.gst_object_unref(root)
            root = parent
        pipeline = play.gst_play_get_pipeline(player)
        dead = state.value == 1 and root != pipeline     # GST_STATE_NULL, and dropped from the pipeline
        gst.gst_object_unref(root)
        if pipeline:
            gst.gst_object_unref(pipeline)
        if dead:
            gio.g_input_stream_close(stream, None, None)
        elif not give_up:
            return False
        gobject.g_object_unref(stream)
        gst.gst_object_unref(element)
        return True

    def stopped(player):
        """Whether the player's pipeline has reached READY (or below): its decoder and frames are freed."""
        pipeline = play.gst_play_get_pipeline(player)
        if not pipeline:
            return True
        state, pending = ctypes.c_int(), ctypes.c_int()
        gst.gst_element_get_state(pipeline, ctypes.byref(state), ctypes.byref(pending), 0)
        gst.gst_object_unref(pipeline)
        return state.value <= 2 and pending.value == 0       # GST_STATE_READY, GST_STATE_VOID_PENDING

    def still(player):
        """Whether the player's pipeline is paused (or below) with no state change pending: nothing streams."""
        pipeline = play.gst_play_get_pipeline(player)
        if not pipeline:
            return True
        state, pending = ctypes.c_int(), ctypes.c_int()
        gst.gst_element_get_state(pipeline, ctypes.byref(state), ctypes.byref(pending), 0)
        gst.gst_object_unref(pipeline)
        return state.value <= 3 and pending.value == 0       # GST_STATE_PAUSED, GST_STATE_VOID_PENDING

    shed = renew = None
    gtk = (Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
    state = 'gtk'
    if gtk == SHED_GTK:
        state = 'active'
        try:
            shed, renew = _load_shed(ctypes, gobject, gst, play, pointer, pointers)
        except (OSError, AttributeError):     # no libgstgl: stopped loops keep their sink, as before
            state = 'no_libgstgl'
    scene_shedding.decided(state, '.'.join(map(str, gtk)))      # for `listening-roomctl inspect`
    _PLAY.update(stop=play.gst_play_stop, type=play.gst_play_get_type(), is_a=gobject.g_type_check_instance_is_a,
                 address=address, source=source, close=close, stopped=stopped, still=still, shed=shed, renew=renew,
                 unref=gobject.g_object_unref,
                 sources=[], stopping=[], tries=0)


class _Leaked:
    """The GL context references GTK 4.24.0's video sink leaks (see _load_shed), dropped only when proven.

    `refs(context)` reads a context's reference count, `unref` drops one, `refused(refs, sink_finalized)`
    reports a refusal (and stops shedding), `later(callback, ms)` calls back once after `ms`. Each context
    handed in carries one reference of ours, which is always dropped exactly once; the leaked one is dropped
    only while the leak is proven and nothing else holds the context.

    A sink still alive at a release (not finalized) refuses shedding from then on but disproves nothing: its
    own context is left alone, and the contexts kept from earlier, finalized sinks still drop their leaked
    reference once nothing else holds them. Only a count below two (no leaked reference after all) withdraws
    the proof, and with it every kept context goes back to dropping our own reference only.

    A kept context is looked at again after SETTLE_MS, then at twice the wait each time nothing could be
    dropped, up to SETTLE_MAX_MS: a loop that stays off screen keeps its last frame (and with it the context)
    without waking the process every second."""

    def __init__(self, refs, unref, refused, later):
        self.refs, self.unref, self.refused, self.later = refs, unref, refused, later
        self.proof = None         # True once a fresh sink showed the leak, False when it did not (refused)
        self.kept = []            # contexts of finalized sinks still held by something else (one ref ours)
        self.waiting = False
        self.wait_ms = SETTLE_MS

    def prove(self, context, sink_finalized):
        """A fresh sink nothing else has seen was dropped: its context (reffed), or None when it had none.
        Proven when the sink is finalized and exactly ours and the leaked reference are left: both go."""
        if context and sink_finalized and self.refs(context) == 2:
            self.unref(context)                                    # GTK 4.24.0's leaked reference
            self.unref(context)
            self.proof = True
        else:
            self.disproved(context, sink_finalized)
        return self.proof

    def keep(self, context, sink_finalized):
        """A shed sink's context (reffed). Its leaked reference goes once nothing else holds it. A sink not
        finalized refuses (its context is the sink's to use) without withdrawing the proof."""
        if not sink_finalized or not self.proof:      # the sink may still use it: never drop its reference
            self.refused(self.refs(context), sink_finalized)
            self.unref(context)
            return
        self.kept.append(context)
        self.wait_ms = SETTLE_MS
        self.settle()

    def settle(self, again=False):
        """Drop what can be dropped now; look again later while anything is kept (longer when `again` and
        nothing could be dropped)."""
        dropped = False
        for context in list(self.kept):
            count = self.refs(context)
            if count == 2:                            # ours and the leaked one: no one else holds it
                self.kept.remove(context)
                self.unref(context)                                # GTK 4.24.0's leaked reference
                self.unref(context)
                dropped = True
            elif count < 2:                           # no leaked reference after all
                self.kept.remove(context)
                self.disproved(context, True)         # every kept context is let go: look at none of them again
                return
        if dropped:
            self.wait_ms = SETTLE_MS
        elif again:
            self.wait_ms = min(self.wait_ms * 2, SETTLE_MAX_MS)
        if self.kept and not self.waiting:
            self.waiting = True
            self.later(self._again, self.wait_ms)

    def _again(self):
        self.waiting = False
        self.settle(again=True)
        return False

    def disproved(self, context, sink_finalized):
        """Not the known leak: report, stop dropping anything but our own references, for good."""
        self.proof = False
        self.refused(self.refs(context) if context else None, sink_finalized)
        for held in ([context] if context else []) + self.kept:
            self.unref(held)
        self.kept = []


def _load_shed(ctypes, gobject, gst, play, pointer, pointers):
    """Dropping a stopped loop's video sink, and giving its player a new one (GTK 4.24.0 only).

    A loop stopped at READY still holds GTK's video sink: GStreamer's GL upload chain with its frames
    and pools, and the GL display and context GtkGstSink creates for itself (two threads and, with
    software GL, most of the 35 MB a stopped loop kept). So once the pipeline is at READY, the sink is
    taken out of playbin (its own video-sink property) and the pipeline set to NULL, so playsink lets go
    of its video chain and the sink is finalized. GstPlay and the MediaFile are untouched. Wanted again,
    the player gets a new sink from the same GtkGstPaintable through GstPlay's public video-renderer
    property, as GstPlay did when GTK created it.

    GtkGstSink in GTK 4.24.0 does not unref the GstGLContext it created when it is finalized (its dispose
    clears every other object it holds; verified with GStreamer's leaks tracer: after the sink is gone, its
    creation reference is left, and the context keeps its thread and the GL display alive). Left so, every
    resume would leak one. That reference belongs to no one, so it is ours to drop, once the sink is gone.

    How many other references the context has is no evidence either way: GL frames hold it, and so does a
    hardware decoder (nvh264dec, vah264dec) that writes into GL memory, for as long as it keeps those
    buffers (it may go on using them after the sink is renewed). So the leak is proven once per process on
    a sink nothing else has seen: the first time a loop is shed, its renderer makes a fresh sink as GstPlay
    does, that sink's context is looked up (its own context query, reffed) and the sink dropped; with the
    sink finalized, exactly two references (ours and the leaked one) prove that this GTK leaks it, and both
    are dropped. Anything else refuses before any sink is taken out, and shedding stays off.

    With the leak proven, each shed sink's context is looked up before the sink goes, and kept (reffed)
    once the sink is confirmed finalized. While anything else holds it, it is left alone and looked at again
    (SETTLE_MS, backing off to SETTLE_MAX_MS); once only ours and the leaked reference are left (two), both
    are dropped. Fewer than two (the leak did not happen) or a sink that is not finalized refuses and stops
    shedding for the rest of the process (see _Leaked for what happens to contexts already kept). So a
    reference is only ever dropped when no one else holds the context."""
    gl = ctypes.CDLL('libgstgl-1.0.so.0')
    gl.gst_gl_context_get_type.restype = ctypes.c_size_t
    play.gst_play_video_renderer_get_type.restype = ctypes.c_size_t
    gobject.g_type_name_from_instance.argtypes, gobject.g_type_name_from_instance.restype = pointers, ctypes.c_char_p
    gobject.g_object_ref.argtypes, gobject.g_object_ref.restype = pointers, pointer
    gst.gst_element_set_state.argtypes = [pointer, ctypes.c_int]
    gst.gst_element_get_static_pad.argtypes, gst.gst_element_get_static_pad.restype = [pointer, ctypes.c_char_p], pointer
    gst.gst_query_new_context.argtypes, gst.gst_query_new_context.restype = [ctypes.c_char_p], pointer
    gst.gst_pad_query.argtypes = [pointer, pointer]
    gst.gst_query_parse_context.argtypes = [pointer, pointer]
    gst.gst_context_get_structure.argtypes, gst.gst_context_get_structure.restype = pointers, pointer
    gst.gst_mini_object_unref.argtypes = pointers
    gst.gst_object_ref_sink.argtypes, gst.gst_object_ref_sink.restype = pointers, pointer
    gobject.g_type_interface_peek.argtypes, gobject.g_type_interface_peek.restype = [pointer, ctypes.c_size_t], pointer
    finalized, tokens = set(), iter(range(1, 1 << 62))   # weak-ref tokens of finalized sinks; one new token per shed
    gone = ctypes.CFUNCTYPE(None, pointer, pointer)(lambda data, _where: finalized.add(data))
    gobject.g_object_weak_ref.argtypes = [pointer, type(gone), pointer]
    held = [gone]       # the callback lives as long as the process (a weak ref may fire late)

    def child(owner, name):
        out = pointer()
        gobject.g_object_get(pointer(owner), name, ctypes.byref(out), None)
        return out.value

    def refs(instance):
        return ctypes.c_uint.from_address(instance + ctypes.sizeof(pointer)).value

    def refused(refs_observed, sink_finalized):
        """Shedding stops for the rest of the process. Whether the leak stays proven is _Leaked's: a sink
        still alive does not withdraw it, so contexts kept from earlier sheds still drop their leak."""
        _PLAY['shed'] = None                                   # not the known case: stop shedding
        scene_shedding.refused(refs_observed, sink_finalized)

    leaked = _Leaked(refs, gst.gst_object_unref, refused, lambda callback, ms: GLib.timeout_add(ms, callback))

    def own_context(sink):
        """The GstGLContext a GtkGstSink answers its context query with, reffed, or None."""
        pad = gst.gst_element_get_static_pad(sink, b'sink')
        if not pad:
            return None
        query, context, found = gst.gst_query_new_context(b'gst.gl.local_context'), pointer(), pointer()
        if gst.gst_pad_query(pad, query):
            gst.gst_query_parse_context(query, ctypes.byref(context))
            structure = gst.gst_context_get_structure(context) if context.value else None
            if structure:
                gst.gst_structure_get(pointer(structure), b'context', ctypes.c_size_t(gl.gst_gl_context_get_type()),
                                      ctypes.byref(found), None)
        gst.gst_mini_object_unref(query)
        gst.gst_object_unref(pad)
        return found.value

    def gtk_sink(outer):
        """The GtkGstSink in a video sink (itself or the sink of a GstGLSinkBin), reffed, or None."""
        sink = None
        if outer:
            sink = child(outer, b'sink') if gobject.g_type_name_from_instance(outer) == b'GstGLSinkBin' else \
                gobject.g_object_ref(outer)
        if sink and gobject.g_type_name_from_instance(sink) != b'GtkGstSink':
            gobject.g_object_unref(sink)
            sink = None
        return sink

    def proven(renderer, player):
        """Whether this GTK leaks its sink's context, shown on a fresh sink made by the renderer (once)."""
        if leaked.proof is not None:
            return leaked.proof
        iface = gobject.g_type_interface_peek(pointer.from_address(renderer).value,   # the instance's class
                                              play.gst_play_video_renderer_get_type())
        create = ctypes.CFUNCTYPE(pointer, pointer, pointer).from_address(     # the interface's create_video_sink,
            iface + 2 * ctypes.sizeof(ctypes.c_size_t)) if iface else None    # after its GTypeInterface
        outer = create(renderer, player) if create else None
        if outer:
            gst.gst_object_ref_sink(outer)
        sink = gtk_sink(outer)
        context = own_context(sink) if sink else None
        token = next(tokens)
        if context:
            gobject.g_object_weak_ref(sink, gone, token)
        for instance in (sink, outer):
            if instance:
                gst.gst_object_unref(instance)
        proof = leaked.prove(context, token in finalized)
        finalized.discard(token)
        return proof

    def shed(player):
        """Drop the sink of a player whose pipeline is at READY; its renderer (reffed), or None when the
        sink is not GTK's (or shedding is refused) and nothing was done."""
        pipeline = play.gst_play_get_pipeline(player)
        if not pipeline:
            return None
        outer = child(pipeline, b'video-sink')
        sink = gtk_sink(outer)
        renderer = child(sink, b'paintable') if sink else None
        if renderer and not gobject.g_type_check_instance_is_a(renderer, play.gst_play_video_renderer_get_type()):
            gobject.g_object_unref(renderer)
            renderer = None
        context = own_context(sink) if renderer else None
        if context and not proven(renderer, player):
            gst.gst_object_unref(context)
            gobject.g_object_unref(renderer)
            renderer = context = None
        if renderer:
            token = next(tokens)     # never an address: a late notify for an old sink cannot vouch for a new one
            gobject.g_object_weak_ref(sink, gone, token)
        for instance in (sink, outer):
            if instance:
                gobject.g_object_unref(instance)
        if renderer:
            gobject.g_object_set(pointer(pipeline), b'video-sink', pointer(None), None)
            gst.gst_element_set_state(pipeline, 1)                         # GST_STATE_NULL
            if context:
                leaked.keep(context, token in finalized)
            finalized.discard(token)
        gst.gst_object_unref(pipeline)
        return renderer

    def renew(player, renderer):
        """A new video sink for a shed player, made by its renderer as GstPlay makes one."""
        gobject.g_object_set(pointer(player), b'video-renderer', pointer(renderer), None)

    return shed, renew


def _after_release():
    if not _PLAY.get('sweep'):
        _PLAY['sweep'] = GLib.timeout_add(TRIM_MS, _sweep)


class _Warm:
    """What counts as activity for _warm_download, hooked on every window while it waits."""
    quiet_since = 0           # GLib monotonic microseconds
    watches = []              # (frame clock, handler id)
    controllers = []          # (window, controller)

    @classmethod
    def busy(cls, *_args):
        cls.quiet_since = GLib.get_monotonic_time()
        return False          # an event controller's legacy handler: let the event through

    @classmethod
    def start(cls, media):
        """Arm _warm_download once for the life of the process (_PLAY['warmed'] stays set)."""
        if _PLAY.get('warmed'):
            return
        cls.busy()
        for window in Gtk.Window.list_toplevels():
            controller = Gtk.EventControllerLegacy()
            controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            controller.connect('event', cls.busy)
            window.add_controller(controller)
            cls.controllers.append((window, controller))
            clock = window.get_frame_clock()
            if clock is not None:
                cls.watches.append((clock, clock.connect('paint', cls.busy)))
        _PLAY['warmed'] = GLib.timeout_add(WARM_POLL_MS, _warm_download, media, priority=GLib.PRIORITY_LOW)

    @classmethod
    def stop(cls):
        for clock, handler in cls.watches:
            clock.disconnect(handler)
        for window, controller in cls.controllers:
            window.remove_controller(controller)
        cls.watches, cls.controllers = [], []


def _warm_download(media):
    """Once, after the first loop gives up its sink: download its last frame while the window is quiet.

    GDK sets up its dmabuf download path (with software GL, 150-270 ms on the GTK thread) the first time a
    frame needs it. Before sinks were dropped and renewed, the loops never needed it; a renewed sink's frames
    do, so without this the first loop shown again after a release paid for it as a stall. So it is paid
    once, when nothing has happened for WARM_MS: no input to any window (capture phase: every key, click,
    scroll and pointer move), no repaint of any window (page switches, animations, a playing scene) and no
    change to which loops play. Anything of the kind starts the wait over. Repaints are the frame clock's
    'paint' phase, which runs only for invalidated content ('after-paint' runs on every tick: the window
    keeps tick callbacks, so it would never be quiet). Returns True while it is still waiting."""
    if any(loop.wanted for loop in _LOOPS.values()) or \
            GLib.get_monotonic_time() - _Warm.quiet_since < WARM_MS * 1000:
        return True
    _Warm.stop()
    image = media.get_current_image()
    if isinstance(image, Gdk.Texture) and image.get_width() > 0:
        image.download(bytearray(image.get_width() * image.get_height() * 4), image.get_width() * 4)
    return False


def _sweep():
    """After releases: close the files the old sources still hold, then trim the heap.

    GTK 4.24 (or GStreamer 1.28) keeps a reference to a stopped pipeline's GTK stream source after the
    pipeline drops it, and with it the open loop file: one file per resume. Each one is closed once it is
    out of its pipeline at NULL; a source still in use (the loop resumed first) is let go unclosed.
    A stopped pipeline frees its decoder into the C heap on GstPlay's thread, and glibc keeps freed memory
    unless asked. A stopped pipeline at READY also gives up its video sink here (_load_shed). Once every
    stopped pipeline is at READY (or playing again), malloc_trim runs on a worker
    (it takes the heap locks), not on the GTK thread. Under load GstPlay's thread may be late, so this
    looks again, up to SWEEP_TRIES times."""
    _PLAY['sweep'] = 0
    _PLAY['sources'] = [source for source in _PLAY['sources'] if not _PLAY['close'](source)]
    stopping = []
    for loop in _PLAY['stopping']:
        if loop.released and not _PLAY['stopped'](loop.player):
            stopping.append(loop)
        elif loop.released and not loop.shed and _PLAY.get('shed'):
            renderer = _PLAY['shed'](loop.player)
            if renderer and loop.renderer:
                _PLAY['unref'](renderer)          # the same paintable, already held
            elif renderer:
                loop.renderer = renderer
            loop.shed = bool(renderer)
            if loop.shed:
                scene_shedding.shed()
                _Warm.start(loop.media)
    _PLAY['stopping'] = stopping
    if _PLAY['sources'] or _PLAY['stopping']:
        _PLAY['tries'] += 1
        if _PLAY['tries'] < SWEEP_TRIES:
            _after_release()
            return False
        for source in _PLAY['sources']:          # in use after all (resumed first): keep it open, drop our refs
            _PLAY['close'](source, give_up=True)
        _PLAY['sources'], _PLAY['stopping'] = [], []
    _PLAY['tries'] = 0
    try:
        import ctypes
        trim = ctypes.CDLL(None).malloc_trim
    except (OSError, AttributeError):
        return False
    threading.Thread(target=trim, args=(0,), name='heap-trim', daemon=True).start()
    return False


def shared_loop(path):
    """The loop for this file, or None when LOOP_LIMIT loops already exist (the scene shows its still)."""
    if pixel_catalogue.focal(path) is not None:
        # Live paintings do not own a GStreamer pipeline or consume a video slot.
        import next_pixel_scene
        return next_pixel_scene.shared_loop(path)
    loop = _LOOPS.get(path)
    if loop is None:
        if len(_LOOPS) >= LOOP_LIMIT:
            return None
        loop = _LOOPS[path] = _Loop(path)
    return loop


# A source that never fires holds the loops from C, so interpreter shutdown never finalizes one
# (that would be a teardown too); the process exits with them paused.
GLib.timeout_add_seconds(GLib.MAXINT32, lambda *_: True, _LOOPS)


def hold_main_context():
    """Make the calling (GTK) thread the owner of the default main context for the rest of the process.

    GTK's video sink hands each decoded frame to the default main context with g_main_context_invoke.
    When no thread owns that context, GLib runs the hand-off at once on the GStreamer streaming thread:
    the paintable invalidates and FocalPicture._changed runs there, off the GTK thread. Nobody owns the
    context after Gtk.Application.run() returns, nor between the iterations of a hand-pumped loop, so
    a loop still delivering frames while the interpreter shuts down called into Python on a streaming
    thread and the process died with SIGSEGV at exit. Owned, the hand-off waits in the context for the
    GTK thread instead (and is dropped at exit). Ownership is recursive, so run() and iteration() on
    this thread still work. Idempotent per thread."""
    context = GLib.MainContext.default()
    if not context.is_owner() and not context.acquire():
        raise RuntimeError('the default main context is owned by another thread')


def _rest_loops_at_exit():
    """Before the interpreter finalizes: pause every loop and wait (EXIT_PAUSE_MS at most) until each pipeline
    is paused or below, with no state change pending. Owning the main context covers a frame handed over
    while Python runs, but not the rest of the way out: with a room playing on Now when Ctrl+C ended the
    window, a frame was handed over after the last Python exit handler, ran on the streaming thread and
    called into the finalized interpreter (SIGSEGV). A paused pipeline hands over no frames. This is the
    pause a loop gets off screen: the MediaFile and its GstPlay (and its thread) stay, never cleared,
    stopped or finalized."""
    import time
    for loop in _LOOPS.values():
        if loop.media.get_playing():
            loop.media.pause()
    waiting = [loop for loop in _LOOPS.values() if loop.player is not None and 'still' in _PLAY]
    deadline = time.monotonic() + EXIT_PAUSE_MS / 1000
    while waiting and time.monotonic() < deadline:
        waiting = [loop for loop in waiting if not _PLAY['still'](loop.player)]
        if waiting:
            time.sleep(.01)


import atexit  # noqa: E402
atexit.register(_rest_loops_at_exit)


def _music_socket(name):
    """The music player's IPC socket, from the socket name the session reported (on the sampler's worker:
    without a name it reads the hub's state file)."""
    import player_core
    return player_core.radio_socket(None if name is None else {'radio_socket': name})


class Scene(Gtk.Overlay):
    """The room scene, full bleed: still art, or the reviewed loop (muted) when allowed.

    Two picture layers make a room change continuous: during a change the
    outgoing scene (with its light, as it was) stays underneath while the
    incoming one fades in over it; otherwise the lower layer is empty. Living
    light draws the room's light zones in the picture's own snapshot at the
    level a worker thread computes from the music (living_light.LevelSampler).
    """
    motion_delay_ms = 0
    delayed = 0             # the timeout that attaches a preview's loop
    closed = False
    status_owner = False    # only Now's scene publishes inspect's living-light report
    # Class defaults, so a Scene made without __init__ (the scene-cost suites' fakes) still works.
    on_now = mapped = minimized = held = lent = False
    living_enabled, living_reduced, living_music = True, False, False
    living_player = None    # which music player the level comes from (living_light.player_identity)
    _living_assets = _living_zones = _living_zones_key = _living_applied = _living_request = None
    _living_sampler = _living_last_status = None
    _living_retry = _living_failures = 0
    dissolve_listener = None
    _dissolve_id = _dissolve_start = 0
    _outgoing = None
    base = light = None
    DISSOLVE_FRAME_MS = 16
    LIVING_RETRY_MS = 2000  # a sampler ended while the session says this player plays: look again...
    LIVING_RETRIES = 3      # ...this many times, until a sampler reads a level or the player changes
    def __init__(self, motion_delay_ms=0, accessible_role=None):
        # Now's scene is a picture a screen reader can describe; preview scenes stay plain.
        super().__init__(**({'accessible_role': accessible_role} if accessible_role is not None else {}))
        # A preview waits out the double-click time before it attaches its loop: a second click (enter)
        # or the next card never pays for a pipeline, and skimmed cards never create one.
        self.motion_delay_ms = motion_delay_ms
        self.add_css_class('scene-fallback')
        self.base = ScenePicture()
        self.set_child(self.base)
        self.picture = ScenePicture()
        self.add_overlay(self.picture)
        self.light = self.picture      # the glow lives in the picture's snapshot
        self.media = self.loop = None
        self.error_handler = 0
        self.still = None
        self.key = None
        self.want_motion = False
        self.closed = False
        self.mapped = self.minimized = False
        # Living light: the window tells this scene whether it is Now, whether the
        # preference and reduced motion allow it, and whether music is playing.
        self.on_now = False
        self.living_enabled = True
        self.living_reduced = False
        self.living_music = False
        self.living_player = None
        self._living_assets = None
        self._living_zones = None
        self._living_zones_key = None
        self._living_applied = None
        self._living_request = None
        self._living_sampler = None
        self._living_retry = 0
        self._living_failures = 0
        self._living_last_status = None
        self.dissolve_listener = None   # started() / progress(fraction) / finished(), for overlays that fade along
        self._dissolve_id = 0
        self._dissolve_start = 0
        self._outgoing = None
        warm_gst()          # the first room with motion should not wait for GStreamer's registry scan
        # Plain functions, not closures over self: a handler holding its own widget is a cycle that
        # keeps every closed preview (and its loop) alive.
        self.connect('map', Scene._mapped, True)
        self.connect('unmap', Scene._mapped, False)

    @staticmethod
    def _mapped(scene, mapped):
        scene._visibility(mapped=mapped)

    @staticmethod
    def _failed(media, _spec, scene):
        # A late error on the outgoing side of a dissolve belongs to that loop.
        if media is scene.media and media.get_error() is not None:
            scene._fall_back()

    def set_living_context(self, on_now=False, enabled=True, reduced=False, music=False, player=None):
        """Tell the scene where it is and what may drive its lights; cheap when nothing changed.

        `music` says the app's own music player plays audibly, `player` which player that is: a new
        player (a room change) gets a new sampler, and the sampler's retries start again."""
        if (on_now, bool(enabled), bool(reduced), bool(music), player) == (
                self.on_now, self.living_enabled, self.living_reduced, self.living_music, self.living_player):
            return
        if (bool(music), player) != (self.living_music, self.living_player):
            self._living_failures = 0
            if self._living_retry:
                GLib.source_remove(self._living_retry)
                self._living_retry = 0
        self.on_now = bool(on_now)
        self.living_enabled = bool(enabled)
        self.living_reduced = bool(reduced)
        self.living_music = bool(music)
        self.living_player = player
        self._update_living()

    def _recount_candles(self):
        """Once a minute while Advent window's scene shows: a new week of Advent lights its candle even when Now
        does not redraw (paused or quiet music; Now ignores the minute)."""
        import advent_candles
        assets = getattr(self, '_living_assets', None)
        if getattr(self, 'closed', False) or not advent_candles.shows(assets):
            self._candle_timer = 0
            return False
        patches = advent_candles.patches(assets)
        if len(patches) != len(getattr(self.picture, 'patches', ())):
            self.picture.set_patches(patches)
        return True

    def show_room(self, assets, motion):
        import advent_candles
        patches = advent_candles.patches(assets)
        key = (assets.get('still'), assets.get('loop'), bool(motion))
        if key == self.key:
            if len(patches) != len(getattr(self.picture, 'patches', ())):     # a new week of Advent
                self.picture.set_patches(patches)
            return
        self._finish_dissolve()
        dissolve = bool(motion and self.on_now and self.key is not None and self.mapped
                        and self.picture.paintable is not None)
        if dissolve:
            # The outgoing layer keeps its frame and its light exactly as they are, so every frame of
            # the change is a blend of the two scenes; the light stops updating for the change.
            if self.delayed:
                GLib.source_remove(self.delayed)
                self.delayed = 0
            outgoing = {'loop': self.loop, 'media': self.media, 'handler': self.error_handler}
            self.loop = self.media = None
            self.error_handler = 0
            self.base.focal = self.picture.focal
            self.base.set_paintable(self.picture.paintable)
            self.base.set_tiles(self.picture.source_size, self.picture.tiles)
            self.base.patches = getattr(self.picture, 'patches', [])
            self.base.set_light_level(self.picture.level)
            # Set before anything below can ask for the light (attaching the loop does): none during the change.
            self._outgoing = outgoing
            self._stop_living('dissolving', state='idle')
            self.picture.set_opacity(0.)
            if self.dissolve_listener is not None:
                self.dissolve_listener.started()
        else:
            self._drop_media()
        self.key = key
        self.closed = False
        focal = pixel_catalogue.focal(assets.get('loop'))
        self.picture.focal = focal or pixel_catalogue.focal(assets.get('still')) or (.5, .42)
        ready = False
        if motion and assets.get('loop'):
            ready = True if focal else gst_ready(wait=False)
        if ready is None:   # still loading: the still now, the loop once GStreamer is known (_gst_known)
            _GST['waiting'].append((self, assets, motion))
        self.want_motion = bool(ready)
        still = assets.get('still') or assets.get('poster')
        self.still = texture = texture_for(still)
        self._living_assets = dict(assets)
        self.picture.fallback = texture
        self.picture.set_paintable(texture)
        if patches or getattr(self.picture, 'patches', None):
            self.picture.set_patches(patches)
        if advent_candles.shows(assets) and not getattr(self, '_candle_timer', 0):
            self._candle_timer = GLib.timeout_add_seconds(60, self._recount_candles)
        if self.want_motion and self.motion_delay_ms:
            self.delayed = GLib.timeout_add(self.motion_delay_ms, Scene._motion_due, self, assets['loop'])
        elif self.want_motion:
            self._attach(assets['loop'])
        if dissolve:
            self._dissolve_start = 0
            self._dissolve_id = GLib.timeout_add(self.DISSOLVE_FRAME_MS, Scene._dissolve_tick, self)
        else:
            self._update_living()

    @staticmethod
    def _dissolve_tick(scene):
        now = GLib.get_monotonic_time()
        if not scene._dissolve_start:
            # Timed from the first tick: the work of the change itself (the new still, the loop's
            # pipeline) must not eat into the dissolve the listener sees.
            scene._dissolve_start = now
        elapsed = (now - scene._dissolve_start) / 1e6
        progress = max(0., min(1., elapsed / living_light.DISSOLVE_SECONDS))
        if progress >= 1. or scene.closed:
            scene._dissolve_id = 0
            scene._finish_dissolve()
            return False
        scene.picture.set_opacity(progress)
        if scene.dissolve_listener is not None:
            scene.dissolve_listener.progress(progress)
        return True

    def _finish_dissolve(self):
        if self._dissolve_id:
            GLib.source_remove(self._dissolve_id)
            self._dissolve_id = 0
        outgoing, self._outgoing = self._outgoing, None
        if outgoing is None:
            return
        if outgoing['handler'] and outgoing['media'] is not None:
            try:
                outgoing['media'].disconnect(outgoing['handler'])
            except (TypeError, ValueError):
                pass
        loop = outgoing['loop']
        if loop is not None and loop is not self.loop:
            loop.want(self, False)
        self.picture.set_opacity(1.)
        self.base.set_light_level(0)
        self.base.set_tiles(None, None)
        self.base.set_paintable(None)
        if self.dissolve_listener is not None:
            self.dissolve_listener.finished()
        self._update_living()

    # ---- living light -------------------------------------------------------

    def _update_living(self):
        if self.closed:
            self._stop_living('closed', state='idle')
            return
        if self._outgoing is not None:
            self._stop_living('dissolving', state='idle')
            return
        if not self.on_now:
            self._stop_living('not on now', state='idle')
            return
        if not self.living_enabled:
            self._stop_living('preference', state='off')
            return
        if self.living_reduced:
            self._stop_living('reduced motion', state='off')
            return
        if not self.mapped or self.minimized:
            self._stop_living('hidden', state='idle')
            return
        if not self.living_music:
            self._stop_living('no level', state='off')
            return
        assets = self._living_assets or {}
        still = assets.get('still') or assets.get('poster')
        # Pixel scenes author their own light on the full plate. A music-driven
        # overlay for a prepared 16:9 movie would light the wrong pixels.
        if not still or pixel_catalogue.focal(still) is not None:
            self._stop_living('no zones', state='off', zones=0)
            return
        key = (assets.get('id'), still)
        zones = self._living_zones
        if self._living_zones_key != key or zones is None:
            if self._living_request != key:
                self._living_request = key
                self._request_zones(dict(assets), key)
            self._stop_living('preparing zones', state='idle', keep_request=True)
            return
        # The overlay must cover-fit the same picture as the layer below it: the
        # loop's prepared 16:9 frame when motion shows, the still otherwise.
        aligned = 'scene' if self.media is not None and zones.get('scene') else 'still'
        data = zones['scene'] if aligned == 'scene' else zones
        if not zones.get('zones') or not data.get('zones') or not data.get('tiles'):
            self._stop_living('no zones', state='off', zones=0)
            return
        if self._living_applied != (key, aligned):
            self.light.set_tiles(data['size'], [(tile['rgba'], tile['size'], tile['rect']) for tile in data['tiles']])
            self._living_applied = (key, aligned)
        sampler = self._living_sampler
        if sampler is not None and sampler.player != self.living_player:
            self._stop_living(None, state=None)     # another player now: sample that one
            sampler = None
        if sampler is None:
            if self._living_retry:
                return                              # a retry is due; the last report stands
            if self._living_failures >= self.LIVING_RETRIES:
                self._stop_living('no level', state='off')
                return
            self._start_sampler()
        self._publish_living('active', None, zones['zones'])

    def _request_zones(self, assets, key):
        """Build the zones on a short-lived thread: builds are rare (cached per room), and a
        persistent worker would be one more thread for the whole life of the window."""
        ref = weakref.ref(self)

        def build():
            try:
                zones = living_light.load_zones(assets)
            except Exception:   # noqa: BLE001 - a broken still means no zones, never a crash
                zones = None
            GLib.idle_add(Scene._zones_built, ref, key, zones)
        threading.Thread(target=build, name='living-light-zones', daemon=True).start()

    @staticmethod
    def _zones_built(ref, key, zones):
        scene = ref()
        if scene is not None:
            scene._zones_ready(key, zones)
        return False

    def _zones_ready(self, key, zones):
        if self._living_request != key:
            return
        self._living_request = None
        self._living_zones = zones or {'zones': 0, 'tiles': [], 'scene': None}
        self._living_applied = None
        self._living_zones_key = key
        self._update_living()

    def _start_sampler(self):
        """Sample the music player's level on a worker; only a visible change of level reaches GTK."""
        ref = weakref.ref(self)
        pending = {'level': None}
        lock = threading.Lock()
        player = self.living_player
        name = player[0] if isinstance(player, tuple) and player else None
        sampler = living_light.LevelSampler(lambda: _music_socket(name))
        sampler.player = player

        def on_level(level):
            with lock:
                waiting = pending['level'] is not None
                pending['level'] = level
            if not waiting:      # one idle callback at a time: GTK applies the latest level
                GLib.idle_add(Scene._light_level, ref, sampler, pending, lock)

        sampler.on_level = on_level
        sampler.on_end = lambda reason: GLib.idle_add(Scene._light_ended, ref, sampler)
        self._living_sampler = sampler
        sampler.start()

    @staticmethod
    def _light_level(ref, sampler, pending, lock):
        with lock:
            level, pending['level'] = pending['level'], None
        scene = ref()
        if scene is not None and scene._living_sampler is sampler and level is not None:
            scene.light.set_light_level(level)
        return False

    @staticmethod
    def _light_ended(ref, sampler):
        """The music player paused, went idle or went away (the light has already settled)."""
        scene = ref()
        if scene is None or scene._living_sampler is not sampler:
            return False
        scene._stop_living('no level', state='off')
        # The session may not have caught up yet (a pause it has not seen, a player still starting).
        # A new player, or a change of context, starts a sampler at once; for the same player, look
        # again a few times. A sampler that read a level earns the player its retries back.
        scene._living_failures = 0 if sampler.healthy else scene._living_failures + 1
        if scene.living_music and scene.on_now and scene._living_failures < Scene.LIVING_RETRIES:
            scene._living_retry = GLib.timeout_add(Scene.LIVING_RETRY_MS, Scene._living_retry_due, ref)
        return False

    @staticmethod
    def _living_retry_due(ref):
        scene = ref()
        if scene is not None and scene._living_retry:
            scene._living_retry = 0
            scene._update_living()
        return False

    def _stop_living(self, reason, state='off', zones=None, keep_request=False):
        if not keep_request:
            self._living_request = None
        if self._living_retry:
            GLib.source_remove(self._living_retry)
            self._living_retry = 0
        sampler, self._living_sampler = self._living_sampler, None
        if sampler is not None:
            sampler.stop()
        if self.light is not None:
            self.light.set_light_level(0)
        if state:
            if zones is None:
                zones = (self._living_zones or {}).get('zones', 0)
            self._publish_living(state, reason, zones)

    def _publish_living(self, state, reason, zones):
        """Write inspect's report on a change of state; while active the sampler refreshes it."""
        # Previews and mini surfaces never write the report. Now's scene does,
        # including the moment it leaves Now, so inspect does not keep saying
        # "active" for a room that is no longer showing.
        if not self.status_owner:
            return
        value = {'state': state, 'rate': 0., 'zones': int(zones or 0), 'sample_rate': 0., 'zone_count': int(zones or 0)}
        if reason:
            value['reason'] = reason
        if state == 'active' and self._living_sampler is not None:
            self._living_sampler.report(value)
        if value != self._living_last_status:
            self._living_last_status = value
            living_light.publish_status(value)   # never the disk on the GTK thread


    @staticmethod
    def _motion_due(scene, path):
        scene.delayed = 0
        if scene.want_motion and not scene.closed:
            scene._attach(path)
        return False

    def _attach(self, path):
        loop = shared_loop(path)
        if loop is None or loop.media.get_error() is not None:
            # Too many loops already, or this one failed before: still art, like _fall_back.
            self.want_motion = False
            return
        self.loop = loop
        self.media = media = loop.media
        self.error_handler = media.connect('notify::error', Scene._failed, self)
        self.picture.set_paintable(self.still if self.lent else media)
        self._visibility(mapped=self.get_mapped())

    def _fall_back(self):
        self._drop_media()
        self.picture.set_paintable(self.still)
        self._update_living()

    def _drop_media(self):
        """Let go of the shared loop: it pauses when no Scene wants it; it is never cleared."""
        if self.delayed:
            GLib.source_remove(self.delayed)
            self.delayed = 0
        if self.loop is not None:
            loop, self.loop, self.media = self.loop, None, None
            if self.error_handler:
                loop.media.disconnect(self.error_handler)
            self.error_handler = 0
            if self.picture.paintable is loop.media:
                self.picture.set_paintable(self.still)
            loop.want(self, False)

    def _visibility(self, mapped=None, minimized=None):
        """Play only while the window is on screen: mapped and not minimized or suspended."""
        self.mapped = self.mapped if mapped is None else mapped
        self.minimized = self.minimized if minimized is None else minimized
        if self.loop is not None:
            self.loop.want(self, self.mapped and not self.minimized and not self.held and not self.lent)
        self._update_living()

    def lend(self, lent):
        """The vista is popped out: this scene shows its still and leaves the loop to the popped window."""
        if bool(lent) == self.lent:
            return
        self.lent = bool(lent)
        if self.loop is not None:
            self.picture.set_paintable(self.still if self.lent else self.loop.media)
        self._visibility()

    def hold(self, held):
        """Pause the loop (the vista is paused) or let it play again while on screen."""
        if bool(held) != self.held:
            self.held = bool(held)
            self._visibility()

    @property
    def playing_motion(self):
        return self.loop is not None and id(self) in self.loop.wanted and self.media.get_playing()

    def close(self):
        self.closed = True
        self.on_now = False
        self._finish_dissolve()
        self._stop_living('closed', state='idle')
        self._drop_media()


def pop_button(icon, name, popover):
    button = Gtk.MenuButton(icon_name=icon, popover=popover)
    button.add_css_class('header-pill')
    name_it(button, name)
    return button


def menu_item(text, callback, popover=None, css=('flat',)):
    item = Gtk.Button(label=text)
    for cls in css:
        item.add_css_class(cls)
    item.get_child().set_xalign(0.)

    def clicked(*_):
        if popover is not None:
            popover.popdown()
        callback()
    item.connect('clicked', clicked)
    return item


class TimerPopover(Gtk.Popover):
    """Break, Wind down, Dim the scene and Cancel; nothing starts until chosen."""
    def __init__(self, choose):
        super().__init__()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6)
        box.append(label('Timer', ['heading', 'dim-label']))
        self.cancel = None
        for kind, text in (('break', 'Break 10 min'), ('wind_down', 'Wind down 30 min'), ('dim', 'Dim the scene 30 min')):
            box.append(menu_item(text, lambda kind=kind: choose(kind), self))
        self.cancel = menu_item('Cancel', lambda: choose('cancel'), self)
        box.append(Gtk.Separator())
        box.append(self.cancel)
        self.set_child(box)
        self.set_running(False)

    def set_running(self, running):
        self.cancel.set_sensitive(running)
        self.cancel.set_tooltip_text(None if running else 'No timer is running')


class OutputPopover(Gtk.Popover):
    """Owned-stream outputs, Test sound and system volume."""
    def __init__(self, choose, test, set_system_volume, opened):
        super().__init__()
        self.choose = choose
        self.updating = False
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8, margin_bottom=8,
                           margin_start=8, margin_end=8)
        self.box.set_size_request(280, -1)
        self.box.append(label('Output', ['heading']))
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.box.append(self.list)
        self.box.append(Gtk.Separator())
        self.box.append(menu_item('Test sound', test, None))
        self.box.append(label('System volume', ['dim-label']))
        self.system = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        name_it(self.system, 'System volume', None)
        self.system.connect('value-changed', lambda scale: None if self.updating else set_system_volume(round(scale.get_value())))
        self.box.append(self.system)
        self.set_child(self.box)
        self.connect('show', lambda *_: opened())
        self.buttons = []
        self.group = None

    def show_outputs(self, outputs, preferred, system_percent):
        self.updating = True
        while self.list.get_first_child():
            self.list.remove(self.list.get_first_child())
        self.buttons, first = [], None
        for name, text in [(None, 'System output')] + [(item['name'], item.get('description') or item['name'])
                                                       for item in outputs]:
            button = Gtk.CheckButton(label=text)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.set_active(name == preferred)
            button.connect('toggled', lambda b, n=name: b.get_active() and not self.updating and self.choose(n))
            self.list.append(button)
            self.buttons.append(button)
        self.system.set_sensitive(system_percent is not None)
        if system_percent is not None:
            self.system.set_value(float(system_percent))
        self.updating = False
