"""One plate-space coordinate system for the scene editor, its masks and control points."""
from copy import deepcopy
import math

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, Graphene, Gsk, Gtk

from pixel_edit import GEOMETRY, points as vertices, stroke_bounds

INK = (.388, .863, .78)
CUT = (1., .66, .35)
DARK = (.025, .06, .08)


def _clamp(value, low, high):
    return min(high, max(low, value))


def _shapes(layer):
    for field in GEOMETRY:
        if field in layer:
            for index, shape in enumerate([layer[field]] if field == 'path' else layer[field]):
                yield field, index, shape


def _xy(field, point):
    return point[1:3] if field == 'strokes' else point[:2]


def _move(layer, selection, x, y, width, height):
    """Preserve the time and width of a stroke node, including at the plate edge."""
    field, _, j = selection
    points = vertices(layer, selection)
    if field == 'strokes':
        horizontal, vertical, _ = stroke_bounds(points, j, width, height)
        x, y = _clamp(x, *horizontal), _clamp(y, *vertical)
    else:
        x, y = _clamp(x, 0, width-1), _clamp(y, 0, height-1)
        if field == 'path' and [x, y] in points:
            return layer
    if [x, y] == _xy(field, points[j]):
        return layer
    result = deepcopy(layer)
    start = int(field == 'strokes')
    vertices(result, selection)[j][start:start+2] = [x, y]
    return result


def _append(layer, tool, draft, width):
    """Consume one complete drawing as a single undoable edit."""
    result = deepcopy(layer)
    if tool == 'path':
        result['path'] = draft
        return result, (tool, 0, len(draft)-1)
    if tool == 'strokes':
        stroke, step = [], 0
        for x, y in draft:
            if stroke:
                step += max(1, round(abs(y - stroke[-1][2]) / 4))
            size = min(4, 2*x + 1, 2*(width-x) - 1)
            stroke.append([step, x, y, size])
        draft = stroke
    result.setdefault(tool, []).append(draft)
    return result, (tool, len(result[tool])-1, len(draft)-1)


class Canvas(Gtk.Widget):
    """A texture with editable guides. The caller owns the source and undo history."""

    def __init__(self, on_edit, on_select, on_hover, on_zoom):
        super().__init__(hexpand=True, vexpand=True, focusable=True, overflow=Gtk.Overflow.HIDDEN)
        self.on_edit, self.on_select, self.on_hover, self.on_zoom = on_edit, on_select, on_hover, on_zoom
        self.texture = self.mask_texture = self.layer = self.selection = None
        self.width_px = self.height_px = 0
        self.scale = 1.
        self.left = self.top = 0.
        self.fitted = True
        self._size = (0, 0)
        self.tool, self.guides = 'edit', True
        self.draft = []
        self.pick = self.probe = None
        self._moving = self._panning = self._mouse = None
        self._changed = False
        self.background = Gdk.RGBA()
        self.background.parse('#0c1015')
        self.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                             ['Scene canvas', 'Scroll to zoom. Middle-drag to pan. Double-click to finish a shape.'])
        self.click = Gtk.GestureClick(button=1)
        self.click.connect('pressed', self._pressed)
        self.add_controller(self.click)
        self.drag = self._drag_gesture(1)
        self.middle = self._drag_gesture(2)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', self._motion)
        motion.connect('leave', self._leave)
        self.add_controller(motion)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.connect('scroll', self._scroll)
        self.add_controller(wheel)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._key)
        self.add_controller(keys)

    def _drag_gesture(self, button):
        drag = Gtk.GestureDrag(button=button)
        drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._drag)
        drag.connect('drag-end', self._end)
        self.add_controller(drag)
        return drag

    def set_frame(self, texture, mask_texture=None):
        self.texture, self.mask_texture = texture, mask_texture
        size = (texture.get_width(), texture.get_height()) if texture is not None else (0, 0)
        if size != (self.width_px, self.height_px):
            self.width_px, self.height_px = size
            self.draft = []
            self._moving = self._panning = None
            self.fit()
        self.queue_draw()

    def set_layer(self, layer, selection=None):
        if layer is None or self.layer is None or layer['id'] != self.layer['id']:
            self._moving = None
            self.draft = []
        self.layer, self.selection = layer, selection
        self.queue_draw()

    def set_tool(self, mode):
        if mode != self.tool:
            self.cancel()
        self.tool = mode
        self._cursor()
        self.queue_draw()

    def set_guides(self, visible):
        self.guides = bool(visible)
        self.queue_draw()

    def do_size_allocate(self, width, height, baseline):
        old_width, old_height = self._size
        self._size = width, height
        if self.fitted or self.scale <= self._minimum():
            self.fit()
        else:
            self._position(self.left + (width-old_width)/2, self.top + (height-old_height)/2)

    def _minimum(self):
        if not self.width_px or min(self._size) <= 0:
            return 1.
        return min(self._size[0]/self.width_px, self._size[1]/self.height_px)

    def _position(self, left, top):
        def place(start, available, length):
            spare = available - length * self.scale
            return spare / 2 if spare >= 0 else _clamp(start, spare, 0)
        self.left = place(left, self._size[0], self.width_px)
        self.top = place(top, self._size[1], self.height_px)
        self.queue_draw()

    def fit(self):
        self.fitted = True
        self.scale = self._minimum()
        self._position(0, 0)
        if self.texture and min(self._size) > 0:
            self.on_zoom(self.scale)

    def zoom_by(self, factor, anchor=None):
        if self.texture is None:
            return
        scale = _clamp(self.scale * factor, self._minimum(), max(32., self._minimum()))
        x, y = anchor or (self._size[0]/2, self._size[1]/2)
        ratio = scale / self.scale
        self.scale, self.fitted = scale, scale == self._minimum()
        self._position(x - (x-self.left)*ratio, y - (y-self.top)*ratio)
        self.on_zoom(scale)

    def to_screen(self, x, y):
        return self.left + (x+.5) * self.scale, self.top + (y+.5) * self.scale

    def _pixel(self, x, y):
        px, py = math.floor((x-self.left)/self.scale + 1e-9), math.floor((y-self.top)/self.scale + 1e-9)
        if 0 <= px < self.width_px and 0 <= py < self.height_px:
            return px, py
        return None

    def center_pixel(self):
        return self._pixel(self._size[0]/2, self._size[1]/2)

    def _scroll(self, _wheel, _dx, dy):
        self.zoom_by(1.25 ** _clamp(-dy, -4, 4), self._mouse)
        if self._mouse:
            self._motion(None, *self._mouse)
        return True

    def _motion(self, _motion, x, y):
        self._mouse = x, y
        self.on_hover(*(self._pixel(x, y) or (None, None)))
        if self.draft:
            self.queue_draw()

    def _leave(self, _motion):
        self._mouse = None
        self.on_hover(None, None)
        self.queue_draw()

    def _cursor(self):
        name = {'pan': 'grab', 'edit': 'default'}.get(self.tool, 'crosshair')
        if self._panning:
            name = 'grabbing'
        self.set_cursor_from_name(name)

    def _nearest(self, x, y):
        best, distance = None, 10.
        if self.guides and self.layer:
            for field, i, shape in _shapes(self.layer):
                for j, p in enumerate(shape):
                    sx, sy = self.to_screen(*_xy(field, p))
                    d = math.hypot(sx-x, sy-y)
                    if d < distance:
                        best, distance = (field, i, j), d
        return best

    def _begin(self, gesture, x, y):
        self.grab_focus()
        if self.texture is None:
            return
        if gesture is self.drag and self.tool not in ('edit', 'pan'):
            return
        node = self._nearest(x, y) if gesture is self.drag and self.tool == 'edit' else None
        if node is None:
            self._panning = self.left, self.top
            self._cursor()
            return
        self.selection = node
        self._moving = (self.layer, node)
        self._changed = False
        self.on_select(node)
        self.queue_draw()

    def _drag(self, gesture, dx, dy, final=False):
        if self._panning:
            self._position(self._panning[0]+dx, self._panning[1]+dy)
            if final:
                self._panning = None
                self._cursor()
        elif self._moving:
            layer, node = self._moving
            x, y = _xy(node[0], vertices(layer, node)[node[2]])
            value = _move(layer, node, x + round(dx/self.scale), y + round(dy/self.scale),
                          self.width_px, self.height_px)
            if final:
                self._moving = None
            if value != self.layer or (final and self._changed):
                self._changed = True
                self.layer = value
                self.on_edit(value, node, final)
                self.queue_draw()

    def _end(self, gesture, dx, dy):
        self._drag(gesture, dx, dy, True)

    def _pressed(self, _click, count, x, y):
        if self.pick is not None and self.tool == 'edit':
            point = self._pixel(x, y)
            if point:
                self.grab_focus()
                self.probe = point
                self.pick(point)
                self.queue_draw()
            return
        if self.layer is None or self.tool in ('edit', 'pan'):
            return
        self.grab_focus()
        p = self._pixel(x, y)
        if p is None:
            return
        if count == 2:
            self.finish()
            return
        if self.tool in ('area', 'exclude') and len(self.draft) >= 3:
            if math.dist((x, y), self.to_screen(*self.draft[0])) <= 7:
                self.finish()
                return
        if self.tool == 'strokes' and self.draft:
            dy = p[1] - self.draft[-1][1]
            if not dy or (len(self.draft) >= 2 and dy*(self.draft[-1][1]-self.draft[0][1]) < 0):
                return
        if list(p) not in self.draft:
            self.draft.append(list(p))
        self.queue_draw()

    def finish(self):
        if not self.layer or len(self.draft) < (3 if self.tool in ('area', 'exclude') else 2):
            return False
        value, node = _append(self.layer, self.tool, self.draft, self.width_px)
        self.draft = []
        self.layer, self.selection = value, node
        self.on_edit(value, node, True)
        self.queue_draw()
        return True

    def cancel(self):
        pending = bool(self.draft or self._moving or self._panning)
        self.draft = []
        if self._moving:
            layer, node = self._moving
            self._moving = None
            if self._changed:
                self.layer = layer
                self.on_edit(layer, node, True)
        self._panning = None
        self._cursor()
        self.queue_draw()
        return pending

    def _key(self, _controller, key, _code, state):
        if key == Gdk.KEY_Escape:
            return self.cancel()
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return self.finish()
        if key == Gdk.KEY_BackSpace and self.draft:
            self.draft.pop()
            self.queue_draw()
            return True
        arrows = {Gdk.KEY_Left: (-1, 0), Gdk.KEY_Right: (1, 0), Gdk.KEY_Up: (0, -1), Gdk.KEY_Down: (0, 1)}
        if self.tool == 'edit' and self.layer and self.selection and key in arrows:
            dx, dy = arrows[key]
            step = 10 if state & Gdk.ModifierType.SHIFT_MASK else 1
            x, y = _xy(self.selection[0], vertices(self.layer, self.selection)[self.selection[2]])
            value = _move(self.layer, self.selection, x + step*dx, y + step*dy, self.width_px, self.height_px)
            if value is not self.layer:
                self.layer = value
                self.on_edit(value, self.selection, True)
                self.queue_draw()
            return True
        return False

    def do_snapshot(self, snapshot):
        bounds = Graphene.Rect().init(0, 0, *self._size)
        snapshot.append_color(self.background, bounds)
        if self.texture is None:
            return
        dest = Graphene.Rect().init(self.left, self.top, self.width_px*self.scale, self.height_px*self.scale)
        for texture in (self.texture, self.mask_texture):
            if texture is not None:
                if self.scale > 1:
                    snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.NEAREST, dest)
                else:
                    snapshot.append_texture(texture, dest)
        if self.pick is not None and self.probe:
            x, y = self.to_screen(*self.probe)
            ctx = snapshot.append_cairo(bounds)
            for color, width in ((DARK, 4), (INK, 2)):
                ctx.arc(x, y, 10, 0, math.tau)
                ctx.set_source_rgb(*color)
                ctx.set_line_width(width)
                ctx.stroke()
        if self.layer and (self.guides or self.draft):
            self._draw_guides(snapshot.append_cairo(bounds))

    def _draw_guides(self, ctx):
        # Widths here are in screen pixels, independent of the magnification of the image.
        def line(points, closed, colour, strong):
            ctx.move_to(*points[0])
            for px, py in points[1:]:
                ctx.line_to(px, py)
            if closed:
                ctx.close_path()
            ctx.set_source_rgba(*DARK, .82 if strong else .45)
            ctx.set_line_width(3 if strong else 2)
            ctx.stroke_preserve()
            ctx.set_source_rgba(*colour, 1. if strong else .7)
            ctx.set_line_width(1.4 if strong else 1)
            ctx.stroke()

        def dot(p, colour, selected):
            ctx.arc(*p, 5 if selected else 3.25, 0, math.tau)
            ctx.set_source_rgb(*(colour if selected else DARK))
            ctx.fill_preserve()
            ctx.set_source_rgb(*((1., 1., 1.) if selected else colour))
            ctx.set_line_width(2 if selected else 1.3)
            ctx.stroke()

        selected = None
        if self.guides:
            for field, i, shape in _shapes(self.layer):
                colour = CUT if field == 'exclude' else INK
                strong = self.selection is None or self.selection[:2] == (field, i)
                points = [self.to_screen(*_xy(field, point)) for point in shape]
                if not points:
                    continue
                if field == 'exclude':
                    ctx.set_dash([5, 3])
                line(points, field in ('area', 'exclude'), colour, strong)
                ctx.set_dash([])
                for j, p in enumerate(points):
                    if (field, i, j) == self.selection:
                        selected = p, colour
                    elif strong or field != 'strokes':
                        dot(p, colour, False)
        if selected:
            dot(*selected, True)
        if self.draft:
            points = [self.to_screen(*p) for p in self.draft]
            colour = CUT if self.tool == 'exclude' else INK
            if self._mouse:
                ctx.set_dash([4, 4])
                line([points[-1], self._mouse], False, colour, True)
                ctx.set_dash([])
            line(points, False, colour, True)
            for p in points:
                dot(p, colour, False)
