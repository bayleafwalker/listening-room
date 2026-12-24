"""Forms for one undoable history edit at a time, independent of player state."""
from copy import deepcopy
from math import tau

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk

from next_pixel_controls import rgb, row, spin, stack, stretch, title
from next_widgets import icon_button, label, name_it
from pixel_catalogue import CHANNELS
from pixel_edit import unique
from pixel_timeline import AXES, MAX_DURATION_MS


_CATEGORIES = {'event': 'Events', 'signal': 'Signals', 'effect': 'Effects', 'region': 'Regions',
               'branch': 'Branches', 'marker': 'Markers', 'defaults': 'Defaults'}
_SIGNAL_OPS = ('curve', 'invert', 'mix', 'product')
_EFFECT_OPS = ('tint', 'add', 'patch', 'wave')


def _clock(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f'{minutes:02d}:{seconds:02d}'


def _dropdown(name, options, current, on_edit):
    """Keep long identifiers readable without forcing the canvas to shrink."""
    keys = list(options)
    dropdown = Gtk.DropDown.new_from_strings(list(options.values()))
    factory = Gtk.SignalListItemFactory()
    factory.connect('setup', lambda _, item: item.set_child(label(ellipsize=True)))
    def bind(_, item):
        text = item.get_item().get_string()
        item.get_child().set_text(text)
        item.get_child().set_tooltip_text(text)
        item.get_child().set_max_width_chars(23)
    factory.connect('bind', bind)
    dropdown.set_factory(factory)
    dropdown.set_list_factory(factory)
    dropdown.set_enable_search(len(keys) > 10)
    dropdown.set_selected(keys.index(current) if current in keys else 0)
    def changed(widget, _):
        index = widget.get_selected()
        if index < len(keys):
            on_edit(keys[index])
    dropdown.connect('notify::selected', changed)
    return name_it(dropdown, name)


def _button(text, callback):
    button = Gtk.Button(label=text)
    button.connect('clicked', lambda *_: callback())
    return button


def _references(node):
    if node['op'] == 'product':
        return node['inputs']
    return [node[k] for k in ('a', 'b', 'input') if k in node]


class HistoryInspector:
    """The host validates complete candidates and installs the resulting selection."""

    def __init__(self, apply, seek, select_region):
        self.apply, self.seek, self.select_region = apply, seek, select_region
        self.widget = stack(0)
        self.selection = self.on_select = self.can_leave = None
        self.spec = self.body = None

    def show(self, spec, branch, selection=None):
        self.spec = spec
        self.timeline = spec['timeline']
        self.branch = branch if branch in self.timeline['branches'] else self.timeline['default_branch']
        self.events = {e['id']: e for e in self.timeline['events']}
        self.signals = self.timeline['signals']
        self.names = [*AXES, *self.signals]
        self.branches = self.timeline['branches']
        self.effects = spec['effects']
        self.regions = spec['regions']
        self.markers = {m['at_ms']: m for m in spec['markers']}
        self.duration = self.timeline['duration_ms']
        self.width, self.height = spec['size']
        category, key = selection or self.selection or ('event', None)
        self._display(category, key)

    @property
    def pending(self):
        if self.selection is None or self.apply_button is None:
            return False
        return self.adding or self._candidate()[0] != self.spec

    def _permit(self):
        if self.can_leave:
            return self.can_leave()
        if self.pending:
            self._warn('Apply your changes or reset this form first.')
            return False
        return True

    def select(self, category, key=None):
        previous, current = self.selection
        if not self._permit():
            # A Gtk.DropDown sends its notification after changing selection.
            # Restore the displayed values without rebuilding the dirty form.
            self.category.set_selected(list(_CATEGORIES).index(previous))
            if self.picker:
                self.picker.set_selected(list(self._items(previous)).index(current))
            return False
        self._display(category, key)
        if previous == 'region' or category == 'region':
            self.select_region(self.selection[1] if category == 'region' else None)
        if self.on_select:
            self.on_select(self.selection)
        scroll = self.widget.get_ancestor(Gtk.ScrolledWindow)
        if scroll:
            scroll.get_vadjustment().set_value(0)
        return True

    def _add(self):
        if self._permit():
            self._display(*self.selection, adding=True)

    def _items(self, category):
        if category == 'event':
            return {k: _clock(e['at_ms']) + '   ' + title(k)
                    for k, e in sorted(self.events.items(), key=lambda item: item[1]['at_ms'])}
        if category == 'effect':
            return {i: f"{i+1}   {title(e['op'])} · {title(e['region'])}" for i, e in enumerate(self.effects)}
        if category == 'marker':
            return {ms: _clock(ms) + '   ' + self.markers[ms]['title'] for ms in sorted(self.markers)}
        if category == 'branch':
            return self.branches
        if category == 'defaults':
            return {None: 'Defaults'}
        return {k: title(k) for k in (self.signals if category == 'signal' else self.regions)}

    def _display(self, category, key, adding=False):
        items = self._items(category)
        if key not in items:
            key = self.branch if category == 'branch' and self.branch in items else next(iter(items), None)
        self.selection = (category, key)
        self.adding = adding
        existing = not adding and key in items
        self.draft = deepcopy(self.spec)
        self.fields, self.choices = {}, {}
        if self.body:
            self.widget.remove(self.body)
        self.body = stack(10, 14)
        self.widget.append(self.body)
        name = category.capitalize()
        self.body.append(label('HISTORY', ['section']))
        self.category = _dropdown('History section', _CATEGORIES, category,
                                  lambda c: self.select(c) if c != category else None)
        self.add_button = self.delete_button = self.reset_button = None
        self.apply_button = self.picker = None
        controls = row(stretch(self.category), gap=4)
        self.body.append(controls)
        if category != 'defaults':
            self.add_button = icon_button('list-add-symbolic', 'Fork branch' if category == 'branch' else 'Add ' + category,
                                          self._add, ['flat'])
            self.add_button.set_sensitive(not adding)
            controls.append(self.add_button)
            if existing:
                self.picker = _dropdown(name, items, key, lambda k: self.select(category, k) if k != key else None)
                self.delete_button = icon_button('edit-delete-symbolic', 'Delete ' + category,
                                                 self._delete, ['flat'])
                self.delete_button.set_sensitive(category != 'branch' or len(items) > 1)
                self.body.append(row(stretch(self.picker), self.delete_button, gap=4))
            elif not adding:
                self._note(f'No {_CATEGORIES[category].lower()} yet.')
                self.body.append(_button('Add ' + category, self._add))
                return
            elif category in ('branch', 'event', 'region', 'signal'):
                self._text('id', 'New ID', unique(key if category == 'branch' else category, set(items)))
        self.error = label('', ['note'], wrap=True)
        self.error.set_visible(False)
        getattr(self, '_' + category)(key)
        if self.adding and category == 'effect' and not self.regions:
            self._note('Create a region before adding an effect.')
            self.body.append(_button('Go to regions', lambda: self.select('region')))
            return
        self.body.append(self.error)
        self.apply_button = _button(('Fork branch' if category == 'branch' and adding else
                                     ('Add ' if adding else 'Apply ') + category), self._commit)
        self.apply_button.add_css_class('suggested-action')
        self.reset_button = _button('Cancel' if adding else 'Reset', lambda: self._display(category, key))
        self.body.append(row(self.reset_button, stretch(self.apply_button)))
        if existing:
            self._links(category, key)

    def _note(self, text):
        self.body.append(label(text, ['note'], wrap=True))

    def _text(self, key, caption, value):
        control = self.fields[key] = name_it(Gtk.Entry(text=value, width_chars=8), caption)
        self.body.append(row(label(caption), stretch(control)))

    def _number(self, key, caption, value, low, high, setter, step=1):
        control = self.fields[key] = spin(caption, value, low, high, step)
        control.set_width_chars(min(11, max(5, len(str(high)))))
        if step != 1:
            control.set_digits(3)
        control.connect('value-changed', lambda w: setter(round(w.get_value(), 3) if step != 1
                                                           else round(w.get_value())))
        self.body.append(row(stretch(label(caption)), control))
        return control

    def _param(self, obj, key, caption, low=0, high=1, step=.01):
        return self._number(key, caption, obj[key], low, high, lambda v: obj.update({key: v}), step)

    def _pick(self, key, caption, items, current, edit):
        if not isinstance(items, dict):
            items = {k: title(k) for k in items}
        self.choices[key] = list(items)
        control = self.fields[key] = _dropdown(caption, items, current, edit)
        self.body.append(row(label(caption), stretch(control)))

    def _checks(self, obj, key, caption, items, active):
        self.body.append(label(caption.upper(), ['section']))
        choices = self.fields[key] = {}
        implicit = key not in obj
        # Keep the original factor order if the user checks and unchecks a box.
        order = [*active, *(k for k in items if k not in active)]
        def changed(_):
            chosen = [k for k in order if choices[k].get_active()]
            if implicit and len(chosen) == len(items):
                obj.pop(key, None)
            else:
                obj[key] = chosen
        for k, text in items.items():
            check = choices[k] = Gtk.CheckButton(active=k in active)
            check.set_child(label(text, ellipsize=True))
            name_it(check, text)
            check.connect('toggled', changed)
            self.body.append(check)

    def _defaults(self, _):
        t = self.draft['timeline']
        self._pick('default_branch', 'Branch', self.branches, t['default_branch'],
                   lambda v: t.update(default_branch=v))
        self._param(t, 'duration_ms', 'Duration (ms)', 1, MAX_DURATION_MS, 1)
        for key in AXES:
            self._param(t['axes'], key, title(key))
        def gain(v):
            if v is None:
                self.draft.pop('snow_gain', None)
            else:
                self.draft['snow_gain'] = v
        self._pick('snow_gain', 'Snow gain', {None: 'Constant', **{k: title(k) for k in self.names}},
                   self.spec.get('snow_gain'), gain)
        self._note('These values travel with the painting. Sliders below the canvas affect only your preview.')

    def _branch(self, key):
        self._text('label', 'Name', 'New branch' if self.adding else self.branches[key])
        self.fields['default'] = Gtk.CheckButton(label='Use as playback default',
                                                active=not self.adding and key == self.timeline['default_branch'])
        self.fields['default'].set_sensitive(self.adding or key != self.timeline['default_branch'])
        self.body.append(self.fields['default'])
        if self.adding:
            self._note(f'Fork from {self.branches[key]}. The new branch initially shares all its events.')
        else:
            self.body.append(_button('Fork this branch', self._add))
            self._note('Events can belong to several branches. Change membership under Events.')

    def _event(self, key):
        events = self.draft['timeline']['events']
        if self.adding:
            entry = {'at_ms': 0, 'branches': [self.branch]}
            events.append(entry)
        else:
            entry = next(e for e in events if e['id'] == key)
        self._when(entry)
        self._checks(entry, 'branches', 'Runs on', self.branches, entry.get('branches', self.branches))
        if len(self.branches) > 1:
            def only_here():
                for k, check in self.fields['branches'].items():
                    check.set_active(k == self.branch)
            self.body.append(_button('Only on preview branch', only_here))
            self._note('The event time is shared by every checked branch. Uncheck a branch to skip this event.')

    def _when(self, entry):
        self._param(entry, 'at_ms', 'Time (ms)', 0, self.duration-1, 1)
        self.body.append(_button('Seek to time', lambda: self.seek(entry['at_ms'])))

    def _marker(self, key):
        markers = self.draft['markers']
        if self.adding:
            entry = {'at_ms': 0, 'title': 'New marker'}
            markers.append(entry)
        else:
            entry = next(m for m in markers if m['at_ms'] == key)
        self._text('title', 'Name', entry['title'])
        self._when(entry)
        self._note('Markers appear in Jump to. They have no effect on the painting.')

    def _region(self, key):
        if self.adding:
            w, h = self.width-1, self.height-1
            x, y = w*2//5, h*2//5
            self.new_region = {'area': [[[x, y], [w-x, y], [w-x, h-y], [x, h-y]]]}
            self._note('Add a rectangle in the centre, then move its handles on the painting.')
            return
        region = self.draft['regions'][key]
        self._note(f"{len(region['area'])} areas · {len(region.get('exclude', []))} cutouts. "
                   "Edit the outline on the painting.")
        self.body.append(label('COLOUR SELECTION', ['section']))
        filters = region.get('select', {})
        for channel in CHANNELS:
            lo = -255 if '_minus_' in channel else 0
            bounds = filters.get(channel, [lo, 255])
            check = self.fields[channel] = Gtk.CheckButton(label=title(channel), active=channel in filters)
            self.body.append(check)
            a, b = [spin(side + ' ' + channel, v, lo, 255) for side, v in zip(('Minimum', 'Maximum'), bounds)]
            controls = row(stretch(a), stretch(b))
            controls.set_visible(check.get_active())
            def changed(_, k=channel, toggle=check, low=a, high=b, box=controls):
                box.set_visible(toggle.get_active())
                if toggle.get_active():
                    region.setdefault('select', {})[k] = [low.get_value_as_int(), high.get_value_as_int()]
                elif region.get('select'):
                    region['select'].pop(k, None)
            a.connect('value-changed', changed)
            b.connect('value-changed', changed)
            check.connect('toggled', changed)
            self.body.append(controls)

    def _operation(self, choices, make, original, form):
        """Switch operation without losing the ID field or any edits to the other choices."""
        options = {original['op']: deepcopy(original)} if original else {}
        def render(op):
            self.node = options.setdefault(op, make(op))
            while child := panel.get_first_child():
                panel.remove(child)
            container, self.body = self.body, panel
            form(self.node)
            self.body = container
        initial = original['op'] if original else choices[0]
        self._pick('op', 'Operation', choices, initial, render)
        panel = stack(10)
        self.body.append(panel)
        render(initial)

    def _signal(self, key):
        first = next(iter(self.events), None)
        def make(op):
            if op == 'curve':
                end = min(1000, self.duration - self.events[first]['at_ms'])
                return dict(op=op, event=first, idle=0, keys=[[0, 0], [end, 1]])
            if op == 'mix':
                return dict(op=op, a='daylight', b='weather', weight=.5)
            if op == 'invert':
                return dict(op=op, input='daylight')
            return dict(op=op, inputs=['daylight', 'weather'])
        def form(node):
            op = node['op']
            if op == 'curve':
                self._pick('event', 'Event', self.events.keys(), node['event'], lambda v: node.update(event=v))
                self._param(node, 'idle', 'Before event')
                self._curve(node)
            elif op == 'product':
                self._checks(node, 'inputs', 'Multiply 2–16 inputs', {k: title(k) for k in self.names}, node['inputs'])
            elif op == 'mix':
                self._pick('a', 'Input A', self.names, node['a'], lambda v: node.update(a=v))
                self._pick('b', 'Input B', self.names, node['b'], lambda v: node.update(b=v))
                self._param(node, 'weight', 'Weight of B')
            else:
                self._pick('input', 'Input', self.names, node['input'], lambda v: node.update(input=v))
                self._note('The output is one minus the selected input.')
        self._operation(_SIGNAL_OPS if first else _SIGNAL_OPS[1:], make,
                        None if self.adding else self.signals[key], form)

    def _curve(self, node):
        """Select keys directly on the piecewise-linear plot, with precise numeric alternatives."""
        keys = node['keys']
        graph = self.graph = Gtk.DrawingArea(content_height=98, hexpand=True, css_classes=['graph'])
        name_it(graph, 'Event envelope', 'Drag a point vertically to change its level')
        graph.set_cursor_from_name('ns-resize')
        self.body.append(graph)
        current = 0
        def draw(_, cr, width, height):
            w, h = width-18, height-18
            cr.translate(9, 9)
            cr.set_line_width(1)
            cr.set_source_rgba(1, 1, 1, .14)
            for n in range(5):
                cr.move_to(0, n*h/4)
                cr.line_to(w, n*h/4)
                cr.move_to(n*w/4, 0)
                cr.line_to(n*w/4, h)
            cr.stroke()
            pts = [(w*t/max(1, keys[-1][0]), h*(1-v)) for t, v in keys]
            cr.set_line_width(2)
            cr.set_source_rgb(.46, .87, .77)
            for x, y in pts:
                cr.line_to(x, y)
            cr.stroke()
            for n, (x, y) in enumerate(pts):
                cr.set_source_rgb(*((1, .75, .4) if n == current else (.46, .87, .77)))
                cr.arc(x, y, 5 if n == current else 3, 0, tau)
                cr.fill()
        graph.set_draw_func(draw)
        status = label('', ['numeric'], xalign=.5)
        back = icon_button('go-previous-symbolic', 'Previous key', lambda: select(current-1), ['flat'])
        following = icon_button('go-next-symbolic', 'Next key', lambda: select(current+1), ['flat'])
        insert = icon_button('list-add-symbolic', 'Insert key', lambda: edit(True), ['flat'])
        remove = icon_button('list-remove-symbolic', 'Remove key', lambda: edit(False), ['flat'])
        self.body.append(row(back, stretch(status), following, insert, remove, gap=4))
        syncing = False
        def changed(i, v):
            if not syncing:
                keys[current][i] = v
                graph.queue_draw()
        age = self._number('age_ms', 'Age (ms)', keys[0][0], 0, self.duration, lambda v: changed(0, v))
        level = self._number('level', 'Level', keys[0][1], 0, 1, lambda v: changed(1, v), .01)
        self.body.append(_button('Seek to key', lambda: self.seek(min(self.duration-1,
                                    self.events[node['event']]['at_ms'] + keys[current][0]))))
        def select(n):
            nonlocal current, syncing
            syncing, current = True, n
            status.set_text(f'Key {n+1} / {len(keys)}')
            back.set_sensitive(n > 0)
            following.set_sensitive(n+1 < len(keys))
            remove.set_sensitive(len(keys) > 1)
            insert.set_sensitive(len(keys) < 256)
            age.set_range(keys[n-1][0]+1 if n else 0,
                          keys[n+1][0]-1 if n+1 < len(keys) else self.duration)
            age.set_value(keys[n][0])
            level.set_value(keys[n][1])
            graph.queue_draw()
            syncing = False
        def edit(add):
            if not add:
                keys.pop(current)
                select(min(current, len(keys)-1))
                return
            t, v = keys[current]
            if current+1 < len(keys):
                end, other = keys[current+1]
                next_time, next_value = (end+t)//2, (v+other)/2
            else:
                next_time = min(t+1000, self.duration-self.events[node['event']]['at_ms'])
                next_value = v
            if next_time <= t:
                self._warn('Choose a key followed by a gap of at least two milliseconds.')
                return
            keys.insert(current+1, [next_time, next_value])
            select(current+1)
        select(0)
        drag = Gtk.GestureDrag()
        def begin(_, x, y):
            ms = (x-9)*keys[-1][0]/max(1, graph.get_width()-18)
            select(min(range(len(keys)), key=lambda n: abs(keys[n][0]-ms)))
        def move(gesture, dx, dy):
            ok, x, y = gesture.get_start_point()
            if ok:
                level.set_value(round(1-(y+dy-9)/max(1, graph.get_height()-18), 3))
        drag.connect('drag-begin', begin)
        drag.connect('drag-update', move)
        graph.add_controller(drag)

    def _effect(self, key):
        if not self.regions:
            return
        w, h = self.width, self.height
        def make(op):
            return {'tint': dict(op=op, color=[245, 175, 91], strength=.4),
                    'add': dict(op=op, delta=[30, 20, -10], neutral=.5),
                    'patch': dict(op=op, offset=[0, 0], rows=[0, h-1]),
                    'wave': dict(op=op, origin=[0, 0], speed=50, depth_ms=1000,
                                 event=next(iter(self.events), None), color=[50, 70, 90])}[op]
        def form(effect):
            if 'color' in effect:
                swatch = self.fields['color'] = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False))
                value = Gdk.RGBA()
                value.parse(rgb(effect['color']))
                swatch.set_rgba(value)
                name_it(swatch, 'Colour')
                code = label(rgb(effect['color']), ['numeric'])
                def change_color(button, _):
                    c = button.get_rgba()
                    effect['color'] = [round(v*255) for v in (c.red, c.green, c.blue)]
                    code.set_text(rgb(effect['color']))
                swatch.connect('notify::rgba', change_color)
                self.body.append(row(stretch(label('Colour')), code, swatch))
            for k in ('strength', 'neutral'):
                if k in effect:
                    self._param(effect, k, title(k))
            for k, labels, low, high in [
                    ('delta', ('Red', 'Green', 'Blue'), [-255]*3, [255]*3),
                    ('offset', ('Offset X', 'Offset Y'), [1-w, 1-h], [w-1, h-1]),
                    ('rows', ('Top row', 'Bottom row'), [0, 0], [h-1, h-1]),
                    ('origin', ('Origin X', 'Origin Y'), [0, 0], [w-1, h-1])]:
                if k in effect:
                    for i, caption in enumerate(labels):
                        self._number(f'{k}-{i}', caption, effect[k][i], low[i], high[i],
                                     lambda v, e=effect[k], j=i: e.__setitem__(j, v))
            if effect['op'] == 'wave':
                self._pick('event', 'Event', self.events.keys(), effect['event'], lambda v: effect.update(event=v))
                self._param(effect, 'speed', 'Speed (px/s)', -4096, 4096, .1)
                self._param(effect, 'depth_ms', 'Depth (ms)', 0, 120000, 1)
        entry = self.binding = (dict(region=next(iter(self.regions)), signal='daylight')
                                if self.adding else deepcopy(self.effects[key]))
        self._pick('region', 'Region', self.regions.keys(), entry['region'], lambda v: entry.update(region=v))
        self._pick('signal', 'Signal', self.names, entry['signal'], lambda v: entry.update(signal=v))
        self._operation(_EFFECT_OPS if self.events else _EFFECT_OPS[:-1], make,
                        None if self.adding else self.effects[key], form)
        if not self.adding:
            up = icon_button('go-up-symbolic', 'Move effect earlier', lambda: self._move(-1), ['flat'])
            down = icon_button('go-down-symbolic', 'Move effect later', lambda: self._move(1), ['flat'])
            up.set_sensitive(key > 0)
            down.set_sensitive(key+1 < len(self.effects))
            self.body.append(row(stretch(label('Draw order')), up, down))

    def _move(self, delta):
        if not self._permit():
            return
        _, index = self.selection
        result = deepcopy(self.spec)
        effects = result['effects']
        effects.insert(index+delta, effects.pop(index))
        self.apply(result, 'Move effect', ('effect', index+delta))

    def _links(self, category, key):
        """Navigate to immediate upstream and downstream nodes of the committed graph."""
        sources, targets = [], []
        if category == 'signal':
            node = self.signals[key]
            if 'event' in node:
                sources.append(('event', node['event']))
            sources += [('signal', k) for k in _references(node) if k in self.signals]
        if category == 'effect':
            effect = self.effects[key]
            sources.append(('region', effect['region']))
            if effect['signal'] in self.signals:
                sources.append(('signal', effect['signal']))
            if 'event' in effect:
                sources.append(('event', effect['event']))
        if category == 'branch':
            targets += [('event', k) for k, e in self.events.items() if key in e.get('branches', self.branches)]
        if category in ('signal', 'event', 'region'):
            targets += [('signal', k) for k, n in self.signals.items()
                        if (category == 'event' and n.get('event') == key) or
                           (category == 'signal' and key in _references(n))]
            targets += [('effect', i) for i, e in enumerate(self.effects) if e.get(category) == key]
        for heading, links in [('INPUTS', sources), ('USED BY', targets)]:
            if not links:
                continue
            self.body.append(label(heading, ['section']))
            names = {cat: self._items(cat) for cat in {c for c, k in links}}
            for cat, k in dict.fromkeys(links):
                name = cat.capitalize() + '   ·   ' + names[cat][k]
                button = Gtk.Button(child=row(stretch(label(name, ellipsize=True)),
                                               Gtk.Image(icon_name='go-next-symbolic')), css_classes=['flat'])
                button.connect('clicked', lambda _, c=cat, target=k: self.select(c, target))
                self.body.append(name_it(button, name))

    def _warn(self, text):
        self.error.set_text(text)
        self.error.set_visible(True)

    def _candidate(self):
        # Ctrl+S can run while a spin button still holds uncommitted text.
        root = self.widget.get_root()
        focus = root.get_focus() if root else None
        if focus and focus.is_ancestor(self.widget):
            spin_field = focus.get_ancestor(Gtk.SpinButton)
            if spin_field:
                spin_field.update()
        category, key = self.selection
        world = deepcopy(self.draft)
        t = world['timeline']
        if self.adding and 'id' in self.fields:
            new = self.fields['id'].get_text().strip()
            if category == 'branch':
                for event in t['events']:
                    if key in event.get('branches', ()):
                        event['branches'].append(new)
            key = new
        if category == 'branch':
            t['branches'][key] = self.fields['label'].get_text()
            if self.fields['default'].get_active():
                t['default_branch'] = key
        elif category == 'event':
            if self.adding:
                t['events'][-1]['id'] = key
        elif category == 'marker':
            marker = (world['markers'][-1] if self.adding else
                      world['markers'][list(self.markers).index(key)])
            marker['title'] = self.fields['title'].get_text()
            key = marker['at_ms']
        elif category == 'signal':
            t['signals'][key] = deepcopy(self.node)
        elif category == 'region' and self.adding:
            world['regions'][key] = self.new_region
        elif category == 'effect':
            effect = dict(deepcopy(self.node), region=self.binding['region'], signal=self.binding['signal'])
            if self.adding:
                key = len(self.effects)
                world['effects'].append(effect)
            else:
                world['effects'][key] = effect
        return world, (category, key)

    def _commit(self):
        world, selection = self._candidate()
        category, key = selection
        if self.adding and 'id' in self.fields and key in self._items(category):
            self._warn('That ID is already in use.')
            return
        self.apply(world, ('Add ' if self.adding else 'Edit ') + category, selection)

    def _delete(self):
        if not self._permit():
            return
        category, key = self.selection
        world = deepcopy(self.spec)
        t = world['timeline']
        if category == 'branch':
            if key == t['default_branch']:
                self._warn('Choose another playback default first.')
                return
            del t['branches'][key]
            for event in t['events']:
                if key in event.get('branches', ()):
                    if len(event['branches']) == 1:
                        self._warn('Reassign the events that only run on this branch first.')
                        return
                    event['branches'].remove(key)
        elif category == 'region':
            del world['regions'][key]
        elif category == 'effect':
            world['effects'].pop(key)
        elif category == 'marker':
            world['markers'].pop(list(self.markers).index(key))
        elif category == 'signal':
            del t['signals'][key]
        elif category == 'event':
            t['events'].pop(list(self.events).index(key))
        self.apply(world, 'Remove ' + category, (category, None))
