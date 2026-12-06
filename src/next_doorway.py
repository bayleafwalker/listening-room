"""The doorway: a room proposed for the hour and the season, one action to enter it.

Shown once on a first launch, and whenever "Find me a room" asks. Nothing starts until the listener acts:
Enter goes through the same command as Rooms' "Enter room", Skip (or Escape) closes it and enters nothing.
"""
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk


class Doorway(Adw.Dialog):
    """`proposal` is room_arrival.propose(); `entry` the proposed room's Rooms entry; `decide(outcome)` hears
    'entered' or 'dismissed' exactly once (the window records it for a first run only)."""

    def __init__(self, proposal, entry, enter, decide, show_picture=None):
        super().__init__()
        self.set_title('A room for this hour')
        self.set_content_width(460)
        self.decided = False
        self.enter, self.decide = enter, decide
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=24, margin_bottom=20,
                       margin_start=24, margin_end=24)
        if show_picture is not None and entry.get('poster'):
            picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, height_request=170)
            picture.add_css_class('card')
            show_picture(picture, entry['poster'])
            body.append(picture)
        kicker = Gtk.Label(label='Come in', xalign=0)
        kicker.add_css_class('caption-heading')
        kicker.add_css_class('dim-label')
        body.append(kicker)
        name = Gtk.Label(label=entry['name'], xalign=0, wrap=True)
        name.add_css_class('title-1')
        body.append(name)
        reason = Gtk.Label(label=proposal['reason'], xalign=0, wrap=True)
        reason.add_css_class('body')
        body.append(reason)
        note = Gtk.Label(label='Nothing plays until you enter.', xalign=0, wrap=True)
        note.add_css_class('caption')
        note.add_css_class('dim-label')
        body.append(note)
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6)
        self.enter_button = Gtk.Button(label='Enter ' + entry['name'])
        self.enter_button.add_css_class('suggested-action')
        self.enter_button.add_css_class('pill')
        self.enter_button.connect('clicked', lambda *_: self.entered())
        self.skip_button = Gtk.Button(label='Skip')
        self.skip_button.add_css_class('flat')
        self.skip_button.connect('clicked', lambda *_: self.close())
        buttons.append(self.enter_button)
        buttons.append(self.skip_button)
        body.append(buttons)
        self.set_child(body)
        self.set_default_widget(self.enter_button)
        self.set_focus(self.enter_button)
        self.connect('closed', lambda *_: self.finish('dismissed'))

    def finish(self, outcome):
        if not self.decided:
            self.decided = True
            self.decide(outcome)

    def entered(self):
        """Enter first, record after: a start that was not sent (one is already in flight) is not an entry."""
        self.decided = True            # closing the dialog now is not a skip
        self.close()
        sent = self.enter()
        self.decide('entered' if sent else 'dismissed')
