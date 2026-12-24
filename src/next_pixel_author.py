"""Private motion layout, proposal preview and audit in the existing scene editor."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango
from PIL import Image

import authoring
from next_async import error_text, run_async
from next_pixel_canvas import Canvas
from next_pixel_controls import rgb, row, spin, stack, stretch
from next_pixel_preview import Preview, world_ticks
from next_widgets import icon_button, label, name_it

MATERIALS = {'rain': 'Rain', 'bubbles': 'Rising bubbles', 'flow': 'Waterfall', 'embers': 'Embers',
             'chase-right': 'Lamps →', 'chase-left': 'Lamps ←', 'ripple': 'Ripples'}
VERSIONS = ['Current', 'First proposal', 'Reviewed', 'Combined']
METHODS = {'layout': 'Build from regions', 'current': 'Check current drawing',
           'direct': 'Import model proposal…', 'reference': 'Fit reference frames…'}
TINTS = {'tracks': (.45, .92, .81), 'protect': (1., .52, .47),
         'source': (1., .79, .37), 'spill': (.59, .75, 1.)}
CUE_TIMES = {'at_ms': ('Start', 500), 'lag_ms': ('Reflection delay', 100),
             'rise_ms': ('Rise', 250), 'hold_ms': ('Hold', 250), 'fade_ms': ('Fade', 250),
             'duration_ms': ('History length', 500)}


def _button(text, callback):
    w = Gtk.Button(label=text)
    w.connect('clicked', lambda *_: callback())
    return w


def _note(text):
    result = label(text, ['note'], wrap=True)
    result.set_max_width_chars(34)
    return result


class Layout(Canvas):
    """Use the editor's fitted plate coordinates and zoom for inclusive boxes."""

    def __init__(self, owner):
        self.owner = owner
        self.start = self.draft_box = None
        super().__init__(None, None, owner.hover, lambda *_: None)
        self.set_tool('box')
        self.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                             ['Motion regions', 'Drag to redraw the region. Scroll to zoom. Middle-drag to pan.'])

    def _begin(self, gesture, x, y):
        if gesture is self.drag and self.guides:
            self.grab_focus()
            self.start = self._pixel(x, y)
            return
        super()._begin(gesture, x, y)

    def _drag(self, gesture, dx, dy, final=False):
        if not self.start:
            return super()._drag(gesture, dx, dy, final)
        x, y = self.start
        x1 = max(0, min(self.width_px - 1, x + round(dx/self.scale)))
        y1 = max(0, min(self.height_px - 1, y + round(dy/self.scale)))
        self.draft_box = [min(x, x1), min(y, y1), max(x, x1), max(y, y1)]
        if final:
            box = self.draft_box
            self.start = self.draft_box = None
            if (x1, y1) != (x, y):
                self.owner.redraw(box)
        self.queue_draw()

    def cancel(self):
        self.start = self.draft_box = None
        return super().cancel()

    def do_snapshot(self, snapshot):
        super().do_snapshot(snapshot)
        if not self.texture or not self.guides:
            return
        cr = snapshot.append_cairo(Graphene.Rect().init(0, 0, *self._size))
        for i, (key, _, box, _) in enumerate(self.owner.regions()):
            selected = i == self.owner.selection
            l, t, r, b = self.draft_box if selected and self.draft_box else box
            x, y = self.left + l*self.scale, self.top + t*self.scale
            tint = TINTS[key]
            cr.rectangle(x, y, (r+1-l)*self.scale, (b+1-t)*self.scale)
            cr.set_source_rgba(*tint, .13 if selected else .05)
            cr.fill_preserve()
            cr.set_line_width(4 if selected else 3)
            cr.set_source_rgba(.02, .05, .09, .7)
            cr.stroke_preserve()
            cr.set_line_width(2 if selected else 1)
            cr.set_source_rgb(*tint)
            cr.stroke()
            cr.rectangle(x, y, 24, 19)
            cr.fill()
            cr.set_source_rgb(.02, .07, .08)
            cr.set_font_size(12)
            cr.move_to(x+4, y+14)
            cr.show_text(str(i+1))


class AuthorWindow(Adw.Window):
    """Every run uses frozen inputs. Only the Apply button may change the document."""

    def __init__(self, editor):
        super().__init__(application=editor.get_application(), transient_for=editor, modal=True,
                         destroy_with_parent=True, title='Compose motion', default_width=1210, default_height=840)
        self.add_css_class('scene-editor')
        self.ed, self.engine, self.doc = editor, editor.engine, editor.doc
        self.source, self.world = self.doc.source, self.doc.world
        self.size = self.source['size']
        self.closed = self.busy = self.syncing = False
        self.selection = 0
        self.result = self.scores = self.saved_run = self.combined = None
        self.running = editor.preview.playing
        editor.play(False)
        self.connect('close-request', self.closing)
        self.connect('destroy', self.closing)
        self.preview = Preview(self.frame, self.error)
        self.shell = stack(0)
        self.toasts = Adw.ToastOverlay(child=self.shell)
        self.set_content(self.toasts)
        self.build_header()
        self.build_stage()
        self.build_form()
        self.shell.append(row(stretch(self.stage), self.panel, gap=0))
        self.build_footer()
        self.load(editor.author_brief or self.initial())
        self.show_score()

    def build_header(self):
        info = stretch(label(self.source['title'], ['note'], ellipsize=True))
        plate = _button('Save plate…', lambda: self.pick('plate'))
        plate.set_tooltip_text('Save an indexed PNG without metadata for a model or artist.')
        request = _button('Model request…', lambda: self.pick('request'))
        request.set_tooltip_text('Save your brief, image identity and proposal format locally. No upload.')
        head = row(label('Compose motion', ['brand']), info,
                   _button('Load brief…', lambda: self.pick('open')), _button('Save brief…', lambda: self.pick('save')),
                   plate, request, Gtk.WindowControls(side=Gtk.PackType.END))
        head.add_css_class('editor-bar')
        self.shell.append(Gtk.WindowHandle(child=head))

    def build_stage(self):
        self.stage = stack(0)
        self.stage.add_css_class('stage')
        self.canvas = Layout(self)
        self.guides = Gtk.ToggleButton(label='Regions', active=True)
        self.guides.connect('toggled', lambda w: self.canvas.set_guides(w.get_active()))
        self.version = name_it(Gtk.DropDown.new_from_strings(VERSIONS[:3]), 'Revision')
        self.version.connect('notify::selected', self.show_score)
        self.branch = name_it(Gtk.DropDown(), 'History branch')
        self.branch.connect('notify::selected', self.branch_changed)
        self.coords = label('', ['numeric'])
        bar = row(self.version, self.branch, stretch(Gtk.Box()), self.coords, self.guides,
                  icon_button('zoom-out-symbolic', 'Zoom out', lambda: self.canvas.zoom_by(.8)),
                  icon_button('zoom-in-symbolic', 'Zoom in', lambda: self.canvas.zoom_by(1.25)),
                  _button('Fit', self.canvas.fit), gap=5)
        bar.add_css_class('bar')
        self.stage.append(bar)
        self.stage.append(self.canvas)
        self.play = Gtk.ToggleButton(label='Play')
        self.play.connect('toggled', lambda w: self.playing(w.get_active()))
        self.seek = stretch(Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1))
        self.seek.set_round_digits(0)
        name_it(self.seek, 'Preview time', 'Scrub this revision and pause')
        self.seek.connect('value-changed', self.scrub)
        self.clock = label('', ['numeric'])
        self.clock.set_width_chars(9)
        self.peak = _button('Cue peak', self.jump)
        controls = row(self.play, self.seek, self.clock, self.peak)
        controls.add_css_class('transport')
        self.stage.append(controls)
        self.message = label('', ['note'], wrap=True)
        self.message.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.stage.append(Gtk.ScrolledWindow(child=self.message, min_content_height=62, max_content_height=120,
                                             propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                             css_classes=['bar']))

    def build_form(self):
        self.panel = stack(8, 12)
        self.panel.set_hexpand(False)
        self.panel.set_size_request(340, -1)
        self.panel.add_css_class('inspector')
        self.intent = name_it(Gtk.Entry(max_length=1000, placeholder_text='Describe the movement'), 'Motion brief')
        self.intent.connect('changed', self.intent_changed)
        self.region = name_it(Gtk.DropDown(), 'Selected region')
        self.region.connect('notify::selected', self.selected)
        self.remove = icon_button('edit-delete-symbolic', 'Remove selected region or light pair', self.delete)
        self.form = stack()
        self.panel.append(label('MOTION BRIEF', ['section']))
        self.panel.append(self.intent)
        self.panel.append(label('REGIONS', ['section']))
        self.panel.append(row(*[stretch(_button(word, lambda k=key: self.add(k))) for key, word in
                                [('tracks', '+ Track'), ('protect', '+ Protect'), ('cue', '+ Lights')]], gap=4))
        self.panel.append(row(stretch(self.region), self.remove))
        self.panel.append(_note('Drag on the painting to redraw the selected box. Scroll to zoom. Middle-drag to pan.'))
        self.panel.append(Gtk.ScrolledWindow(child=self.form, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.panel.append(Gtk.Separator())
        self.method = name_it(Gtk.DropDown.new_from_strings(list(METHODS.values())), 'Workflow')
        self.method.connect('notify::selected', self.invalidate)
        self.passes = spin('Maximum repair passes', 3, 0, 3)
        self.passes.connect('value-changed', self.invalidate)
        self.run_button = _button('Run checks', self.run)
        self.run_button.add_css_class('suggested-action')
        self.keep = Gtk.CheckButton(label='Keep existing scene')
        self.keep.set_tooltip_text('Add tracks without a new light cue to a 24 fps scene with whole four-second loops.')
        self.keep.connect('toggled', self.invalidate)
        self.panel.append(self.method)
        self.panel.append(self.keep)
        self.panel.append(row(label('Repairs', ['note']), self.passes, stretch(self.run_button)))

    def build_footer(self):
        self.spinner = Gtk.Spinner()
        self.status = stretch(label('', ['primary'], ellipsize=True))
        self.capture = Gtk.CheckButton(label='Start review after applying')
        if self.ed.review.capture is not None:
            self.capture.set_label('Included in active review')
            self.capture.set_sensitive(False)
        self.save = _button('Save run…', lambda: self.pick('run'))
        self.save.set_tooltip_text('Archive both proposals, diagnostics and automatic corrections as a new project')
        self.use = _button('Apply reviewed', self.apply)
        self.use.set_sensitive(False)
        bar = row(self.spinner, self.status, self.capture, self.save, self.use)
        bar.add_css_class('transport')
        self.shell.append(bar)

    def track(self, kind, key):
        return dict(id=key, kind=kind, box=self.box(), color=authoring.COLORS[kind][:],
                    count=16, opacity=.65, cycles=4)

    def initial(self):
        intent = 'Rain falls across the selected area.' if self.ed.scratch else self.source['motion'][:1000]
        return dict(schema=authoring.SCHEMA, size=self.size[:], intent=intent,
                    tracks=[self.track('rain', 'rain')], protect=[], cue=None)

    def box(self, part=None):
        w, h = self.size
        if part is not None:
            y = h*(2 if part == 'source' else 6)//10
            return [w*6//10, y, min(w-1, w*8//10 + 7), min(h-1, y+h//5 + 7)]
        return [w//8, h//8, min(w-1, 7*w//8), min(h-1, 7*h//8)]

    def load(self, brief):
        self.syncing = True
        self.brief = deepcopy(brief)
        self.intent.set_text(self.brief['intent'])
        self.syncing = False
        self.refresh(0)
        self.invalidate()

    def regions(self):
        for i, track in enumerate(self.brief['tracks']):
            yield 'tracks', i, track['box'], MATERIALS[track['kind']]
        for i, box in enumerate(self.brief['protect']):
            yield 'protect', i, box, 'Keep still'
        if self.brief['cue']:
            for key, text in [('source', 'Light source'), ('spill', 'Reflection')]:
                yield key, None, self.brief['cue'][key], text

    def refresh(self, active):
        self.syncing = True
        names = [f'{i+1}   ·   {word}' for i, (_, _, _, word) in enumerate(self.regions())]
        self.region.set_model(Gtk.StringList.new(names))
        self.region.set_selected(min(active, len(names)-1))
        self.syncing = False
        self.selected()

    def selected(self, *_):
        if self.syncing:
            return
        self.selection = self.region.get_selected()
        self.guides.set_active(True)
        self.canvas.queue_draw()
        key, index, box, _ = list(self.regions())[self.selection]
        self.remove.set_sensitive(key != 'tracks' or len(self.brief[key]) > 1)
        while child := self.form.get_first_child():
            self.form.remove(child)
        self.form.append(label('PIXEL BOUNDS', ['section']))
        for i, text in [(0, 'Top left'), (2, 'Bottom right')]:
            self.form.append(row(stretch(label(text, ['note'])),
                                 *[self.number(box, i+j, text+' '+('X', 'Y')[j], 0, self.size[j]-1)
                                   for j in (0, 1)]))
        if key == 'tracks':
            self.material(self.brief[key][index])
        elif key == 'protect':
            self.form.append(_note('Keep this part of the painting still, even when it overlaps a track.'))
        else:
            cue = self.brief['cue']
            self.form.append(label('LINKED LIGHTS   ·   ms', ['section']))
            self.colour(cue, 'delta', 'Light gain')
            for key, (text, low) in CUE_TIMES.items():
                self.form.append(row(stretch(label(text, ['note'])), self.number(cue, key, text, low, 3600000)))
            self.form.append(_note('Select Reflection in the region list to draw where the light reaches.'))

    def material(self, track):
        kind = name_it(Gtk.DropDown.new_from_strings(list(MATERIALS.values())), 'Material')
        kind.set_selected(list(MATERIALS).index(track['kind']))
        def change(w, _):
            choice = list(MATERIALS)[w.get_selected()]
            track.update(kind=choice, color=authoring.COLORS[choice][:])
            self.refresh(self.selection)
            self.invalidate()
        kind.connect('notify::selected', change)
        self.form.append(label('MATERIAL', ['section']))
        self.form.append(kind)
        entry = name_it(Gtk.Entry(text=track['id'], max_length=32), 'Track ID')
        entry.connect('changed', lambda w: self.update(track, 'id', w.get_text()))
        self.form.append(row(label('Layer ID', ['note']), stretch(entry)))
        for key, text, lo, hi in [('count', 'Count', 3, 64), ('cycles', 'Cycles', 1, 8),
                                  ('opacity', 'Opacity', .05, 1)]:
            if key != 'count' or track['kind'] != 'ripple':
                self.form.append(row(stretch(label(text, ['note'])),
                                     self.number(track, key, text, lo, hi, .01 if key == 'opacity' else 1)))
        self.colour(track, 'color', 'Highlight')

    def number(self, target, key, name, low, high, step=1):
        field = spin(name, target[key], low, high, step)
        if high > 9999:
            field.set_width_chars(7)
        field.connect('value-changed', lambda w: self.update(target, key,
                      w.get_value_as_int() if step == 1 else round(w.get_value(), 2)))
        return field

    def colour(self, target, key, name):
        picker = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False))
        ink = Gdk.RGBA()
        ink.parse(rgb(target[key]))
        picker.set_rgba(ink)
        name_it(picker, name)
        code = label(rgb(target[key]), ['numeric'])
        def changed(w, _):
            c = w.get_rgba()
            value = [round(v*255) for v in (c.red, c.green, c.blue)]
            self.update(target, key, value)
            code.set_text(rgb(value))
        picker.connect('notify::rgba', changed)
        self.form.append(row(stretch(label(name, ['note'])), code, picker))

    def add(self, key):
        if key == 'cue':
            if not self.brief[key]:
                cue = deepcopy(authoring.CUE)
                self.brief[key] = dict(cue, source=self.box('source'), spill=self.box('spill'))
            active = len(list(self.regions()))-2
        else:
            if len(self.brief[key]) >= (8 if key == 'tracks' else 16):
                self.error(ValueError('Remove a region before adding another.'))
                return
            active = len(self.brief['tracks'])
            if key == 'tracks':
                used = {track['id'] for track in self.brief[key]}
                name = next(f'track-{i}' for i in range(1, 10) if f'track-{i}' not in used)
                self.brief[key].append(self.track('bubbles', name))
            else:
                active += len(self.brief[key])
                self.brief[key].append(self.box())
        self.refresh(active)
        self.invalidate()

    def delete(self):
        key, index, _, _ = list(self.regions())[self.selection]
        if index is None:
            self.brief['cue'] = None
        else:
            self.brief[key].pop(index)
        self.refresh(0)
        self.invalidate()

    def redraw(self, bounds):
        boxes = list(self.regions())
        boxes[self.selection][2][:] = bounds
        self.selected()
        self.invalidate()

    def intent_changed(self, w):
        if not self.syncing:
            self.update(self.brief, 'intent', w.get_text())

    def update(self, target, key, value):
        target[key] = value
        self.canvas.queue_draw()
        self.guides.set_active(True)
        self.invalidate()

    def hover(self, x, y):
        self.coords.set_text('' if x is None else f'{x}, {y}')

    def info(self, title, text, failure=False):
        self.status.set_text(title)
        self.status.set_tooltip_text(title)
        self.message.set_text(text)
        self.message.get_parent().get_vadjustment().set_value(0)
        if failure:
            self.message.add_css_class('problem')
        else:
            self.message.remove_css_class('problem')

    def invalidate(self, *_):
        self.result = self.scores = self.saved_run = self.combined = None
        self.use.set_sensitive(False)
        self.save.set_sensitive(False)
        self.version.set_sensitive(False)
        self.version.set_selected(0)
        method = list(METHODS)[self.method.get_selected()]
        compatible = (self.source['fps'] == 24 and not self.source['frames'] % 96
                      and not self.brief['cue'] and method != 'current')
        self.keep.set_sensitive(compatible)
        if not compatible and self.keep.get_active():
            self.keep.set_active(False)
            return
        self.capture.set_sensitive(not self.keep.get_active() and self.ed.review.capture is None)
        note = {'layout': 'Each motion region becomes one layer.',
                'current': 'Checks this drawing against matching layer IDs and a 96-frame loop at 24 fps.',
                'direct': 'Save a model request and supply the plate separately. Import the response as JSON.',
                'reference': 'Choose a folder of 96 registered PNG frames from one quiet loop at 24 fps.'}[method]
        if self.keep.get_active():
            note += ' Check new tracks alone, then preview them with your existing layers and history.'
        else:
            note += ' Applying replaces the complete score and history in one undoable edit.'
        self.info('Only Apply changes the drawing', note)

    def task(self, operation, done, description):
        if self.busy or self.closed:
            return
        self.spinner.start()
        previous = self.status.get_text()
        self.status.set_text(description)
        self.busy = True
        self.play.set_active(False)
        self.shell.set_sensitive(False)
        def finish(result=None, error=None):
            if self.closed:
                return
            self.busy = False
            self.spinner.stop()
            self.status.set_text(previous)
            self.shell.set_sensitive(True)
            if error is not None:
                self.error(error)
            else:
                done(result)
        run_async(operation, finish, lambda e: finish(error=e), self.ed.worker)

    def error(self, exc):
        if self.result:
            self.notice('Needs attention · ' + error_text(exc))
        else:
            self.info('Needs attention', error_text(exc), failure=True)

    def notice(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False, timeout=5))

    def pick(self, key):
        folder = key in ('reference', 'run')
        save = key in ('save', 'request', 'plate')
        caption = {'plate': 'Save registered painting as a new PNG', 'open': 'Load an authoring brief',
                   'save': 'Save brief as a new JSON file', 'run': 'Choose a parent folder for a new project',
                   'request': 'Save model request as a new JSON file', 'direct': 'Open a proposal',
                   'reference': 'Choose a folder of registered PNG frames'}
        dialog = Gtk.FileDialog(title=caption[key])
        if save:
            suffix = {'plate': '.png', 'save': '-brief.json', 'request': '-request.json'}
            dialog.set_initial_name(self.source['id'] + suffix[key])
        def picked(widget, result):
            try:
                file = finish(result)
            except GLib.Error:
                return
            if not self.closed and file:
                if not file.get_path():
                    self.error(ValueError('Choose a local file or folder.'))
                else:
                    self.file(key, Path(file.get_path()))
        if folder:
            finish, start = dialog.select_folder_finish, dialog.select_folder
        elif save:
            finish, start = dialog.save_finish, dialog.save
        else:
            finish, start = dialog.open_finish, dialog.open
        start(self, None, picked)

    def file(self, key, path):
        if key == 'open':
            self.task(lambda: authoring.read_brief(path, self.size), self.load, 'Opening brief…')
        elif key in ('direct', 'reference'):
            self.run(path)
        elif key == 'run':
            import author_projects
            directory, result = self.ed.directory, self.result
            def archive():
                return author_projects.save_study(path, directory, self.source, self.world, self.engine, result)
            def saved(folder):
                self.saved_run = folder
                self.notice('Saved project in ' + str(folder))
            self.task(archive, saved, 'Archiving this run…')
        else:
            brief = deepcopy(self.brief)
            def write():
                if key == 'plate':
                    with TemporaryDirectory(dir=path.parent) as temp:
                        stage = Path(temp) / 'plate.png'
                        image = Image.fromarray(self.engine.indices)
                        image.putpalette(self.engine.palette.astype('uint8').tobytes())
                        image.save(stage)
                        stage.chmod(0o600)
                        path.hardlink_to(stage)
                    return
                valid = authoring.validate(brief, self.size)
                if key == 'save':
                    authoring.save_brief(path, valid)
                else:
                    authoring.request(path, self.engine, valid)
            note = 'The request includes the brief. Supply the saved plate separately. ' if key == 'request' else ''
            self.task(write, lambda _: self.notice(note + 'Saved ' + str(path)), 'Writing…')

    def run(self, path=None):
        method = list(METHODS)[self.method.get_selected()]
        if method in ('reference', 'direct') and not path:
            self.pick(method)
            return
        self.invalidate()
        brief, passes = deepcopy(self.brief), self.passes.get_value_as_int()
        combine = self.keep.get_active()
        options = dict(method=method, max_passes=passes, reference=path if method == 'reference' else None,
                       proposal=path if method == 'direct' else None)
        def build():
            result = authoring.run(self.source, self.world, self.engine, brief, **options)
            pairs = [(self.source, self.world), result.first, result.final]
            combined = problem = None
            if combine:
                try:
                    combined = authoring.insert_tracks(self.source, self.world, result, self.engine)
                    pairs.append(combined)
                except ValueError as exc:
                    problem = str(exc)
            scores = [authoring.compile_scene(*pair, self.engine) for pair in pairs]
            return result, scores, combined, problem
        self.task(build, self.ready, 'Rendering and checking the loop…')

    def ready(self, value):
        self.result, self.scores, self.combined, problem = value
        report = self.result.report
        failures = list(dict.fromkeys(report['final']['failures'] + report['audit']['failures']))
        verdict = 'Audit passed' if report['passed'] else 'Needs manual review'
        count = len(self.result.revisions)
        summary = (f"{verdict}   ·   {count} of {len(report['attempts'])} repairs kept"
                   if report['attempts'] else verdict)
        lines = ['First proposal passed.' if report['first']['passed'] else
                 'First proposal · ' + ' · '.join(report['first']['failures'])]
        lines.extend(action for _, _, action in self.result.revisions)
        if failures:
            lines.insert(0, 'Unresolved · ' + ' · '.join(failures))
        metrics = report['audit']['metrics']
        if metrics:
            lines.append(f"{metrics['ticks']} frames   ·   {len(metrics['tracks'])} tracks"
                         f"   ·   {metrics['protected_pixels']:,} protected pixels touched")
        if problem:
            summary = 'Cannot combine'
            lines.insert(0, problem)
        if self.keep.get_active():
            lines.append('Checks and Save run cover the new tracks alone. Inspect the combined scene before applying.')
        else:
            lines.append('Apply replaces all layers and history. Undo restores the previous drawing.')
        self.info(summary, '\n'.join(lines), bool(problem) or not report['passed'])
        self.guides.set_active(False)
        self.version.set_sensitive(True)
        self.save.set_sensitive(True)
        self.syncing = True
        self.version.set_model(Gtk.StringList.new(VERSIONS[:len(self.scores)]))
        self.version.set_selected(len(self.scores)-1)
        self.syncing = False
        self.show_score()
        caption = 'Apply reviewed' if report['passed'] else 'Apply draft'
        self.use.set_label('Apply combined' if self.keep.get_active() else caption)
        if report['passed'] and not problem:
            self.use.add_css_class('suggested-action')
        else:
            self.use.remove_css_class('suggested-action')
        self.play.set_active(self.ed.prefer_motion)

    def show_score(self, *_):
        if self.syncing:
            return
        index = self.version.get_selected()
        chosen = self.combined if self.keep.get_active() else self.result
        self.use.set_sensitive(chosen is not None and index == (3 if self.keep.get_active() else 2))
        if self.scores:
            score = self.scores[index]
            source = self.combined[0] if index == 3 else (self.source, self.result.first[0], self.result.final[0])[index]
        else:
            # Preview compiles unsaved edits on its own worker until checks have run.
            score = self.engine
            source = self.source
        history = score.world if index else self.ed.world.world
        fps = source['fps']
        keep = getattr(self, 'fps', fps)
        target = self.preview.position*fps//keep
        self.syncing = True
        self.fps = fps
        self.preview.set_scene(score, source if self.scores else self.doc.base)
        self.showing = source, history
        old = self.branch_key() if hasattr(self, 'keys') else None
        self.keys = list(history.branches) if history else []
        self.branch.set_model(Gtk.StringList.new(list(history.branches.values()) if history else []))
        if history:
            self.branch.set_selected(self.keys.index(old if old in self.keys else history.default_branch))
        self.branch.set_visible(bool(history))
        self.peak.set_visible(bool(index and history and self.brief['cue']))
        frames = world_ticks(history, fps) if history else source['frames']
        self.seek.set_range(0, max(1, frames-1))
        self.syncing = False
        self.branch_changed()
        self.preview.seek(target)

    def branch_key(self):
        return self.keys[self.branch.get_selected()] if self.keys else None

    def branch_changed(self, *_):
        if not self.syncing:
            source, history = self.showing
            self.preview.update(source, world=dict(branch=self.branch_key()) if history else None,
                                history=history, timeline=history)

    def frame(self, texture, tick, _mask):
        self.canvas.set_frame(texture)
        self.syncing = True
        self.seek.set_value(tick)
        self.syncing = False
        self.clock.set_text(f'{tick/self.fps:.2f} s')

    def playing(self, enabled):
        self.play.set_label('Pause' if enabled else 'Play')
        self.preview.play(enabled)

    def scrub(self, widget):
        if not self.syncing:
            self.play.set_active(False)
            self.preview.seek(round(widget.get_value()))

    def jump(self):
        cue = self.brief['cue']
        peak = cue['at_ms'] + cue['lag_ms'] + cue['rise_ms']
        self.play.set_active(False)
        self.preview.seek((peak*self.fps+999)//1000)

    def apply(self):
        ed, result = self.ed, self.result
        if result is None or self.busy or not self.use.get_sensitive() or self.closed:
            return
        if (ed.closed or ed.doc is not self.doc or ed.doc.source is not self.source or
                ed.doc.world is not self.world or ed.review.full):
            self.error(ValueError('The drawing changed. Close this window and start again.'))
            return
        method = list(METHODS)[self.method.get_selected()]
        action = 'Apply reviewed ' if result.report['passed'] else 'Apply draft '
        if self.combined:
            action = 'Add tracks from '
        ed.studio.buttons['layer'].set_active(True)
        if not ed.studio.restore(*(self.combined or result.final), action + method + ' proposal'):
            return
        ed.guides.set_active(False)
        ed.doc.hidden.clear()
        if self.combined:
            ed.doc.select(result.final[0]['layers'][0]['id'])
        ed.preview.set_scene(self.scores[-1], ed.doc.source)
        ed.rebuild()
        if ed.doc.world:
            ed.world.mode.set_active(True)
            if self.branch_key() in ed.world.keys:
                ed.world.history.set_selected(ed.world.keys.index(self.branch_key()))
        if not self.combined and self.capture.get_active() and ed.review.capture is None:
            ed.review.start(method, result.brief['intent'])
        self.running = False
        ed.scrub(self.preview.position)
        self.close()

    def closing(self, *_):
        if not self.closed:
            self.closed = True
            self.preview.close()
            if not self.ed.closed:
                self.ed.author_brief = self.brief
                self.ed.author_window = None
                self.ed.play(self.running)
        return False
