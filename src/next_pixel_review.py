"""Private, explicitly started reviews. A review is separate from the published pack."""
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk

import pixel_catalogue
import pixel_corrections as records
import pixel_documents
import pixel_scene
from next_pixel_controls import row, stack, stretch
from next_widgets import label, name_it


def review_root():
    return pixel_catalogue.personal_root().parent / 'corrections'


class Review:
    def __init__(self, host):
        self.host = host
        self.capture = self.baseline = self.last_path = None
        self.button = Gtk.Button(label='Review…')
        self.button.set_tooltip_text('Record corrections locally or replay a saved review')
        self.button.connect('clicked', lambda *_: self.dialog())
        self.pin = Gtk.Button(label='Pin frame')
        self.pin.set_tooltip_text('Include the current time, branch and environment in the proof samples')
        self.pin.connect('clicked', lambda *_: self.pin_frame())
        self.count = label('', ['numeric'])
        self.delta = Gtk.ToggleButton(label='Changes')
        self.delta.set_tooltip_text('Highlight pixels changed from the first proposal in orange')
        self.delta.connect('toggled', self.difference)
        self.bar = row(self.delta, self.pin, stretch(self.count))
        self.bar.add_css_class('bar')
        self.bar.set_visible(False)

    @property
    def full(self):
        return self.capture is not None and len(self.capture) >= records.MAX_EDITS

    def difference(self, widget):
        if widget.get_active():
            self.host.play(False)
            self.host.mask.set_active(False)
            self.host.original.set_active(False)
        self.host.request_preview(True)

    def start(self, method, brief):
        ed = self.host
        try:
            spec = pixel_documents.compile_spec(ed.doc.source)
            base = pixel_scene.Scene(spec, ed.engine.indices, ed.engine.palette, previous=ed.engine)
            base.world = ed.world.world
            self.capture = records.Capture(ed.doc.source, ed.doc.world, method=method, brief=brief)
        except ValueError as exc:
            ed.toast(str(exc))
            return
        self.baseline = base
        self.first = ed.doc.world
        self.pins = []
        self.failure = None
        ed.doc.end_group()
        self.button.set_label('Finish review…')
        self.button.add_css_class('suggested-action')
        self.bar.set_visible(True)
        self.update()

    def update(self, changed=None):
        if self.capture is None:
            return
        text = f'{len(self.capture)} edits · {len(self.pins)} pins'
        if changed is not None:
            text += f' · {changed:,} changed pixels'
        self.count.set_text(self.failure or text)

    def edited(self, source, world, action):
        if self.capture is not None and not self.failure:
            try:
                self.capture.record(source, world, action)
                if self.full:
                    self.host.sensitive(False)
                    self.host.toast('Review limit reached. Finish this review before editing further.')
            except ValueError as error:
                # A dropped edit may never be presented as a complete record.
                self.failure = str(error)
                self.host.toast(self.failure)
            self.update()

    def pin_frame(self):
        ed = self.host
        ed.play(False)
        if ed.doc.hidden:
            ed.toast('Show all layers to pin a frame. Proofs use the complete drawing.')
            return
        if ed.doc.world and not ed.world.active:
            ed.toast('Select World to pin an instant in this history.')
            return
        fps = ed.doc.source['fps']
        sample = dict(elapsed_ms=(ed.preview.position*1000 + fps-1)//fps, **(ed.world.options() or {}))
        if sample in self.pins:
            self.pins.remove(sample)
            ed.toast('Removed this proof sample')
        elif len(self.pins) >= records.MAX_SAMPLES:
            ed.toast('Remove a pin before adding another.')
        else:
            self.pins.append(sample)
            ed.toast('Pinned this instant. Pin it again to remove it.')
        self.update(ed.preview.changed)

    def stop(self):
        self.capture = self.baseline = self.first = None
        self.delta.set_active(False)
        self.bar.set_visible(False)
        self.button.set_label('Review…')
        self.button.remove_css_class('suggested-action')
        self.host.sensitive(False)

    def finish(self, outcome, note='', then=None):
        ed = self.host
        if outcome == 'discard':
            self.stop()
            if then:
                then()
            return
        if self.failure:
            ed.toast(self.failure)
            return
        capture, engine = self.capture, ed.engine
        branches = set()
        for spec in (self.first, ed.doc.world):
            if spec:
                branches.update(spec['timeline']['branches'])
        samples = [p for p in self.pins if 'branch' not in p or p['branch'] in branches]
        if len(samples) != len(self.pins):
            ed.toast('A pinned branch was removed. Restore it or clear pins in Finish review.')
            return
        for request in records.default_samples(self.first, ed.doc.world):
            if request not in samples and len(samples) < records.MAX_SAMPLES:
                samples.append(request)
        def saved(path):
            self.last_path = path
            self.stop()
            ed.toast('Saved a private review in ' + str(path.parent))
            if then:
                then()
        ed.job(lambda: capture.write(review_root(), engine, outcome=outcome, note=note, samples=samples),
               saved, 'Checking proofs…')

    def dialog(self, then=None):
        ed = self.host
        if ed.busy or not ed.studio.can_leave():
            return
        ed.play(False)
        dialog = Adw.AlertDialog()
        dialog.add_response('cancel', 'Cancel')
        dialog.set_close_response('cancel')
        box = stack(6)
        dialog.set_extra_child(box)
        if self.capture is None:
            dialog.set_heading('Review this proposal')
            dialog.set_body('Start with the current drawing and history. Record edits, undo, redo and elapsed time, '
                            'including pauses. Reviews stay on this device, separate from the scene.')
            self.method = name_it(Gtk.Entry(text='manual', max_length=64), 'Proposal method')
            self.brief = name_it(Gtk.Entry(placeholder_text='What should change?', max_length=2000), 'Brief')
            box.append(label('Proposal method', ['note']))
            box.append(self.method)
            box.append(self.brief)
            dialog.add_response('replay', 'Replay…')
            dialog.add_response('start', 'Start review')
            dialog.set_response_appearance('start', Adw.ResponseAppearance.SUGGESTED)
            def response(_, answer):
                if answer == 'start':
                    self.start(self.method.get_text().strip(), self.brief.get_text().strip())
                elif answer == 'replay':
                    self.pick_record()
        else:
            dialog.set_heading('Finish review')
            dialog.set_body('Keep the proposal, edits and result with a decision. Accept and Reject both record '
                            'a review. Neither changes the drawing. Discard deletes only this pending review.')
            box.append(label(f'{self.capture.method} · {len(self.capture)} edits · '
                             f'{self.capture.elapsed_ms//1000} s · {len(self.pins)} pins', ['note'], wrap=True))
            self.note = name_it(Gtk.Entry(placeholder_text='Reason for this decision', max_length=2000), 'Decision note')
            box.append(self.note)
            box.append(label(str(review_root()), ['note'], wrap=True))
            if self.pins:
                clear = Gtk.Button(label='Clear pins', css_classes=['flat'])
                def reset(*_):
                    self.pins.clear()
                    self.update()
                    clear.set_label('Pins cleared')
                    clear.set_sensitive(False)
                clear.connect('clicked', reset)
                box.append(clear)
            for key, word in [('discard', 'Discard'), ('rejected', 'Reject'), ('accepted', 'Accept')]:
                dialog.add_response(key, word)
                dialog.set_response_enabled(key, not self.failure or key == 'discard')
            dialog.set_response_appearance('accepted', Adw.ResponseAppearance.SUGGESTED)
            dialog.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
            def response(_, answer):
                if answer != 'cancel':
                    self.finish(answer, self.note.get_text().strip(), then)
        dialog.connect('response', response)
        dialog.present(ed)

    def pick_record(self):
        from gi.repository import Gio
        dialog = Gtk.FileDialog(title='Open a correction record')
        if review_root().is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(review_root())))
        def picked(widget, result):
            try:
                file = widget.open_finish(result)
            except GLib.Error:
                return
            if file and file.get_path() and not self.host.closed:
                self.open(Path(file.get_path()))
        dialog.open(self.host, None, picked)

    def open(self, path):
        from next_pixel_replay import ReplayWindow
        ed, engine = self.host, self.host.engine
        def display(record):
            self.replay = ReplayWindow(ed, record, engine, ed.studio.restore)
            self.replay.present()
        ed.job(lambda: records.verify(path, engine), display, 'Verifying review…')
