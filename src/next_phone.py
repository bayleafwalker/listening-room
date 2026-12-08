"""Now > Continue on phone: hand the playing station to the Listening Room service and show its stream link as
text and as a QR code. Nothing on this desktop changes: the room keeps playing, and the phone starts when its
listener opens the link."""
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

import desktop_link
from next_async import error_text, run_async
from next_widgets import label

NOTHING_LEAVES = ('Nothing in this station may leave this machine. Only music from your own library can continue '
                  'on a phone; radio, YouTube and Twitch stay here.')
SAME = ('The phone hears the same programme from where this room is now. Sound starts when you open the link on the '
        'phone; this room keeps playing until you stop it.')
VARIANTS = (('full', 'Full'), ('music', 'Music only'))


def qr_matrix(text):
    """The QR code of `text` as rows of booleans (dark modules), or None when it cannot be made."""
    try:
        import segno
        return [[bool(cell) for cell in row] for row in segno.make(text, error='m', micro=False).matrix]
    except Exception:
        return None


class PhoneDialog(Adw.Dialog):
    def __init__(self, window):
        super().__init__(title='Continue on phone', content_width=440)
        self.window, self.links, self.matrix, self.closed = window, {}, None, False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=24, margin_end=24, margin_bottom=24)
        self.spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER)
        self.spinner.set_size_request(32, 32)
        self.message = label('Asking the Listening Room service…', wrap=True)
        self.code = Gtk.DrawingArea(content_width=300, content_height=300, halign=Gtk.Align.CENTER, visible=False)
        self.code.set_draw_func(self.draw)
        self.code.update_property([Gtk.AccessibleProperty.LABEL], ['QR code of the stream link'])
        self.choice = Gtk.Box(halign=Gtk.Align.CENTER, visible=False)
        self.choice.add_css_class('linked')
        self.toggles = {}
        for name, words in VARIANTS:
            toggle = Gtk.ToggleButton(label=words, group=self.toggles.get('full'))
            toggle.connect('toggled', lambda button, name=name: button.get_active() and self.show_variant(name))
            self.toggles[name] = toggle
            self.choice.append(toggle)
        self.link = label('', wrap=True)
        self.link.set_selectable(True)
        self.link.set_wrap_mode(2)          # Pango.WrapMode.WORD_CHAR: a link has no spaces
        self.link.set_visible(False)
        self.copy = Gtk.Button(label='Copy link', halign=Gtk.Align.CENTER, visible=False)
        self.copy.connect('clicked', self.copy_link)
        self.note = label('', ['dim-label'], wrap=True)
        self.note.set_visible(False)
        for widget in (self.spinner, self.message, self.code, self.choice, self.link, self.copy, self.note):
            box.append(widget)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(box)
        self.set_child(view)
        self.connect('closed', lambda *_: setattr(self, 'closed', True))

    def start(self, snapshot):
        body, left = desktop_link.handoff_body(snapshot)
        if body is None:
            return self.failed(NOTHING_LEAVES)
        self.left = left
        run_async(lambda: desktop_link.handoff(body), self.arrived,
                  lambda error: self.failed(error_text(error) or 'The Listening Room service gave no link.'),
                  self.window.executor)

    def failed(self, words):
        if self.closed:
            return
        self.spinner.set_visible(False)
        self.message.set_text(words)

    def arrived(self, answer):
        if self.closed:
            return
        self.links = answer['links']
        self.spinner.set_visible(False)
        self.message.set_text(SAME)
        skipped = [str(entry.get('name')) for entry in answer.get('skipped') or [] if isinstance(entry, dict)] + self.left
        if skipped:
            self.note.set_text('Not in the stream, because it may not leave this machine: ' + ', '.join(skipped[:6]) + '.')
            self.note.set_visible(True)
        for widget in (self.choice, self.link, self.copy):
            widget.set_visible(True)
        self.toggles['full'].set_active(True)
        self.show_variant('full')

    def show_variant(self, name):
        link = self.links.get(name)
        if not link:
            return
        self.shown = link
        self.link.set_text(link)
        self.matrix = qr_matrix(link)
        self.code.set_visible(self.matrix is not None)
        self.code.queue_draw()

    def copy_link(self, *_):
        Gdk.Display.get_default().get_clipboard().set(self.shown)
        self.window.toast('Link copied')

    def draw(self, _area, context, width, height):
        """Dark modules on white with the four-module quiet zone, on whole pixels so a camera reads clean edges."""
        if not self.matrix:
            return
        count = len(self.matrix) + 8
        module = max(1, min(width, height) // count)
        left, top = (width - module * count) // 2, (height - module * count) // 2
        context.set_antialias(1)            # cairo.Antialias.NONE
        context.set_source_rgb(1, 1, 1)
        context.rectangle(left, top, module * count, module * count)
        context.fill()
        context.set_source_rgb(0, 0, 0)
        for y, row in enumerate(self.matrix):
            for x, dark in enumerate(row):
                if dark:
                    context.rectangle(left + (x + 4) * module, top + (y + 4) * module, module, module)
        context.fill()
