"""A small ctypes binding of libmpv: the client API and the software render API.

Only what the window's embedded video player (``embedded_video``) uses. The library is
``$LISTENING_LIBMPV`` (the package sets it to its own mpv's ``libmpv.so.2``), else whatever
``ctypes.util.find_library('mpv')`` finds. ``load()`` raises ``Unavailable`` without one, so the
caller can fall back to the standalone player window.
"""
import ctypes
import ctypes.util
import locale
import os
from ctypes import (CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_double, c_int, c_int64, c_size_t,
                    c_uint64, c_void_p)

EVENT_SHUTDOWN, EVENT_START_FILE, EVENT_END_FILE, EVENT_FILE_LOADED = 1, 6, 7, 8
EVENT_VIDEO_RECONFIG, EVENT_PLAYBACK_RESTART, EVENT_PROPERTY_CHANGE = 17, 21, 22
FORMAT_NONE, FORMAT_STRING, FORMAT_FLAG, FORMAT_INT64, FORMAT_DOUBLE = 0, 1, 3, 4, 5
END_FILE_REASONS = {0: 'eof', 2: 'stop', 3: 'quit', 4: 'error', 5: 'redirect'}

RENDER_PARAM_API_TYPE, RENDER_PARAM_SKIP_RENDERING = 1, 13
RENDER_PARAM_SW_SIZE, RENDER_PARAM_SW_FORMAT, RENDER_PARAM_SW_STRIDE, RENDER_PARAM_SW_POINTER = 17, 18, 19, 20
RENDER_UPDATE_FRAME = 1


class Unavailable(Exception):
    """libmpv is missing or too old for the render API."""


class Error(Exception):
    pass


class _RenderParam(Structure):
    _fields_ = [('type', c_int), ('data', c_void_p)]


class _Event(Structure):
    _fields_ = [('event_id', c_int), ('error', c_int), ('reply_userdata', c_uint64), ('data', c_void_p)]


class _EventProperty(Structure):
    _fields_ = [('name', c_char_p), ('format', c_int), ('data', c_void_p)]


class _EventEndFile(Structure):
    _fields_ = [('reason', c_int), ('error', c_int)]


WAKEUP = CFUNCTYPE(None, c_void_p)
UPDATE = CFUNCTYPE(None, c_void_p)

_lib = None


def load():
    """The loaded library (once per process); raises Unavailable."""
    global _lib
    if _lib is not None:
        return _lib
    name = os.environ.get('LISTENING_LIBMPV') or ctypes.util.find_library('mpv') or 'libmpv.so.2'
    try:
        lib = ctypes.CDLL(name)
        lib.mpv_render_context_create
    except (OSError, AttributeError) as error:
        raise Unavailable('libmpv is unavailable: ' + str(error)) from None
    signatures = {
        'mpv_create': (c_void_p, []),
        'mpv_initialize': (c_int, [c_void_p]),
        'mpv_terminate_destroy': (None, [c_void_p]),
        'mpv_set_option_string': (c_int, [c_void_p, c_char_p, c_char_p]),
        'mpv_set_property_string': (c_int, [c_void_p, c_char_p, c_char_p]),
        'mpv_set_property': (c_int, [c_void_p, c_char_p, c_int, c_void_p]),
        'mpv_set_property_async': (c_int, [c_void_p, c_uint64, c_char_p, c_int, c_void_p]),
        'mpv_get_property': (c_int, [c_void_p, c_char_p, c_int, c_void_p]),
        'mpv_command': (c_int, [c_void_p, POINTER(c_char_p)]),
        'mpv_command_async': (c_int, [c_void_p, c_uint64, POINTER(c_char_p)]),
        'mpv_observe_property': (c_int, [c_void_p, c_uint64, c_char_p, c_int]),
        'mpv_wait_event': (POINTER(_Event), [c_void_p, c_double]),
        'mpv_set_wakeup_callback': (None, [c_void_p, WAKEUP, c_void_p]),
        'mpv_free': (None, [c_void_p]),
        'mpv_error_string': (c_char_p, [c_int]),
        'mpv_render_context_create': (c_int, [POINTER(c_void_p), c_void_p, POINTER(_RenderParam)]),
        'mpv_render_context_set_update_callback': (None, [c_void_p, UPDATE, c_void_p]),
        'mpv_render_context_update': (c_uint64, [c_void_p]),
        'mpv_render_context_render': (c_int, [c_void_p, POINTER(_RenderParam)]),
        'mpv_render_context_report_swap': (None, [c_void_p]),
        'mpv_render_context_free': (None, [c_void_p]),
    }
    for function, (result, arguments) in signatures.items():
        handle = getattr(lib, function)
        handle.restype, handle.argtypes = result, arguments
    _lib = lib
    return lib


def _check(code, what):
    if code < 0:
        raise Error('%s: %s' % (what, load().mpv_error_string(code).decode()))
    return code


def _text(value):
    if isinstance(value, bool):
        value = 'yes' if value else 'no'
    return str(value).encode()


class Handle:
    """One mpv core. Methods are safe from any thread; events are read with ``events()``."""

    def __init__(self, options):
        self.lib = load()
        # libmpv refuses a non-C numeric locale (GTK sets the user's); numbers are never formatted by locale here.
        locale.setlocale(locale.LC_NUMERIC, 'C')
        self.handle = self.lib.mpv_create()
        if not self.handle:
            raise Error('mpv could not be created')
        try:
            for key, value in options.items():
                _check(self.lib.mpv_set_option_string(self.handle, key.encode(), _text(value)), 'option ' + key)
            _check(self.lib.mpv_initialize(self.handle), 'initialize')
        except Error:
            self.lib.mpv_terminate_destroy(self.handle)
            self.handle = None
            raise
        self._wakeup = None

    def command(self, *args):
        array = (c_char_p * (len(args) + 1))(*[_text(item) for item in args], None)
        _check(self.lib.mpv_command(self.handle, array), args[0])

    def command_async(self, *args):
        array = (c_char_p * (len(args) + 1))(*[_text(item) for item in args], None)
        _check(self.lib.mpv_command_async(self.handle, 0, array), args[0])

    def set(self, name, value):
        if isinstance(value, float) or (isinstance(value, int) and not isinstance(value, bool)):
            number = c_double(float(value))
            _check(self.lib.mpv_set_property(self.handle, name.encode(), FORMAT_DOUBLE, byref(number)), name)
        else:
            _check(self.lib.mpv_set_property_string(self.handle, name.encode(), _text(value)), name)

    def set_async(self, name, value):
        """Set a property without waiting for the core (safe on a UI thread: never blocks on playback)."""
        text = c_char_p(_text(value))
        _check(self.lib.mpv_set_property_async(self.handle, 0, name.encode(), FORMAT_STRING, byref(text)), name)

    def get(self, name, kind=float):
        """A property as float, bool or str; None when it is unavailable."""
        if kind is str:
            pointer = c_char_p()
            if self.lib.mpv_get_property(self.handle, name.encode(), FORMAT_STRING, byref(pointer)) < 0:
                return None
            try:
                return pointer.value.decode(errors='replace')
            finally:
                self.lib.mpv_free(pointer)
        value, fmt = (c_int(), FORMAT_FLAG) if kind is bool else (c_double(), FORMAT_DOUBLE)
        if self.lib.mpv_get_property(self.handle, name.encode(), fmt, byref(value)) < 0:
            return None
        return bool(value.value) if kind is bool else value.value

    def observe(self, name, kind=float):
        fmt = {float: FORMAT_DOUBLE, bool: FORMAT_FLAG, str: FORMAT_STRING, None: FORMAT_NONE}[kind]
        _check(self.lib.mpv_observe_property(self.handle, 0, name.encode(), fmt), 'observe ' + name)

    def on_wakeup(self, callback):
        """``callback()`` runs on an mpv thread whenever events wait; it must not call mpv."""
        self._wakeup = WAKEUP(lambda _data: callback())
        self.lib.mpv_set_wakeup_callback(self.handle, self._wakeup, None)

    def events(self):
        """Every pending event as (name, value): ('property', (name, value)), ('end-file', reason), …"""
        while self.handle:
            event = self.lib.mpv_wait_event(self.handle, 0).contents
            kind = event.event_id
            if kind == 0:
                return
            if kind == EVENT_PROPERTY_CHANGE:
                prop = ctypes.cast(event.data, POINTER(_EventProperty)).contents
                value = None
                if prop.data:
                    if prop.format == FORMAT_DOUBLE:
                        value = ctypes.cast(prop.data, POINTER(c_double)).contents.value
                    elif prop.format == FORMAT_FLAG:
                        value = bool(ctypes.cast(prop.data, POINTER(c_int)).contents.value)
                    elif prop.format == FORMAT_INT64:
                        value = ctypes.cast(prop.data, POINTER(c_int64)).contents.value
                    elif prop.format == FORMAT_STRING:
                        raw = ctypes.cast(prop.data, POINTER(c_char_p)).contents.value
                        value = raw.decode(errors='replace') if raw is not None else None
                yield 'property', (prop.name.decode(), value)
            elif kind == EVENT_END_FILE:
                end = ctypes.cast(event.data, POINTER(_EventEndFile)).contents
                yield 'end-file', END_FILE_REASONS.get(end.reason, 'other')
            elif kind == EVENT_START_FILE:
                yield 'start-file', None
            elif kind == EVENT_FILE_LOADED:
                yield 'file-loaded', None
            elif kind == EVENT_PLAYBACK_RESTART:
                yield 'playback-restart', None
            elif kind == EVENT_VIDEO_RECONFIG:
                yield 'video-reconfig', None
            elif kind == EVENT_SHUTDOWN:
                yield 'shutdown', None
                return

    def destroy(self):
        handle, self.handle = self.handle, None
        if handle:
            self.lib.mpv_terminate_destroy(handle)


class SoftwareRenderer:
    """The software render API. Every method must be called from the one render thread."""

    def __init__(self, handle, on_update):
        self.lib = handle.lib
        context = c_void_p()
        api = ctypes.create_string_buffer(b'sw')
        params = (_RenderParam * 2)(_RenderParam(RENDER_PARAM_API_TYPE, ctypes.cast(api, c_void_p)),
                                    _RenderParam(0, None))
        _check(self.lib.mpv_render_context_create(byref(context), handle.handle, params), 'render context')
        self.context = context
        self._update = UPDATE(lambda _data: on_update())
        self.lib.mpv_render_context_set_update_callback(self.context, self._update, None)
        self._format = ctypes.create_string_buffer(b'rgb0')

    def frame_due(self):
        return bool(self.lib.mpv_render_context_update(self.context) & RENDER_UPDATE_FRAME)

    def render(self, width, height, buffer, stride):
        """Draw the current frame into ``buffer`` (rgb0, ``stride`` bytes per row)."""
        size = (c_int * 2)(width, height)
        stride_value = c_size_t(stride)
        params = (_RenderParam * 5)(
            _RenderParam(RENDER_PARAM_SW_SIZE, ctypes.cast(size, c_void_p)),
            _RenderParam(RENDER_PARAM_SW_FORMAT, ctypes.cast(self._format, c_void_p)),
            _RenderParam(RENDER_PARAM_SW_STRIDE, ctypes.cast(byref(stride_value), c_void_p)),
            _RenderParam(RENDER_PARAM_SW_POINTER, ctypes.cast(buffer, c_void_p)),
            _RenderParam(0, None))
        _check(self.lib.mpv_render_context_render(self.context, params), 'render')

    def skip(self):
        """Account for the frame without drawing it (nothing shows the video)."""
        flag = c_int(1)
        params = (_RenderParam * 2)(_RenderParam(RENDER_PARAM_SKIP_RENDERING, ctypes.cast(byref(flag), c_void_p)),
                                    _RenderParam(0, None))
        _check(self.lib.mpv_render_context_render(self.context, params), 'render')

    def free(self):
        context, self.context = self.context, None
        if context:
            self.lib.mpv_render_context_free(context)
