"""Draggable event positions on the same clock as the world transport."""
from copy import deepcopy

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk

from next_widgets import name_it


class EventStrip(Gtk.DrawingArea):
    """Show participating events in colour and other branches in outline."""

    def __init__(self, choose, commit):
        super().__init__(content_height=41, hexpand=True)
        name_it(self, 'History events', 'Click to inspect an event. Drag to move it. Hold Shift for milliseconds.')
        self.choose, self.commit = choose, commit
        self.spec = self.selected = self.dragging = None
        self.position = 0
        self.set_draw_func(self.draw)
        self.drag = Gtk.GestureDrag(button=1)
        self.drag.connect('drag-begin', self.begin)
        self.drag.connect('drag-update', self.move)
        self.drag.connect('drag-end', self.end)
        self.add_controller(self.drag)

    def update(self, spec, branch, selection):
        self.spec, self.branch = spec, branch
        self.selected = selection[1] if selection and selection[0] == 'event' else None
        self.dragging = None
        self.queue_draw()

    def coordinate(self, ms):
        return 12 + (self.get_width() - 24) * ms / self.spec['timeline']['duration_ms']

    def begin(self, gesture, x, _y):
        if not self.spec:
            return
        events = self.spec['timeline']['events']
        near = [(abs(self.coordinate(e['at_ms']) - x), i) for i, e in enumerate(events)]
        if not near or min(near)[0] > 14:
            return
        index = min(near)[1]
        event = events[index]
        self.dragging = (index, event['at_ms'])
        self.queue_draw()

    def move(self, gesture, dx, dy):
        if self.dragging is None:
            return
        i, _ = self.dragging
        timeline = self.spec['timeline']
        old, duration = timeline['events'][i]['at_ms'], timeline['duration_ms']
        new = old + dx * duration / max(1, self.get_width() - 24)
        unit = 1 if gesture.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK else min(1000, max(1, duration//100))
        ms = old if abs(dx) < 3 else int(round(new/unit)*unit)
        self.dragging = (i, max(0, min(ms, duration - 1)))
        self.queue_draw()

    def end(self, gesture, dx, dy):
        if self.dragging is None:
            return
        self.move(gesture, dx, dy)
        i, new = self.dragging
        self.dragging = None
        event = self.spec['timeline']['events'][i]
        if new == event['at_ms']:
            self.choose(event['id'], new)
        else:
            candidate = deepcopy(self.spec)
            candidate['timeline']['events'][i]['at_ms'] = new
            if self.commit(candidate, 'Move event · ' + event['id'], ('event', event['id'])):
                self.choose(event['id'], new)
        self.queue_draw()

    def draw(self, _, cr, width, height):
        if not self.spec:
            return
        cr.set_source_rgb(.075, .095, .12)
        cr.paint()
        cr.set_line_width(1)
        cr.set_font_size(11)
        entries = []
        for i, e in enumerate(self.spec['timeline']['events']):
            moving = self.dragging and self.dragging[0] == i
            ms = self.dragging[1] if moving else e['at_ms']
            live = 'branches' not in e or self.branch in e['branches']
            selected = e['id'] == self.selected or moving
            colour = (1, .77, .49) if selected else (.52, .87, .78) if live else (.58, .63, .69)
            x = self.coordinate(ms)
            cr.set_source_rgb(*colour)
            cr.move_to(x, 21)
            cr.line_to(x+6, 27)
            cr.line_to(x, 33)
            cr.line_to(x-6, 27)
            cr.close_path()
            cr.fill() if live else cr.stroke()
            caption = e['id'].replace('-', ' ').capitalize()
            if moving:
                caption = f'{ms//60000:02d}:{ms//1000%60:02d}.{ms%1000:03d}'
            entries.append((not selected, x, caption, colour))
        occupied = []
        for _, x, caption, colour in sorted(entries):
            size = cr.text_extents(caption).width
            left = max(6, min(x-size/2, width-size-6))
            if size > width-12 or any(left < b+8 and left+size > a-8 for a,b in occupied):
                continue
            occupied.append((left, left+size))
            cr.set_source_rgb(*colour)
            cr.move_to(left, 15)
            cr.show_text(caption)
        x = self.coordinate(self.position)
        cr.set_source_rgba(1, 1, 1, .8)
        cr.rectangle(x-1, 20, 2, 20)
        cr.fill()
