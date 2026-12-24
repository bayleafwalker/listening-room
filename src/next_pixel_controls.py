"""The scene editor's inspector, signal curve and frame ruler."""
from copy import deepcopy
import math

import gi
gi.require_version('Gtk', '4.0')
gi.require_foreign('cairo')
from gi.repository import Gdk, GLib, Gtk

import pixel_catalogue
from pixel_edit import KINDS, cycle_limit, points, stroke_bounds
from next_widgets import icon_button, label, name_it


def title(word):
    return word.replace('-', ' ').replace('_', ' ').capitalize()


def row(*children, gap=8):
    result = Gtk.Box(spacing=gap)
    for child in children:
        result.append(child)
    return result


def stack(gap=8, pad=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, margin_top=pad,
                   margin_bottom=pad, margin_start=pad, margin_end=pad)


def stretch(widget):
    widget.set_hexpand(True)
    return widget


def rgb(color):
    return '#%02x%02x%02x' % tuple(color)


def spin(name, value, low, high, step=1):
    widget = Gtk.SpinButton.new_with_range(low, high, step)
    widget.set_numeric(True)
    widget.set_width_chars(3 if high < 1000 else 4)
    widget.set_value(value)
    return name_it(widget, name)


def signal_plot(widget, context, width, height, signal):
    margin = 7
    width, height = width-2*margin, height-2*margin
    context.translate(margin, margin)
    context.set_line_width(1)
    context.set_source_rgba(1, 1, 1, .12)
    for k in range(5):
        context.move_to(0, k*height/4)
        context.line_to(width, k*height/4)
        context.move_to(k*width/4, 0)
        context.line_to(k*width/4, height)
    context.stroke()
    values = signal['keys']
    context.move_to(0, height*(1-values[0][1]))
    for (x, y), (a, b) in zip(values, values[1:]):
        # A cubic Bézier with a linear x coordinate gives the renderer's smoothstep.
        context.curve_to((x+(a-x)/3)*width, (1-y)*height, (x+2*(a-x)/3)*width,
                         (1-b)*height, a*width, (1-b)*height)
    context.set_source_rgb(.39, .87, .78)
    context.set_line_width(1.7)
    context.stroke_preserve()
    context.line_to(width, height)
    context.line_to(0, height)
    context.close_path()
    context.set_source_rgba(.39, .87, .78, .13)
    context.fill()
    for x, y in values:
        context.arc(x*width, height*(1-y), 2 if len(values) > 16 else 3.5, 0, math.tau)
        context.set_source_rgb(.6, .99, .9)
        context.fill()


class Ruler(Gtk.DrawingArea):
    """The actual colour at the first path pixel, or the compiled signal, over the whole loop."""
    def __init__(self, scrub):
        super().__init__(content_height=64, hexpand=True)
        self.spec, self.tick = None, 0
        self.set_draw_func(self.draw)
        self.scrub = scrub
        self.drag = Gtk.GestureDrag()
        self.drag.connect('drag-begin', self.begin)
        self.drag.connect('drag-update', lambda _, dx, dy: self.at(self.start+dx))
        self.add_controller(self.drag)
        self.set_cursor_from_name('ew-resize')
        name_it(self, 'Loop timeline', 'Drag to pause and inspect a frame')

    def begin(self, gesture, x, y):
        self.start = x
        self.at(x)

    def at(self, x):
        if self.spec:
            progress = max(0, min(1, (x-10)/max(1, self.get_width()-20)))
            self.scrub(round(progress*(self.spec['frames']-1)))

    def update(self, spec, layer):
        self.spec, self.layer = spec, layer
        self.queue_draw()

    def draw(self, widget, cr, w, h):
        if not self.spec:
            return
        layer = self.layer
        frames, fps = self.spec['frames'], self.spec['fps']
        duration = frames/fps
        cr.translate(10, 0)
        w -= 20
        cr.set_font_size(11)
        # Spacing is a human time interval, independent of the width of the window.
        interval = next((v for v in (1, 2, 3, 5, 10, 15, 30, 60, 120, 300, 600, 3600)
                         if v*w/duration >= 52), 3600)
        for i in range(math.ceil(duration / interval)):
            x = i*interval*w/duration
            if x+28 > w and i:
                break
            cr.set_source_rgb(.65, .71, .76)
            cr.move_to(x, 12)
            cr.show_text(str(i*interval) + 's')
            cr.set_source_rgba(.78, .84, .9, .38)
            cr.set_line_width(1)
            for k in range(4):
                mark = x+k*.25*interval*w/duration
                if mark < w:
                    cr.move_to(round(mark)+.5, 18 if not k else 21)
                    cr.line_to(round(mark)+.5, 25)
            cr.stroke()
        cr.set_source_rgb(.16, .2, .22)
        cr.rectangle(0, 29, w, 26)
        cr.fill()
        if 'colors' in layer:
            colors = layer['colors']
            for x in range(w):
                frame = x*frames//w
                index = frame*layer['cycles']*len(colors)//frames
                color = colors[-index % len(colors)]
                cr.set_source_rgba(*(c/255 for c in color), .86)
                cr.rectangle(x, 29, 1, 26)
                cr.fill()
        elif 'signal' in layer:
            from pixel_scene import _signal
            values = _signal(self.spec['signals'][layer['signal']], frames)
            cr.set_source_rgb(1., .73, .37)
            cr.set_line_width(1.7)
            for x in range(w):
                cr.line_to(x, 53-22*values[x*frames//w])
            cr.stroke()
        else:
            count = min(w, layer['cycles'])
            for k in range(count):
                cr.set_source_rgba(.32, .78, .75, .35 if k % 2 else .56)
                cr.rectangle(k*w/count, 29, max(1, w/count-1), 26)
                cr.fill()
        cr.set_source_rgb(.96, 1, 1)
        x = self.tick / (frames-1) * w
        cr.move_to(x-5, 16)
        cr.line_to(x+5, 16)
        cr.line_to(x, 23)
        cr.close_path()
        cr.fill()
        cr.set_line_width(2)
        cr.move_to(x, 18)
        cr.line_to(x, 59)
        cr.stroke()


class Inspector(Gtk.ScrolledWindow):
    def __init__(self, host):
        super().__init__(width_request=252, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.host = host
        self.add_css_class('inspector')

    def show_layer(self):
        doc = self.host.doc
        layer = doc.layer
        box = self.body = stack(10, 15)
        self.fields = {}
        self.set_child(box)
        self.section(KINDS[layer['kind']])
        heading = label(title(layer['id']), ['layer-heading'], ellipsize=True)
        box.append(row(stretch(heading), icon_button('document-edit-symbolic', 'Rename layer',
                                                      self.host.rename, ['flat'])))
        if 'cycles' in layer:
            self.number('cycles', 'Cycles', layer['cycles'], 1, cycle_limit(layer, doc.source['frames']))
        if layer['kind'] in ('cycle', 'snow'):
            self.percent('opacity', 'Opacity', layer.get('opacity', 1))
        if layer['kind'] == 'snow':
            w, h = doc.source['size']
            for field, a, b in [('count', 1, 4096), ('fall', 1, h*2), ('drift', -w, w), ('size', 1, 4)]:
                self.number(field, title(field), layer[field], a, b)
            self.color('color', 'Snow colour')
        if 'strength' in layer:
            self.percent('strength', 'Strength', layer['strength'])
        if 'delta' in layer:
            self.color('delta', 'Colour range')
        if layer['kind'] in ('light', 'ripple'):
            self.signal_menu(doc, layer)
        if 'signal' in layer:
            self.color('dim', 'Dim colour')
        if 'colors' in layer:
            self.palette()
        if 'signal' in layer:
            self.curve(layer['signal'])
        if doc.selection:
            self.vertex(doc)
        else:
            self.section('Geometry')
            for key, word in [('strokes', 'Strokes'), ('path', 'Path pixels'), ('area', 'Areas'), ('exclude', 'Holes')]:
                if key in layer:
                    box.append(row(stretch(label(word, ['muted'])), label(str(len(layer[key])), ['numeric'])))
            if 'area' not in layer and layer['kind'] == 'snow':
                box.append(label('Whole painting', ['muted']))
            box.append(label('Select a handle on the painting to edit a point.', ['note'], wrap=True))
        if layer['kind'] != 'cycle':
            self.intervals()

    def section(self, text):
        self.body.append(label(text.upper(), ['section']))

    def apply(self, key, value, group=None):
        d = self.host.doc
        d.set_layer(dict(d.layer, **{key: value}), d.selection, group or key)
        self.host.changed()

    def number(self, key, name, value, low, high, action=None):
        widget = self.fields[key] = spin(name, value, low, high)
        widget.connect('value-changed', lambda w: (action or (lambda v: self.apply(key, v)))(w.get_value_as_int()))
        self.body.append(row(stretch(label(name)), widget))

    def percent(self, key, text, value):
        value_label = label(str(round(value*100)) + '%', ['numeric'])
        control = self.fields[key] = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        name_it(control, text)
        control.set_value(round(value*100))
        def moved(widget):
            v = round(widget.get_value())
            value_label.set_text(f'{v}%')
            self.apply(key, v/100)
        control.connect('value-changed', moved)
        self.body.append(row(stretch(label(text)), value_label))
        self.body.append(control)

    def color(self, key, text):
        initial = self.host.doc.layer[key]
        button = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False))
        value = Gdk.RGBA()
        value.parse(rgb(initial))
        button.set_rgba(value)
        label_hex = label(rgb(initial), ['numeric'])
        def changed(widget, _):
            color = widget.get_rgba()
            triple = [round(c*255) for c in (color.red, color.green, color.blue)]
            label_hex.set_text(rgb(triple))
            self.apply(key, triple)
        name_it(button, text)
        button.connect('notify::rgba', changed)
        self.body.append(row(stretch(label(text)), label_hex, button))

    def palette(self):
        self.section('Cycling palette')
        strip = Gtk.DrawingArea(content_height=32)
        strip.set_cursor_from_name('pointer')
        def draw(widget, cr, width, height):
            colors = self.host.doc.layer.get('colors', [])
            for k, color in enumerate(colors):
                cr.set_source_rgb(*(v/255 for v in color))
                cr.rectangle(k*width/len(colors), 0, width/len(colors)+.5, height)
                cr.fill()
        strip.set_draw_func(draw)
        def pick(gesture, clicks, x, y):
            doc = self.host.doc
            colors = doc.layer['colors'].copy()
            k = min(len(colors)-1, int(x*len(colors)/strip.get_width()))
            value = Gdk.RGBA()
            value.parse(rgb(colors[k]))
            original = doc.source
            def ready(dialog, result):
                try:
                    c = dialog.choose_rgba_finish(result)
                except GLib.Error:
                    return  # cancelled
                if not self.host.closed and doc is self.host.doc and original is doc.source:
                    colors[k] = [round(v*255) for v in (c.red, c.green, c.blue)]
                    self.apply('colors', colors, ('color', k))
                    strip.queue_draw()
            Gtk.ColorDialog(with_alpha=False, title='Palette colour %d' % (k+1)).choose_rgba(self.host, value, None, ready)
        click = Gtk.GestureClick()
        click.connect('pressed', pick)
        strip.add_controller(click)
        name_it(strip, 'Cycling palette', 'Click a colour to edit it')
        self.body.append(strip)
        self.body.append(label('Click a colour to edit it.', ['note']))

    def signal_menu(self, doc, layer):
        options = stack(2, 6)
        pop = Gtk.Popover(child=options)
        def link(name, independent=False):
            pop.popdown()
            doc.link_signal(name, independent=independent)
            self.host.changed(inspect=True, force=True)
        self.signals = {}
        for key in ([None] if layer['kind'] == 'ripple' else []) + list(doc.source['signals']):
            choice = Gtk.Button(label=title(key) if key else 'None', css_classes=['flat'])
            choice.get_child().set_ellipsize(3)
            choice.get_child().set_max_width_chars(24)
            choice.connect('clicked', lambda _, k=key: link(k))
            self.signals[key] = choice
            options.append(choice)
        options.append(Gtk.Separator())
        new = Gtk.Button(label='Copy as new signal' if 'signal' in layer else 'New signal', css_classes=['flat'])
        new.connect('clicked', lambda *_: link(None, True))
        options.append(new)
        current = label(title(layer.get('signal', 'None')), ellipsize=True)
        selector = Gtk.MenuButton(child=row(stretch(current), Gtk.Image(icon_name='pan-down-symbolic')), popover=pop)
        self.body.append(row(label('Signal'), stretch(name_it(selector, 'Link a signal'))))

    def curve(self, name):
        doc = self.host.doc
        signal = doc.source['signals'][name]
        self.section('Intensity')
        def cycles(v):
            doc.set_signal(name, dict(doc.source['signals'][name], cycles=v), 'pulse')
            self.host.changed()
        self.number('repeats', 'Repeats', signal['cycles'], 1, doc.source['frames']//2, cycles)
        graph = self.graph = Gtk.DrawingArea(content_height=86)
        graph.add_css_class('graph')
        graph.set_draw_func(lambda widget, cr, w, h: signal_plot(widget, cr, w, h, doc.source['signals'][name]))
        graph.set_cursor_from_name('ns-resize')
        name_it(graph, 'Signal intensity', 'Drag up or down to change a key. The ends move together.')
        self.graph_drag = drag = Gtk.GestureDrag()
        def begin(gesture, x, y):
            self.gy = y
            keys = doc.source['signals'][name]['keys']
            self.selected_key = min(range(len(keys)), key=lambda k: abs(keys[k][0]*(graph.get_width()-14)+7-x))
            doc.end_group()
            move(gesture, 0, 0)
        def move(gesture, dx, dy):
            current = doc.source['signals'][name]
            keys = deepcopy(current['keys'])
            index = self.selected_key
            level = max(0, min(1, 1-(self.gy+dy-7)/max(1, graph.get_height()-14)))
            keys[index][1] = round(level, 3)
            if index == 0 or index == len(keys)-1:
                keys[0][1] = keys[-1][1] = keys[index][1]
            doc.set_signal(name, dict(current, keys=keys), 'curve')
            graph.queue_draw()
            self.host.changed()
        drag.connect('drag-begin', begin)
        drag.connect('drag-update', move)
        drag.connect('drag-end', lambda *_: doc.end_group())
        graph.add_controller(drag)
        self.body.append(graph)
        n = sum(l.get('signal') == name for l in doc.source['layers'])
        msg = f'Drag a key up or down. This curve drives {n} layers.' if n > 1 else 'Drag a key up or down to shape the light.'
        self.body.append(label(msg, ['note'], wrap=True))

    def vertex(self, doc):
        key, shape, index = doc.selection
        point = points(doc.layer, doc.selection)[index]
        self.section(f'Point {index+1}  ·  {title(key).removesuffix("s")} {shape+1}')
        w, h = doc.source['size']
        limits = [('X', 0, w-1), ('Y', 0, h-1)]
        if key == 'strokes':
            adjacent = points(doc.layer, doc.selection)
            low = adjacent[index-1][0]+1 if index else -1000000
            high = adjacent[index+1][0]-1 if index+1 < len(adjacent) else 1000000
            horizontal, vertical, size = stroke_bounds(adjacent, index, w, h)
            limits = [('Step', low, high), ('X', *horizontal), ('Y', *vertical), ('Width', *size)]
        for n, (name, low, high) in enumerate(limits):
            def change(value, slot=n):
                layer = deepcopy(doc.layer)
                shape_points = points(layer, doc.selection)
                shape_points[index][slot] = value
                if key == 'strokes':
                    horizontal, _, size = stroke_bounds(shape_points, index, w, h)
                    self.fields['point-1'].set_range(*horizontal)
                    self.fields['point-3'].set_range(*size)
                elif key == 'path' and shape_points.count(shape_points[index]) > 1:
                    self.fields['point-'+str(slot)].set_value(points(doc.layer, doc.selection)[index][slot])
                    self.host.toast('This path already includes that pixel.')
                    return
                doc.set_layer(layer, doc.selection, ('vertex', slot))
                self.host.changed()
            self.number('point-'+str(n), name, point[n], low, high, change)
        self.body.append(row(stretch(Gtk.Button(label='Delete point')),
                             icon_button('edit-delete-symbolic', 'Remove this shape', lambda: self.host.remove_point(True), ['flat'])))
        self.body.get_last_child().get_first_child().connect('clicked', lambda *_: self.host.remove_point())

    def intervals(self):
        doc = self.host.doc
        self.section('Colour selection')
        for channel, values in doc.layer.get('select', {}).items():
            low = -255 if '_minus_' in channel else 0
            a = spin('Minimum', values[0], low, values[1])
            b = spin('Maximum', values[1], values[0], 255)
            def change(widget, k=channel, first=a, last=b):
                first.get_adjustment().set_upper(last.get_value())
                last.get_adjustment().set_lower(first.get_value())
                selection = dict(doc.layer['select'])
                selection[k] = [first.get_value_as_int(), last.get_value_as_int()]
                self.apply('select', selection, ('select', k))
            a.connect('value-changed', change)
            b.connect('value-changed', change)
            self.body.append(row(stretch(label(title(channel))), icon_button('list-remove-symbolic',
                                 'Remove filter', lambda k=channel: self.filter(k, False), ['flat'])))
            self.body.append(row(a, b, gap=3))
        choices = [c for c in pixel_catalogue.CHANNELS if c not in doc.layer.get('select', {})]
        if choices:
            box = stack(2, 6)
            popover = Gtk.Popover(child=box)
            for field in choices:
                option = Gtk.Button(label=title(field), css_classes=['flat'])
                option.connect('clicked', lambda _, c=field: (popover.popdown(), self.filter(c, True)))
                box.append(option)
            self.body.append(Gtk.MenuButton(label='Add filter', popover=popover))

    def filter(self, channel, add):
        doc = self.host.doc
        selection = dict(doc.layer.get('select', {}))
        if add:
            selection[channel] = [-255 if '_minus_' in channel else 0, 255]
        else:
            selection.pop(channel)
        doc.set_layer(dict(doc.layer, select=selection), doc.selection)
        self.host.changed(inspect=True)
