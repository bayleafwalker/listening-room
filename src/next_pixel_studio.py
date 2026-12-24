"""Coordinate world editing, the existing plate canvas and a shared undo stack."""
from copy import deepcopy

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

import pixel_documents
import pixel_scene
import pixel_world
from pixel_edit import points
from next_pixel_controls import label, row, stack, stretch
from next_pixel_events import EventStrip
from next_pixel_history import HistoryInspector
from next_pixel_trace import TraceInspector


class Studio:
    def __init__(self, host):
        self.ed = host
        self.mode = 'layer'
        self.region = self.node = self.point = self.pending = None
        self.history = HistoryInspector(self.apply, host.world.jump_to, self.select_region)
        self.trace = TraceInspector(self.jump)
        self.events = EventStrip(self.choose_event, self.apply)
        self.history.can_leave = self.can_leave
        self.history.on_select = lambda selection: self.events.update(self.ed.doc.world, self.branch(), selection)
        self.events.set_visible(False)
        host.world.panel.prepend(self.events)
        self.tabs = row(gap=0)
        self.tabs.add_css_class('linked')
        self.tabs.add_css_class('bar')
        self.buttons = {}
        for key, word in [('layer', 'Layer'), ('history', 'History'), ('trace', 'Explain')]:
            w = Gtk.ToggleButton(label=word)
            if self.buttons:
                w.set_group(self.buttons['layer'])
            else:
                w.set_active(True)
            w.connect('toggled', self.switch, key)
            self.buttons[key] = w
            self.tabs.append(stretch(w))
        self.scroll = Gtk.ScrolledWindow(width_request=308, vexpand=True,
                                        hscrollbar_policy=Gtk.PolicyType.NEVER, css_classes=['inspector'])
        self.scroll.set_visible(False)
        self.empty = stack(12, 14)
        self.empty.append(label('HISTORY', ['section']))
        self.empty.append(label('Start with one branch, three environmental controls and a sixteen-minute timeline. '
                                'The existing local motion continues underneath.', ['note'], wrap=True))
        self.add = Gtk.Button(label='Create history', css_classes=['suggested-action'])
        self.add.connect('clicked', lambda *_: self.create())
        self.empty.append(self.add)

    def form_pending(self):
        if self.mode == 'history' and self.ed.doc and self.ed.doc.world and self.history.pending:
            self.ed.toast('Apply or reset the history form first.')
            return True
        return False

    def can_leave(self):
        return not self.ed.unfinished() and not self.form_pending()

    def create(self):
        spec = dict(schema=pixel_world.SCHEMA, size=self.ed.doc.source['size'],
                    timeline=dict(duration_ms=960000, default_branch='main', branches={'main': 'Main'},
                                  axes=dict(daylight=.5, season=.5, weather=.5), events=[], signals={}),
                    markers=[], regions={}, effects=[])
        self.apply(spec, 'Create history', ('defaults', None))

    def reset(self):
        self.region = self.node = self.point = self.pending = None
        self.ed.canvas.pick = self.ed.canvas.probe = None
        self.trace.clear()
        self.history.selection = None
        self.buttons['layer'].set_active(True)

    def switch(self, widget, key):
        if not widget.get_active() or key == self.mode:
            return
        ed = self.ed
        if not self.can_leave():
            self.buttons[self.mode].set_active(True)
            return
        self.mode = key
        self.region = self.node = None
        ed.canvas.pick = self.pick if key == 'trace' else None
        ed.canvas.probe = self.point if key == 'trace' else None
        ed.tools['edit'].set_active(True)
        ed.mask.set_active(False)
        ed.inspector.set_visible(key == 'layer')
        self.scroll.set_visible(key != 'layer')
        if key == 'history' and ed.doc.world:
            ed.world.mode.set_active(True)
        if key == 'trace':
            ed.play(False)
            ed.review.delta.set_active(False)
            self.trace.clear()
        self.refresh()
        ed.request_preview(True)

    def refresh(self, selection=None):
        ed = self.ed
        history = self.mode == 'history'
        self.events.set_visible(history and ed.doc.world is not None)
        if history:
            if ed.doc.world:
                self.history.show(ed.doc.world, self.branch(), selection)
                self.scroll.set_child(self.history.widget)
                category, key = self.history.selection
                self.events.update(ed.doc.world, self.branch(), self.history.selection)
                self.region = key if category == 'region' else None
            else:
                self.region = None
                self.scroll.set_child(self.empty)
        elif self.mode == 'trace':
            self.scroll.set_child(self.trace.widget)
        else:
            self.scroll.set_child(None)
        self.scroll.get_vadjustment().set_value(0)
        self.set_canvas()

    def branch(self):
        ctl = self.ed.world
        return ctl.keys[ctl.history.get_selected()] if ctl.world else None

    def transport_changed(self):
        ed = self.ed
        if ed.updating or ed.world.syncing or not ed.doc:
            return
        if self.mode == 'history' and ed.doc.world:
            if not ed.world.active:
                if self.can_leave():
                    self.buttons['layer'].set_active(True)
                else:
                    ed.world.mode.set_active(True)
            else:
                self.history.branch = self.branch()
                self.events.update(ed.doc.world, self.branch(), self.history.selection)

    def choose_event(self, key, ms):
        if not self.can_leave():
            return
        self.history.select('event', key)
        self.events.selected = key
        self.scroll.get_vadjustment().set_value(0)
        self.ed.world.jump_to(ms)

    def set_canvas(self):
        ed = self.ed
        layer = ed.doc.layer if self.mode == 'layer' else None
        selection = ed.doc.selection
        if self.region:
            layer = dict(ed.doc.world['regions'][self.region], id=self.region)
            selection = self.node
        ed.canvas.set_layer(layer, selection)
        for key in ('area', 'exclude', 'strokes', 'path'):
            visible = key in layer if layer and layer.get('kind') == 'cycle' else key in ('area', 'exclude')
            ed.tools[key].set_visible(bool(layer and visible))
        ed.mask.set_visible(layer is not None)
        ed.guides.set_visible(layer is not None)
        if not layer:
            ed.hint.set_text('Select a pixel to trace its colour.' if self.mode == 'trace' else
                             'Select an event or drag it along the timeline.' if ed.doc.world else
                             'Create a history to add events and branches.')
        elif self.region:
            ed.hint.set_text('Edit the region outline. Delete removes a point. Shift+Delete removes a shape.')
        elif ed.canvas.tool == 'edit':
            ed.hint.set_text('Drag a point to move it. Scroll to zoom.')

    def select_region(self, name):
        ed = self.ed
        self.region, self.node = name, None
        ed.tools['edit'].set_active(True)
        if name:
            ed.guides.set_active(True)
        self.set_canvas()
        self.scroll.get_vadjustment().set_value(0)
        ed.request_preview(True)

    def geometry(self, layer, node, final):
        if self.form_pending():
            self.set_canvas()
            return
        edited = {k: v for k, v in layer.items() if k != 'id'}
        spec = self.ed.doc.world
        candidate = dict(spec, regions={**spec['regions'], self.region: edited})
        if not final:
            self.ed.request_preview(provisional=candidate)
            return
        self.ed.tools['edit'].set_active(True)
        if self.apply(candidate, 'Reshape region · ' + self.region, ('region', self.region)):
            self.node = node
        self.set_canvas()
        self.ed.request_preview(True)

    def remove_point(self, whole):
        if not self.region or not self.node:
            return
        layer = deepcopy(self.ed.canvas.layer)
        key, shape, _ = self.node
        polygon = points(layer, self.node)
        if not whole and len(polygon) > 3:
            polygon.pop(self.node[2])
        elif len(layer[key]) > 1:
            layer[key].pop(shape)
        elif key == 'exclude':
            del layer[key]
        else:
            self.ed.toast('Keep at least one area in the region.')
            return
        self.geometry(layer, None, True)

    def compile(self, spec):
        engine = self.ed.engine
        if spec is self.ed.doc.base_world:
            return engine.world
        world = None
        if spec is not None:
            pixel_world.encode(spec)
            world = pixel_world.World(spec, engine, previous=self.ed.world.world)
        if engine.artwork is not None:
            engine.artwork.validate(world)
        return world

    def sync(self, compiled=..., selection=None):
        ed = self.ed
        old = ed.world.world
        if compiled is ...:
            if (old.spec if old else None) is ed.doc.world:
                return
            compiled = self.compile(ed.doc.world)
        self.node = self.pending = None
        ed.world.install(compiled, ed.doc.source['fps'], keep_view=True)
        if compiled and self.mode == 'history':
            ed.world.mode.set_active(True)
            if selection and selection[0] == 'branch' and selection[1] in ed.world.keys:
                ed.world.history.set_selected(ed.world.keys.index(selection[1]))
        self.refresh(selection)
        ed.history_state()
        ed.request_preview(True)

    def apply(self, candidate, action, selection=None):
        ed = self.ed
        if ed.busy or ed.original.get_active() or ed.unfinished():
            return False
        if action.startswith('Move event ·') and self.form_pending():
            return False
        try:
            compiled = self.compile(candidate)
        except (ValueError, OverflowError) as error:
            ed.toast(str(error))
            return False
        ed.doc.set_world(candidate, action)
        self.sync(compiled if ed.doc.world is candidate else ed.world.world, selection)
        return True

    def pick(self, point):
        self.point = point
        self.ed.play(False)
        self.ed.request_preview(True)

    def jump(self, category, key):
        ed = self.ed
        if category == 'layer':
            self.buttons['layer'].set_active(True)
            index = next(i for i, l in enumerate(ed.doc.source['layers']) if l['id'] == key)
            ed.layers.select_row(ed.layers.get_row_at_index(index))
            return
        self.buttons['history'].set_active(True)
        self.history.select(category, key)
        self.events.update(ed.doc.world, self.branch(), self.history.selection)

    def restore(self, source, world, action):
        """Use a verified review revision as one undoable change to this drawing."""
        ed = self.ed
        try:
            source = dict(source, id=ed.doc.source['id'])
            spec = pixel_documents.compile_spec(source)
            pixel_scene.Scene(spec, ed.engine.indices, ed.engine.palette, previous=ed.engine)
            compiled = self.compile(world)
        except ValueError as exc:
            ed.toast(str(exc))
            return False
        ed.doc.replace(source, active=source['layers'][0]['id'], world=world, action=action)
        self.sync(compiled)
        ed.rebuild()
        return True

    def frame(self, tick, fps):
        ed = self.ed
        if self.events.get_visible():
            self.events.position = tick * 1000 // fps
            self.events.queue_draw()
        if self.mode == 'trace' and ed.preview.report:
            self.trace.show(ed.preview.report)
        ed.review.update(ed.preview.changed)
