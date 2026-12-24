"""Listening Room's visual scene editor. The player never receives an editing command."""
from pathlib import Path
import tempfile

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

import pixel_catalogue
import pixel_documents
from pixel_edit import Document, KINDS
from next_async import error_text, pool, run_async
from next_pixel_canvas import Canvas
from next_pixel_controls import Inspector, Ruler, rgb, row, spin, stack, stretch, title
from next_pixel_preview import Preview
from next_pixel_world import WorldControls
from next_pixel_studio import Studio
from next_pixel_review import Review
from next_widgets import icon_button, install_css, label, menu_item, name_it

CSS = '''
.scene-editor, .scene-editor .stage { background: #0c1015; color: #e8edef; }
.scene-editor .editor-bar, .scene-editor .panel, .scene-editor .transport { background: #181d23; }
.scene-editor .editor-bar { border-bottom: 1px solid #30363c; padding: 8px 10px 8px 14px; }
.scene-editor .editor-bar .brand { font-size: 15px; font-weight: 700; }
.scene-editor .editor-bar .brand-icon { color: #78e2ca; margin-right: 2px; }
.scene-editor .editor-bar .save, .scene-editor .play, .scene-editor button.suggested-action { color: #0a2825; background: #76ddc4; font-weight: 700; }
.scene-editor .editor-bar .save:hover, .scene-editor .play:hover, .scene-editor button.suggested-action:hover { background: #a0efde; }
.scene-editor .editor-bar .chooser > button { font-weight: 600; }
.scene-editor .section { font-size: 10px; font-weight: 750; letter-spacing: 1.15px; color: #a1b0ba; }
.scene-editor .muted, .scene-editor .note { color: #a8b5bf; }
.scene-editor .note { font-size: 12px; line-height: 1.25; }
.scene-editor .numeric { font-size: 12px; font-family: monospace; color: #bad1d7; }
.scene-editor .primary { font-weight: 600; font-size: 13px; }
.scene-editor .layer-heading { font-size: 19px; font-weight: 650; }
.scene-editor .inspector .section:not(:first-child) { margin-top: 8px; border-top: 1px solid #32383e; padding-top: 16px; }
.scene-editor .inspector spinbutton { font-size: 12px; min-height: 28px; }
.scene-editor .inspector spinbutton button { min-width: 20px; padding: 0 3px; }
.scene-editor .inspector scale { padding: 6px 8px; }
.scene-editor .inspector scale highlight { background: #70dbc5; }
.scene-editor .inspector .graph { background: #10161a; border-radius: 6px; }
.scene-editor .rail { border-right: 1px solid #303841; }
.scene-editor .properties { border-left: 1px solid #303841; }
.scene-editor .layers, .scene-editor .layers > row { background: transparent; padding: 0; }
.scene-editor .layers > row { margin: 1px 6px; border-radius: 7px; color: #d3dade; }
.scene-editor .layers > row:hover { background: #242d34; }
.scene-editor .layers > row:selected { background: #21443f; color: #adf9e3; }
.scene-editor .layers .layer-name { font-size: 13px; font-weight: 500; }
.scene-editor .layers .dim { color: #839099; }
.scene-editor .layers button { padding: 2px; min-width: 24px; min-height: 24px; }
.scene-editor .layers .k-cycle { color: #ffb473; }
.scene-editor .layers .k-ripple { color: #75bff2; }
.scene-editor .layers .k-light { color: #ffda87; }
.scene-editor .layers .k-snow { color: #c0c5f6; }
.scene-editor .bar { background: #191f25; padding: 7px 10px; }
.scene-editor .bar button { padding: 4px 8px; min-height: 24px; min-width: 19px; font-size: 12px; }
.scene-editor .bar button:checked { background: #284842; color: #97efd6; }
.scene-editor .rail-head { padding: 8px 10px 8px 15px; }
.scene-editor .transport { border-top: 1px solid #303841; padding: 10px 16px 8px; }
.scene-editor .transport scale highlight { background: #70dbc5; }
.scene-editor .clock { font-family: monospace; font-weight: 600; font-size: 15px; color: #a3eddb; }
.scene-editor .status { padding: 6px 12px; background: #12171d; font-size: 11px; }
.scene-editor .problem { color: #ffccae; background: #50291e; padding: 8px; }
.scene-editor .v-rule { margin: 5px 2px; background: #384049; }
.scene-editor .tools { background: #151a20; }
.scene-editor .file-label { font-weight: 600; font-size: 13px; }
.scene-editor .sample { color: #bad1d7; font: 11px monospace; }
'''

ICONS = {'cycle': 'media-playlist-repeat-symbolic', 'snow': 'weather-snow-symbolic',
         'ripple': 'weather-showers-symbolic', 'light': 'weather-clear-symbolic'}

TOOLS = {'edit': 'Edit', 'pan': 'Pan', 'area': 'Area', 'exclude': 'Cut out', 'strokes': 'Stroke', 'path': 'Path'}
HINTS = {'edit': 'Drag a point to move it. Scroll to zoom.', 'pan': 'Drag to pan. Scroll to zoom.',
         'area': 'Click around an area. Double-click to finish.',
         'exclude': 'Trace a hole. Double-click to finish.',
         'strokes': 'Draw up or down. Double-click to finish.',
         'path': 'Trace the replacement path. Double-click to finish.'}


def rule():
    return Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, css_classes=['v-rule'])


def flat(icon, text, callback):
    return icon_button(icon, text, callback, ['flat'])


def button(text, callback):
    widget = Gtk.Button(label=text)
    widget.connect('clicked', lambda *_: callback())
    return widget


def toggle(text, tip, active, callback):
    widget = Gtk.ToggleButton(label=text, active=active, css_classes=['flat'])
    widget.set_tooltip_text(tip)
    widget.connect('toggled', lambda w: callback(w.get_active()))
    return widget


class SceneEditor(Adw.Window):
    def __init__(self, parent):
        super().__init__(application=parent.get_application(), transient_for=parent, title='Scene editor',
                         default_width=1360, default_height=844)
        install_css(self.get_display(), CSS, 2)
        self.add_css_class('scene-editor')
        self.parent_window = parent
        self.doc = self.directory = self.engine = self.scratch = None
        self.closed = self.busy = self.updating = False
        self.render_timer = self.last_update = 0
        self.problem_text = ''
        self.worker = pool('scene-files')
        self.preview = Preview(self.frame_ready, self.problem)
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.shell = stack(0)
        self.toasts.set_child(self.shell)
        self.canvas = Canvas(self.edited, self.point_selected, self.hover, self.zoomed)
        self.inspector = Inspector(self)
        self.review = Review(self)
        self.build_header()
        self.build_layers()
        self.build_stage()
        self.build_inspector()
        self.workspace = row(self.rail, self.stage, self.properties, gap=0)
        self.shell.append(self.workspace)
        self.connect('close-request', self.close_requested)
        self.connect('map', self._mapped)
        self.connect('unmap', lambda *_: self.preview.set_visible(False))
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.key)
        self.add_controller(keys)
        self.scenes = pixel_catalogue.presets()
        active = (parent.snapshot or {}).get('active') or {}
        preset = pixel_catalogue.for_picture(active.get('picture'))
        initial = preset or next((p for p in self.scenes if p['id'] == 'pixel-talvisatama'), None)
        if initial is None and self.scenes:
            initial = self.scenes[0]
        self.prefer_motion = (parent.system_animations and not
                              ((parent.snapshot or {}).get('settings') or {}).get('reduced_motion'))
        self.refresh_choices()
        if initial:
            self.open_directory(Path(initial['url']).parent)
        else:
            self.sensitive(False)

    def build_header(self):
        self.open_popover = Gtk.Popover()
        self.choose = Gtk.MenuButton(popover=self.open_popover, css_classes=['chooser'])
        self.file_label = label('Open a scene', ['file-label'], ellipsize=True)
        self.file_label.set_max_width_chars(23)
        self.choose.set_child(row(self.file_label, Gtk.Image(icon_name='pan-down-symbolic')))
        name_it(self.choose, 'Open scene', 'Switch scenes, open a folder or start from an indexed PNG')
        self.undo_button = flat('edit-undo-symbolic', 'Undo  ·  Ctrl+Z', self.undo)
        self.redo_button = flat('edit-redo-symbolic', 'Redo  ·  Ctrl+Shift+Z', self.redo)
        self.save_button = button('Save copy…', self.save_dialog)
        self.save_button.add_css_class('save')
        self.author_button = button('Author…', self.author)
        self.author_button.set_tooltip_text('Draw motion regions, check a proposal or repair the current score')
        self.author_brief = self.author_window = None
        self.export_button = button('Export…', lambda: self.choose_file('export'))
        self.export_button.set_tooltip_text('Write a portable scene pack to a folder')
        self.metadata_button = flat('document-properties-symbolic', 'Scene details', self.metadata)
        self.header_status = label('', ['note'], ellipsize=True)
        bar = row(Gtk.Image(icon_name='document-edit-symbolic', css_classes=['brand-icon']),
                  label('Scene editor', ['brand']), rule(), self.choose, self.metadata_button,
                  stretch(self.header_status), self.undo_button, self.redo_button, rule(),
                  self.author_button, self.review.button, self.export_button,
                  self.save_button, Gtk.WindowControls(side=Gtk.PackType.END), gap=7)
        bar.add_css_class('editor-bar')
        self.shell.append(Gtk.WindowHandle(child=bar))

    def build_layers(self):
        self.rail = stack(0)
        self.rail.set_hexpand(False)
        self.rail.set_size_request(200, -1)
        self.rail.add_css_class('panel')
        self.rail.add_css_class('rail')
        self.layer_count = label('LAYERS', ['section'])
        pop = Gtk.Popover()
        choices = stack(2, 6)
        for key, word in KINDS.items():
            choices.append(menu_item(word, lambda k=key: self.action(lambda: self.doc.add(k, self.canvas.center_pixel())), pop))
        pop.set_child(choices)
        add = name_it(Gtk.MenuButton(icon_name='list-add-symbolic', popover=pop, css_classes=['flat']), 'Add layer')
        head = row(stretch(self.layer_count), add)
        head.add_css_class('rail-head')
        self.rail.append(head)
        self.layers = Gtk.ListBox(css_classes=['layers'], selection_mode=Gtk.SelectionMode.SINGLE)
        self.layers.connect('row-selected', self.layer_selected)
        self.rail.append(Gtk.ScrolledWindow(child=self.layers, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.copy_layer = flat('edit-copy-symbolic', 'Duplicate layer', lambda: self.action(self.doc.duplicate))
        self.delete_layer = flat('edit-delete-symbolic', 'Delete layer', lambda: self.action(self.doc.delete))
        self.up_layer = flat('go-up-symbolic', 'Move layer up', lambda: self.action(lambda: self.doc.move(-1)))
        self.down_layer = flat('go-down-symbolic', 'Move layer down', lambda: self.action(lambda: self.doc.move(1)))
        bar = row(self.up_layer, self.down_layer, stretch(Gtk.Box()), self.copy_layer, self.delete_layer, gap=2)
        bar.add_css_class('bar')
        self.rail.append(bar)

    def build_stage(self):
        self.stage = stack(0)
        self.stage.add_css_class('stage')
        self.tools = {}
        tool_row = row(gap=1)
        for mode, word in TOOLS.items():
            w = Gtk.ToggleButton(label=word, css_classes=['flat'])
            w.set_tooltip_text(HINTS[mode])
            if self.tools:
                w.set_group(self.tools['edit'])
            w.connect('toggled', self.tool_changed, mode)
            self.tools[mode] = w
            tool_row.append(w)
        self.done = button('Finish', self.finish)
        self.cancel_drawing = flat('edit-clear-symbolic', 'Cancel shape  ·  Esc', self.cancel_shape)
        self.guides = toggle('Guides', 'Show editable outlines and points', True, self.canvas.set_guides)
        self.mask = toggle('Mask', 'Tint every selected pixel', False, lambda *_: self.request_preview(True))
        self.original = toggle('Original', 'Compare with the opened scene at the same tick', False, self.compare)
        self.fit_button = button('Fit', self.canvas.fit)
        self.fit_button.set_tooltip_text('Fit the full painting in view')
        self.fit_button.add_css_class('flat')
        self.zoom_label = label('100%', ['numeric'], xalign=.5)
        self.zoom_label.set_width_chars(5)
        toolbar = row(tool_row, self.done, self.cancel_drawing, stretch(Gtk.Box()), self.guides, self.mask, rule(),
                      flat('zoom-out-symbolic', 'Zoom out', lambda: self.canvas.zoom_by(.8)), self.zoom_label,
                      flat('zoom-in-symbolic', 'Zoom in', lambda: self.canvas.zoom_by(1.25)), self.fit_button, gap=3)
        toolbar.add_css_class('bar')
        self.stage.append(toolbar)
        self.stage.append(self.review.bar)
        self.error_label = label('', ['problem'], wrap=True)
        self.error_label.set_visible(False)
        self.stage.append(self.error_label)
        self.stage.append(self.canvas)
        self.hint, self.sample = label('', ['note'], ellipsize=True), label('', ['sample'])
        self.sample.set_width_chars(22)
        status = row(stretch(self.hint), self.sample)
        status.add_css_class('status')
        self.stage.append(status)
        self.play_button = icon_button('media-playback-start-symbolic', 'Play preview', self.toggle_play, ['circular', 'play'])
        self.clock = label('', ['clock'])
        self.length = label('', ['muted', 'numeric'])
        self.ruler = Ruler(self.scrub)
        self.world = WorldControls(self.scrub, self.transport, self.ruler)
        self.step_back = flat('media-skip-backward-symbolic', 'Previous frame', lambda: self.step(-1))
        self.step_next = flat('media-skip-forward-symbolic', 'Next frame', lambda: self.step(1))
        self.frame_label = label('', ['numeric'], ellipsize=True)
        self.frame_label.set_max_width_chars(18)
        controls = row(self.step_back, self.play_button, self.step_next, self.clock, self.length,
                       self.world.modes, stretch(Gtk.Box()), self.frame_label, rule(), self.original, gap=5)
        controls.add_css_class('bar')
        band = stack(6)
        band.add_css_class('transport')
        band.append(controls)
        band.append(self.ruler)
        band.append(self.world.panel)
        self.stage.append(band)

    def build_inspector(self):
        self.properties = stack(0)
        self.properties.set_hexpand(False)
        self.properties.add_css_class('panel')
        self.properties.add_css_class('properties')
        self.studio = Studio(self)
        self.properties.append(self.studio.tabs)
        self.properties.append(self.inspector)
        self.properties.append(self.studio.scroll)
        self.dimensions = label('', ['numeric'], xalign=.5)
        self.dimensions.add_css_class('bar')
        self.properties.append(self.dimensions)

    def refresh_choices(self):
        box = stack(2, 6)
        items = stack(1)
        self.choices = {}
        for preset in self.scenes:
            directory = Path(preset['url']).parent
            choose = menu_item(preset['name'], lambda p=directory: self.open_directory(p), self.open_popover)
            choose.get_child().set_ellipsize(3)
            choose.get_child().set_max_width_chars(29)
            self.choices[directory.name] = choose
            items.append(choose)
        box.append(Gtk.ScrolledWindow(child=items, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                     propagate_natural_height=True, max_content_height=300))
        box.append(Gtk.Separator())
        for mode, name in [('open', 'Open scene folder…'), ('new', 'New from PNG or JPEG…')]:
            box.append(menu_item(name, lambda m=mode: self.choose_file(m), self.open_popover))
        self.open_popover.set_child(box)

    def sensitive(self, busy):
        self.busy = busy
        self.choose.set_sensitive(not busy)
        self.author_button.set_sensitive(bool(self.doc and not busy and not self.review.full
                                              and not self.original.get_active()))
        for widget in (self.workspace, self.export_button, self.save_button, self.metadata_button, self.review.button):
            widget.set_sensitive(not busy and self.doc is not None)
        if self.review.full:
            self.workspace.set_sensitive(False)
            self.metadata_button.set_sensitive(False)
        self.history_state()

    def history_state(self):
        active = self.doc and not self.busy and not self.review.full
        self.undo_button.set_sensitive(bool(active and self.doc.undo_stack))
        self.redo_button.set_sensitive(bool(active and self.doc.redo_stack))
        if self.doc:
            self.file_label.set_text(self.doc.source['title'])
            self.header_status.set_text('Unsaved changes' if self.doc.dirty or self.scratch else '')

    def job(self, work, done, message):
        self.sensitive(True)
        self.header_status.set_text(message)
        def finished(value):
            if not self.closed:
                self.sensitive(False)
                done(value)
        def failed(error):
            if not self.closed:
                self.sensitive(False)
                self.header_status.set_text('')
                self.history_state()
                self.toast(error_text(error))
        run_async(work, finished, failed, self.worker)

    def toast(self, text):
        self.notice = Adw.Toast(title=text, timeout=3, use_markup=False)
        self.toasts.add_toast(self.notice)

    def open_directory(self, directory):
        def start():
            self.job(lambda: pixel_documents.open_scene(directory),
                     lambda result: self.install(directory, result), 'Opening…')
        self.guard(start)

    def install(self, directory, result, scratch=None, keep_view=False):
        source, engine = result
        if getattr(self, 'notice', None):
            self.notice.dismiss()
            self.notice = None
        previously = self.doc.active if self.doc and keep_view else None
        tick = self.preview.position if keep_view else 0
        playing = self.preview.playing if self.doc else self.prefer_motion
        if self.scratch:
            self.scratch.cleanup()
        self.scratch, self.directory = scratch, Path(directory)
        world = engine.world
        self.doc, self.engine = Document(source, world.spec if world else None, on_edit=self.review.edited), engine
        self.problem('')
        self.canvas.set_layer(None)
        if not keep_view:
            self.canvas.set_frame(None)
        self.preview.set_scene(engine, source)
        self.updating = True
        self.world.install(world, engine.fps, keep_view)
        if not keep_view:
            self.author_brief = None
            self.studio.reset()
        else:
            self.studio.node = None
            self.studio.refresh()
        self.mask.set_active(False)
        self.original.set_active(False)
        self.updating = False
        self.guides.set_active(True)
        self.compare(False, update=False)
        layers = source['layers']
        initial = next((l for l in layers if l['id'] == previously), None)
        initial = initial or next((l for l in layers if 'strokes' in l), None)
        initial = initial or next((l for l in layers if l['kind'] == 'light'), layers[0])
        self.doc.select(initial['id'])
        self.rebuild()
        self.preview.seek(tick)
        self.play(playing)
        self.sensitive(False)

    def choose_file(self, mode):
        def picked(dialog, result):
            try:
                file = dialog.open_finish(result) if mode == 'new' else dialog.select_folder_finish(result)
            except GLib.Error:
                return
            if self.closed or not file:
                return
            if not file.get_path():
                self.toast('Choose a local file or folder.')
                return
            path = Path(file.get_path())
            if mode == 'open':
                self.open_directory(path)
            elif mode == 'new':
                self.guard(lambda: self.new_from_plate(path))
            else:
                self.save_dialog(path)
        prompt = {'new': 'Choose an opaque PNG or JPEG', 'open': 'Choose a pixel scene folder',
                  'export': 'Choose a folder for the new scene pack'}
        dialog = Gtk.FileDialog(title=prompt[mode])
        if mode == 'new':
            images = Gtk.FileFilter(name='PNG or JPEG')
            images.add_mime_type('image/png')
            images.add_mime_type('image/jpeg')
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(images)
            dialog.set_filters(filters)
            dialog.set_default_filter(images)
            dialog.open(self, None, picked)
        else:
            dialog.select_folder(self, None, picked)

    def author(self):
        if self.busy or not self.doc or self.review.full or self.original.get_active() or not self.studio.can_leave():
            return
        from next_pixel_author import AuthorWindow
        self.author_window = AuthorWindow(self)
        self.author_window.present()

    def new_from_plate(self, path):
        import authoring
        scratch = tempfile.TemporaryDirectory()
        directory = Path(scratch.name) / 'new-painting'
        self.job(lambda: authoring.new(directory, path, path.stem, 'A new painting.'),
                 lambda result: self.install(directory, result, scratch), 'Preparing…')

    def save_dialog(self, parent=None, then=None):
        if not self.doc or self.busy or self.studio.form_pending():
            return
        if self.review.capture is not None:
            self.review.dialog(lambda: self.save_dialog(parent, then))
            return
        heading = 'Export scene pack' if parent else 'Save a personal scene'
        body = ('Create a portable folder with the painting and editable source.' if parent else
                'This copy will appear in Mix → Scene. Your original stays intact.')
        if self.doc.hidden:
            body += ' Hidden layers are included.'
        if self.world.active:
            body += ' The saved copy keeps the authored branch and axis defaults.'
        if self.canvas.draft:
            self.toast('Finish or cancel the shape before saving.')
            return
        dialog = Adw.AlertDialog(heading=heading, body=body)
        self.save_entry = Gtk.Entry(text=self.doc.source['title'] + (' copy' if not self.scratch else ''),
                                    activates_default=True)
        dialog.set_extra_child(self.save_entry)
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('save', 'Export' if parent else 'Save copy')
        dialog.set_default_response('save')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        def response(d, answer):
            if answer == 'save':
                self.save(self.save_entry.get_text().strip(), parent, then)
        dialog.connect('response', response)
        dialog.present(self)
        self.save_entry.select_region(0, -1)

    def save(self, name, parent=None, then=None):
        directory, source, world = self.directory, self.doc.source, self.doc.world
        def write():
            if parent:
                target = pixel_documents.export_copy(directory, source, name, parent, world=world)
            else:
                target = pixel_documents.save_copy(directory, source, name, world=world)
            return target, pixel_documents.open_scene(target), pixel_catalogue.presets()
        def saved(output):
            target, result, self.scenes = output
            self.refresh_choices()
            if not parent and not self.parent_window.closed:
                self.parent_window.load_static()
            self.install(target, result, keep_view=True)
            self.toast(f'Exported to {target}' if parent else f'Saved {result[0]["title"]} to Scenes')
            if then:
                then()
        self.job(write, saved, 'Saving…')

    def rebuild(self):
        self.updating = True
        self.layers.remove_all()
        self.visibility = {}
        layers = self.doc.source['layers']
        self.layer_count.set_text(f'LAYERS   {len(layers)}')
        for layer in layers:
            kind, key = layer['kind'], layer['id']
            hidden = key in self.doc.hidden
            eye = flat('view-conceal-symbolic' if hidden else 'view-reveal-symbolic',
                       ('Show ' if hidden else 'Hide ') + title(key), lambda k=key: self.mute(k))
            self.visibility[key] = eye
            name = label(title(key), ['layer-name'], ellipsize=True)
            if hidden:
                name.add_css_class('dim')
            line = row(Gtk.Image(icon_name=ICONS[kind], css_classes=['k-' + kind]), stretch(name), eye, gap=7)
            line.set_margin_start(10)
            line.set_margin_end(4)
            line.set_margin_top(5)
            line.set_margin_bottom(5)
            item = Gtk.ListBoxRow(child=line, tooltip_text=KINDS[kind] + ' · ' + key)
            self.layers.append(item)
        self.layers.select_row(self.layers.get_row_at_index(self.doc.index))
        self.updating = False
        self.select_layer(self.doc.active, self.doc.selection)

    def layer_selected(self, box, chosen):
        if not self.updating and chosen:
            if not self.studio.can_leave():
                self.updating = True
                box.select_row(box.get_row_at_index(self.doc.index))
                self.updating = False
                return
            self.studio.buttons['layer'].set_active(True)
            self.select_layer(self.doc.source['layers'][chosen.get_index()]['id'])

    def select_layer(self, key, selection=None):
        self.doc.select(key, selection)
        layer = self.doc.layer
        last = len(self.doc.source['layers']) - 1
        self.up_layer.set_sensitive(self.doc.index > 0)
        self.down_layer.set_sensitive(self.doc.index < last)
        self.delete_layer.set_sensitive(last > 0)
        self.copy_layer.set_sensitive(last < 31)
        self.tools['edit'].set_active(True)
        self.changed(inspect=True, force=True)
        self.inspector.get_vadjustment().set_value(0)

    def mute(self, key):
        if self.unfinished():
            return
        self.doc.hidden.symmetric_difference_update([key])
        self.rebuild()

    def changed(self, inspect=False, force=False):
        self.dimensions.set_text('%d × %d   ·   %d fps' % (*self.doc.source['size'], self.doc.source['fps']))
        self.studio.set_canvas()
        if inspect:
            self.inspector.show_layer()
        self.history_state()
        self.ruler.update(self.doc.source, self.doc.layer)
        self.request_preview(force)

    def action(self, operation):
        if self.busy or not self.doc or self.original.get_active() or not self.studio.can_leave():
            return
        try:
            operation()
            self.studio.sync()
        except ValueError as exc:
            self.toast(str(exc))
            return
        self.rebuild()

    def undo(self):
        if self.doc:
            self.action(self.doc.undo)

    def redo(self):
        if self.doc:
            self.action(self.doc.redo)

    def remove_point(self, whole=False):
        self.action(lambda: self.doc.delete_point(whole))

    def form(self, heading, fields, accept):
        dialog = Adw.AlertDialog(heading=heading)
        body = stack()
        for key, widget in fields.items():
            body.append(label(key, ['note']))
            body.append(name_it(widget, key))
        dialog.set_extra_child(body)
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('apply', 'Apply')
        dialog.set_default_response('apply')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance('apply', Adw.ResponseAppearance.SUGGESTED)
        dialog.connect('response', lambda _, answer: self.action(accept) if answer == 'apply' else None)
        dialog.present(self)

    def rename(self):
        entry = Gtk.Entry(text=self.doc.active, activates_default=True)
        self.form('Rename layer', {'Layer ID': entry}, lambda: self.doc.rename(entry.get_text().strip()))

    def metadata(self):
        source = self.doc.source
        fields = {title(k): Gtk.Entry(text=source[k]) for k in ('title', 'description', 'motion', 'accent')}
        x, y = source['focal']
        fields['Focal X'] = spin('Focal X', x, 0, 1, .01)
        fields['Focal Y'] = spin('Focal Y', y, 0, 1, .01)
        fields['Frame rate'] = spin('Frame rate', source['fps'], 1, 60)
        def apply():
            values = {k.lower(): w.get_text().strip() for k, w in fields.items() if isinstance(w, Gtk.Entry)}
            values['fps'] = fields['Frame rate'].get_value_as_int()
            focal = [fields[k].get_value() for k in ('Focal X', 'Focal Y')]
            updated = dict(source, **values, focal=focal)
            pixel_catalogue.validate(dict(self.engine.spec, **values, focal=focal), source['id'])
            self.doc.replace(updated, selection=self.doc.selection)
        self.form('Scene details', fields, apply)

    def tool_changed(self, widget, mode):
        if widget.get_active():
            drawing = mode not in ('edit', 'pan')
            if mode != self.canvas.tool and (self.unfinished() or (drawing and self.studio.form_pending())):
                self.tools[self.canvas.tool].set_active(True)
                return
            self.canvas.set_tool(mode)
            self.studio.scroll.set_sensitive(not drawing)
            self.hint.set_text(HINTS[mode])
            self.done.set_visible(drawing)
            self.cancel_drawing.set_visible(self.done.get_visible())
            if mode not in ('edit', 'pan'):
                self.guides.set_active(True)

    def unfinished(self):
        if not self.canvas.draft:
            return False
        self.toast('Finish this shape or press Esc to cancel it.')
        return True

    def cancel_shape(self):
        self.canvas.cancel()
        self.tools['edit'].set_active(True)

    def finish(self):
        if not self.canvas.finish():
            self.toast('Place at least three points for an area or two for a stroke or path.')

    def point_selected(self, selection):
        if self.studio.region:
            self.studio.node = selection
            return
        self.doc.select(self.doc.active, selection)
        self.inspector.show_layer()

    def edited(self, layer, selection, final):
        if self.studio.region:
            self.studio.geometry(layer, selection, final)
            return
        if not final:
            self.request_preview(source=self.doc.with_layer(layer))
            return
        self.doc.set_layer(layer, selection)
        self.tools['edit'].set_active(True)
        self.changed(inspect=True, force=True)

    def hover(self, x, y):
        sample = ''
        if self.engine and x is not None:
            colour = rgb(self.engine.palette[self.engine.indices[y, x]])
            sample = f'{x:4d}, {y:4d}   {colour.upper()}'
        self.sample.set_text(sample)

    def zoomed(self, ratio):
        self.zoom_label.set_text(f'{ratio:.0%}')

    def transport(self, force):
        self.studio.transport_changed()
        self.request_preview(force)

    def request_preview(self, force=False, source=None, provisional=None):
        if self.updating or self.closed or not self.doc:
            return
        self.pending_source = source or self.doc.source
        self.studio.pending = provisional
        now = GLib.get_monotonic_time()
        remaining = (self.last_update + 80000 - now) // 1000
        if not force and remaining > 0:
            if not self.render_timer:
                self.render_timer = GLib.timeout_add(remaining, self.render)
            return
        if self.render_timer:
            GLib.source_remove(self.render_timer)
        self.render()

    def render(self):
        self.render_timer = 0
        self.last_update = GLib.get_monotonic_time()
        if self.original.get_active():
            self.preview.update(self.doc.base, world=self.world.options(), history=self.engine.world,
                                timeline=self.world.world)
        else:
            mask = self.mask.get_active()
            region = self.studio.region if mask else None
            layer = self.doc.active if mask and self.studio.mode == 'layer' else None
            point = self.studio.point if self.studio.mode == 'trace' and not self.preview.playing else None
            baseline = self.review.baseline if self.review.delta.get_active() else None
            self.preview.update(self.pending_source, self.doc.hidden, layer, world=self.world.options(),
                                history=self.studio.pending or self.world.world, timeline=self.world.world,
                                region=region, trace=point, baseline=baseline)
        return False

    def compare(self, active, update=True):
        if self.updating:
            return
        if active:
            self.review.delta.set_active(False)
        for widget in (self.rail, self.properties, self.mask, self.guides, self.canvas, self.metadata_button,
                       self.author_button, self.review.button, self.review.bar, self.studio.events,
                       self.undo_button, self.redo_button, self.done, self.cancel_drawing, *self.tools.values()):
            widget.set_sensitive(not active)
        self.canvas.set_guides(self.guides.get_active() and not active)
        if not active:
            self.history_state()
        if update:
            self.request_preview(True)

    def frame_ready(self, texture, tick, mask):
        self.canvas.set_frame(texture, mask)
        comparison = self.original.get_active()
        # A review from another score on this plate can change both clocks.
        score = self.engine.spec if comparison else self.doc.source
        fps, frames = score['fps'], score['frames']
        def stamp(ms):
            seconds, fraction = divmod(ms, 1000)
            return f'{seconds//60:02d}:{seconds%60:02d}.{fraction//10:02d}'
        self.studio.frame(tick, fps)
        self.clock.set_text(stamp(tick * 1000 // fps))
        duration = self.world.world.duration_ms if self.world.active else frames * 1000 // fps
        self.length.set_text('/ ' + stamp(duration))
        self.frame_label.set_text(f'Frame {self.preview.position % frames + 1} / {frames}')
        if self.world.active:
            self.world.show(tick, fps)
        self.ruler.tick = self.preview.position % frames
        self.ruler.queue_draw()
        if self.problem_text:
            self.problem('')

    def problem(self, message):
        self.problem_text = message
        self.error_label.set_text(message)
        self.error_label.set_visible(bool(message))

    def play(self, playing):
        if self.studio.mode == 'trace' and playing != self.preview.playing:
            if playing:
                self.studio.trace.clear('Pause to inspect the selected pixel.')
            self.preview.play(playing)
            self.request_preview(True)
        else:
            self.preview.play(playing)
        self.play_button.set_icon_name('media-playback-pause-symbolic' if playing else 'media-playback-start-symbolic')
        name_it(self.play_button, 'Pause preview' if playing else 'Play preview')

    def toggle_play(self):
        self.play(not self.preview.playing)

    def scrub(self, tick):
        self.play(False)
        self.preview.seek(tick)

    def step(self, delta):
        self.scrub(self.preview.position + delta)

    def key(self, controller, key, code, mods):
        if self.busy or not self.doc or self.get_visible_dialog() or self.open_popover.get_visible():
            return False
        if self.review.full:
            return False
        focus = self.get_focus()
        if key == Gdk.KEY_Escape and (self.canvas.draft or self.canvas.tool not in ('edit', 'pan')):
            self.cancel_shape()
            return True
        if mods & Gdk.ModifierType.CONTROL_MASK:
            if Gdk.keyval_to_lower(key) == Gdk.KEY_s:
                self.save_dialog()
                return True
            if Gdk.keyval_to_lower(key) == Gdk.KEY_z and not isinstance(focus, Gtk.Editable):
                if mods & Gdk.ModifierType.SHIFT_MASK:
                    self.redo()
                else:
                    self.undo()
                return True
        elif not isinstance(focus, Gtk.Editable):
            if key == Gdk.KEY_space:
                self.toggle_play()
                return True
            if focus is self.canvas:
                if key == Gdk.KEY_Delete and self.studio.region and self.studio.node:
                    self.studio.remove_point(bool(mods & Gdk.ModifierType.SHIFT_MASK))
                    return True
                if key == Gdk.KEY_Delete and self.studio.mode == 'layer' and self.doc.selection:
                    self.remove_point()
                    return True
                if not self.canvas.selection and key in (Gdk.KEY_Left, Gdk.KEY_Right):
                    self.step(1 if key == Gdk.KEY_Right else -1)
                    return True
        return False

    def guard(self, callback):
        if self.busy or self.studio.form_pending():
            return
        if self.review.capture is not None:
            if self.canvas.draft:
                self.toast('Finish or cancel the current shape before ending the review.')
                return
            self.review.dialog(lambda: self.guard(callback))
            return
        if not self.doc or not (self.doc.dirty or self.scratch or self.canvas.draft):
            callback()
            return
        dialog = Adw.AlertDialog(heading='Keep your changes?', body='The current scene has unsaved edits.')
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('discard', 'Discard')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
        if not self.canvas.draft:
            dialog.add_response('save', 'Save copy…')
            dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        def answered(_, answer):
            if answer == 'discard':
                callback()
            elif answer == 'save':
                self.save_dialog(then=callback)
        dialog.connect('response', answered)
        dialog.present(self)

    def close_requested(self, *_):
        if self.studio.form_pending():
            return True
        if self.busy or self.review.capture is not None or (self.doc and (self.doc.dirty or self.scratch or self.canvas.draft)):
            def leave():
                # Another close request while the dialog is disappearing can
                # be consumed by the dialog itself. We already have consent.
                self.shutdown()
                self.destroy()
                return False
            self.guard(lambda: GLib.idle_add(leave))
            return True
        self.shutdown()
        return False

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        if self.author_window:
            self.author_window.close()
        if self.render_timer:
            GLib.source_remove(self.render_timer)
        self.preview.close()
        self.worker.shutdown(wait=False, cancel_futures=True)
        if self.scratch:
            self.scratch.cleanup()
        self.parent_window.scene_editor = None

    def _mapped(self, *_):
        def changed(surface, *_):
            hidden = Gdk.ToplevelState.MINIMIZED | getattr(Gdk.ToplevelState, 'SUSPENDED', 0)
            self.preview.set_visible(self.get_mapped() and not surface.get_state() & hidden)
        surface = self.get_surface()
        if getattr(self, 'watched', None) is not surface:
            self.watched = surface
            surface.connect('notify::state', changed)
        changed(surface)
