"""Private correction review. Only an explicit Use revision changes the editor."""
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Gsk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk
import numpy as np

from next_async import error_text, pool, run_async
from next_pixel_controls import row, stack, stretch
from next_widgets import icon_button, label, name_it
import pixel_corrections as corrections

_workers = pool('pixel-review')


def _clock(ms):
    minutes, rest = divmod(ms, 60000)
    return f'{minutes:02d}:{rest//1000:02d}.{rest%1000:03d}'


def _render(record, engine, step, sample, reference):
    """Render the same request independently against both branch sets."""
    selected = corrections.revision(record, step)
    request = record['proofs'][sample]['request']
    meta, image = corrections.render(selected, engine, request)
    other, baseline = corrections.render(record[reference], engine, request)
    a, b = np.frombuffer(image, '<u4'), np.frombuffer(baseline, '<u4')
    changed = (a != b).reshape(engine.height, engine.width)
    count = int(np.count_nonzero(changed))
    bounds = None
    if count:
        rows, cols = np.flatnonzero(changed.any(axis=1)), np.flatnonzero(changed.any(axis=0))
        bounds = (int(cols[0]), int(rows[0]), int(cols[-1]), int(rows[-1]))
    diff = np.frombuffer(image, np.uint8).reshape(-1, 4).copy()
    diff[:, :3] //= 4
    diff[changed.ravel(), :3] = [255, 195, 91]
    return selected, meta, other, count, bounds, (image, baseline, diff.tobytes())


class _Wipe(Gtk.Widget):
    """Keep both textures in a common pixel grid and move only the reveal edge."""
    def __init__(self):
        super().__init__(hexpand=True, vexpand=True)
        self.textures = self.bounds = None
        self.mode, self.focused, self.split = 0, False, .5
        drag = Gtk.GestureDrag()
        drag.connect('drag-begin', self.begin)
        drag.connect('drag-update', lambda _, dx, dy: self.move(self.origin + dx))
        self.add_controller(drag)
        self.set_tooltip_text('In Split view, drag the divider to compare each pixel.')

    def begin(self, gesture, x, y):
        self.origin = x
        self.move(x)

    def move(self, x):
        if self.mode == 0:
            self.split = min(1., max(0., x/max(1, self.get_width())))
            self.queue_draw()

    def do_snapshot(self, snapshot):
        if not self.textures:
            return
        current, reference, diff = self.textures
        w, h = self.get_width(), self.get_height()
        iw, ih = current.get_width(), current.get_height()
        scale = min(w/iw, h/ih)
        x, y = (w-iw*scale)/2, (h-ih*scale)/2
        if self.focused and self.bounds:
            l, t, r, b = self.bounds
            scale = max(scale, min(10, w/(r-l+33), h/(b-t+33)))
            x = max(min(0, (w-(l+r+1)*scale)/2), w-iw*scale)
            y = max(min(0, (h-(t+b+1)*scale)/2), h-ih*scale)
        rect = Graphene.Rect().init(x, y, iw*scale, ih*scale)
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, h))
        texture = (current, current, reference, diff)[self.mode]
        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.NEAREST, rect)
        if self.mode == 0:
            split = round(w*self.split)
            snapshot.push_clip(Graphene.Rect().init(0, 0, split, h))
            snapshot.append_scaled_texture(reference, Gsk.ScalingFilter.NEAREST, rect)
            snapshot.pop()
            ink = Gdk.RGBA()
            ink.parse('#75dec6')
            snapshot.append_color(ink, Graphene.Rect().init(split-1, 0, 2, h))
        snapshot.pop()


class ReplayWindow(Adw.Window):
    """Review a verified record for this plate. Only the newest request may be used."""
    def __init__(self, parent, record, engine, apply):
        super().__init__(application=parent.get_application(), transient_for=parent, modal=True,
                         destroy_with_parent=True, title='Review corrections', default_width=1080, default_height=710)
        self.add_css_class('scene-editor')
        self.record, self.engine, self.apply = record, engine, apply
        self.version = self.changed = 0
        self.busy = self.closed = False
        self.error = ''
        self.texture = self.revision = None
        self.connect('close-request', self.closing)
        self.connect('destroy', self.closing)
        self.total = len(record['edits'])
        shell = stack(0)
        self.set_content(shell)
        self.use = Gtk.Button(label='Use revision', css_classes=['save'])
        self.use.connect('clicked', self.accept)
        badge = record['method'] + '   ·   ' + record['outcome'].capitalize()
        info = stretch(label(badge, ['note'], ellipsize=True))
        info.set_tooltip_text(badge)
        header = row(label('Review corrections', ['brand']), info, self.use,
                     Gtk.WindowControls(side=Gtk.PackType.END))
        header.add_css_class('editor-bar')
        shell.append(Gtk.WindowHandle(child=header))

        def choices(name, values):
            return name_it(Gtk.DropDown.new_from_strings(values), name)
        proofs = record['proofs']
        names = []
        for i, proof in enumerate(proofs, 1):
            request = proof['request']
            branch = request.get('branch', 'Default')
            # Two pins may share a time and branch but differ on just one axis.
            tag = branch if len(branch) <= 23 else branch[:22] + '…'
            names.append(f"{i:02d}   ·   {_clock(request['elapsed_ms'])}   ·   {tag}")
        self.sample = choices('Proof sample', names)
        self.sample.set_selected(max(range(len(proofs)), key=lambda i: proofs[i]['changed_pixels']))
        self.compare = choices('Compare with', ['Proposal', 'Final'])
        self.mode = choices('Review mode', ['Split', 'Revision', 'Reference', 'Differences'])
        self.focus = Gtk.ToggleButton(label='Focus changes')
        bar = row(label('Sample', ['note']), self.sample, stretch(Gtk.Box()),
                  label('Compare with', ['note']), self.compare, self.mode, self.focus)
        bar.add_css_class('bar')
        shell.append(bar)
        self.reference = stretch(label('', ['note'], ellipsize=True))
        self.current = stretch(label('', ['note'], xalign=1, ellipsize=True))
        captions = row(self.reference, self.current)
        captions.add_css_class('bar')
        shell.append(captions)
        self.canvas = _Wipe()
        shell.append(self.canvas)
        self.message = stretch(label('', ['numeric'], ellipsize=True))
        self.spinner = Gtk.Spinner()
        status = row(self.spinner, self.message)
        status.add_css_class('bar')
        shell.append(status)
        controls = stack(6)
        controls.add_css_class('transport')
        self.action = stretch(label('', ['primary'], ellipsize=True))
        self.position = label('', ['numeric'])
        controls.append(row(self.action, self.position))
        self.step = stretch(Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, max(1, self.total), 1))
        self.step.set_round_digits(0)
        self.step.set_value(self.total)
        self.step.set_sensitive(self.total > 0)
        name_it(self.step, 'Correction step', 'From the original proposal to the reviewed revision')
        self.back = icon_button('media-skip-backward-symbolic', 'Previous revision', lambda: self.offset(-1))
        self.next = icon_button('media-skip-forward-symbolic', 'Next revision', lambda: self.offset(1))
        controls.append(row(self.back, label('Proposal', ['note']), self.step, label('Final', ['note']), self.next))
        for key in ('brief', 'note'):
            if record[key]:
                line = key.capitalize() + '   ·   ' + record[key]
                text = label(line, ['note'], ellipsize=True)
                text.set_tooltip_text(line)
                controls.append(text)
        shell.append(controls)
        self.step.connect('value-changed', self.request)
        self.sample.connect('notify::selected', self.request)
        self.compare.connect('notify::selected', self.request)
        self.mode.connect('notify::selected', self.view)
        self.focus.connect('toggled', self.view)
        self.request()

    def offset(self, delta):
        self.step.set_value(self.step.get_value()+delta)

    def request(self, *_):
        self.version += 1
        self.use.set_sensitive(False)
        self.revision = self.texture = None
        self.error = ''
        self.changed = 0
        request = self.record['proofs'][self.sample.get_selected()]['request']
        self.sample.set_tooltip_text('   ·   '.join(f'{key} {value}' for key, value in request.items()))
        self.spinner.start()
        self.message.set_text('Rendering revision…')
        step = round(self.step.get_value())
        edit = self.record['edits'][step-1] if step else None
        action = edit['action'] if edit else 'Original proposal'
        self.action.set_text(action)
        self.action.set_tooltip_text(action)
        when = '' if self.record['origin'] == 'import' else _clock(edit['elapsed_ms'] if edit else 0) + '   ·   '
        self.position.set_text(f'{when}Step {step} / {self.total}')
        self.back.set_sensitive(bool(step))
        self.next.set_sensitive(step < self.total)
        if not self.busy:
            self.start()

    def start(self):
        self.busy = True
        version, step, sample = self.version, round(self.step.get_value()), self.sample.get_selected()
        ref = ('proposal', 'final')[self.compare.get_selected()]
        run_async(lambda: _render(self.record, self.engine, step, sample, ref),
                  lambda result: self.ready(version, result), lambda err: self.ready(version, None, err), _workers)

    def ready(self, version, result, error=None):
        if self.closed:
            return
        if version != self.version:
            self.start()
            return
        self.busy = False
        self.spinner.stop()
        if error is not None:
            self.error = error_text(error)
            self.focus.set_sensitive(False)
            self.canvas.textures = None
            self.canvas.queue_draw()
            self.current.set_text('')
            self.reference.set_text('')
            self.message.set_text('Cannot render this step · ' + self.error)
            self.message.set_tooltip_text(self.error)
            return
        self.revision, current, other, self.changed, self.canvas.bounds, images = result
        w, h = self.engine.width, self.engine.height
        self.canvas.textures = tuple(Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8,
                                                           GLib.Bytes.new(data), w*4) for data in images)
        self.texture = self.canvas.textures[0]
        self.focus.set_sensitive(bool(self.changed))
        self.use.set_sensitive(True)
        for widget, tag, frame in ((self.reference, ('Proposal', 'Final')[self.compare.get_selected()], other),
                                   (self.current, 'Revision', current)):
            text = tag + '   ·   ' + (frame['branch'] or 'Loop')
            for axis, value in frame['axes'].items():
                text += f'   {axis} {value:.0%}'
            widget.set_text(text)
            widget.set_tooltip_text(text)
        self.view()

    def view(self, *_):
        mode = self.canvas.mode = self.mode.get_selected()
        self.canvas.focused = self.focus.get_active()
        self.canvas.set_cursor_from_name('col-resize' if mode == 0 else 'default')
        self.canvas.queue_draw()
        if self.busy or self.error:
            return
        hint = ['Drag to compare', 'Showing selected revision', 'Showing reference', 'Changed pixels in gold'][mode]
        self.message.set_text(f'{self.changed:,} changed pixels   ·   {hint}')
        self.message.set_tooltip_text(None)

    def accept(self, *_):
        if self.revision is not None and not self.closed:
            snapshot = self.revision
            action = f'Replay correction {self.record["sha256"][:12]} step {round(self.step.get_value())}'
            if self.apply(snapshot['source'], snapshot['world'], action):
                self.close()

    def closing(self, *_):
        self.closed = True
        return False
