"""Now > Continue on phone, and the phone stream on Now.

The dialog hands what plays to the Listening Room service and shows the link as text and as a QR code. The link is
the page the service answers with (the room's name and still, the station, a player; docs/plans/listening-room-ph.md),
or with an older service the bare stream link and its Full / Music only choice. A handoff is a move: the desktop's
music pauses (the room, its scene and its ambience stay), unless the listener chooses "Also keep playing here". Public
radio goes by its own public address, with no service and no token; what may not leave (YouTube, Twitch, a private
stream) is said in words before anything is attempted.

The link also goes straight to a phone paired with KDE Connect (Reach below): to the one that is reachable, or to
the one the listener picks when several are; the code and the link stay as the fallback, with words that say why.
KDE Connect is only asked which phones are reachable and to share the link.

A desktop that is not paired with the service, or whose pairing the service no longer accepts, gets words and
"Set up phone", which opens Preferences where pairing is. Nothing here names a file, an option or a command.

PhoneStream is the calm line on Now while a handoff is on air: "Playing on phone", the station, the track the service
reports and how many listen, with Next, Stop and Bring back here. It reads and acts on the desktop's own handoff only
(GET, POST /next and DELETE /desktop/handoff, with the desktop token)."""
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

import desktop_link
import next_model as model
from next_async import error_text, pool, run_async
from next_widgets import label

SAME = ('The phone hears the same programme from where this room is now. Sound starts when you open the link on the '
        'phone. The music here pauses; the room, its scene and its ambience stay.')
RADIO = ('Public radio goes to the phone by its own address: open it there and the station plays directly, with '
         'nothing in between.')
VARIANTS = (('full', 'Full'), ('music', 'Music only'))
SCAN = 'scan the code with the phone, or copy the link.'
STILL_WIDTH = 1280            # the room's still on the phone's page: at most this wide,
STILL_MIN_WIDTH = 480         # at least this wide,
STILL_BYTES = 1024 * 1024     # and at most this large (the service takes no more)
POLL_SECONDS = 2
UNREACHABLE_POLL_SECONDS = 4
ENDED_SHOWN_SECONDS = 90


def qr_matrix(text):
    """The QR code of `text` as rows of booleans (dark modules), or None when it cannot be made."""
    try:
        import segno
        return [[bool(cell) for cell in row] for row in segno.make(text, error='m', micro=False).matrix]
    except Exception:
        return None


_reach_pool = None


def reach_pool():
    """KDE Connect is asked on a thread of its own: a slow answer never delays the phone stream's state."""
    global _reach_pool
    if _reach_pool is None:
        _reach_pool = pool('phone-reach')
    return _reach_pool


def room_for_phone(window, snapshot):
    """(the room's name or '', the path of the still the window shows for it or None): what goes with a handoff."""
    active = (snapshot or {}).get('active') or {}
    name = '' if model.generic_name(active.get('name')) else str(active.get('name'))
    assets = model.scene_assets(active, window.presets)
    if not (assets.get('still') or assets.get('loop')):
        assets = model.fallback_scene(snapshot, window.presets, window.catalogue)
    return name, assets.get('still') or assets.get('poster')


def still_picture(path):
    """The still at `path` as ('image/jpeg', bytes) for the phone's page: a plain picture between STILL_MIN_WIDTH
    and STILL_WIDTH wide and at most STILL_BYTES, with nothing of where it came from. None when it cannot be made."""
    import os
    if not isinstance(path, str) or not os.path.isfile(path):
        return None
    try:
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf
        _format, width, _height = GdkPixbuf.Pixbuf.get_file_info(path)
        if not width:
            return None
        picture = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, max(STILL_MIN_WIDTH, min(width, STILL_WIDTH)), -1, True)
        for quality in ('84', '70', '50'):
            saved, data = picture.save_to_bufferv('jpeg', ['quality'], [quality])
            if saved and len(data) <= STILL_BYTES:
                return 'image/jpeg', bytes(data)
    except GLib.Error:
        pass
    return None


def _music_status(snapshot):
    return (((snapshot or {}).get('layers') or {}).get('music') or {}).get('status')


class PhoneDialog(Adw.Dialog):
    def __init__(self, window):
        super().__init__(title='Continue on phone', content_width=440)
        self.window, self.links, self.matrix, self.closed, self.left = window, {}, None, False, []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_start=24, margin_end=24, margin_bottom=24)
        self.spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER)
        self.spinner.set_size_request(32, 32)
        self.message = label('Asking the Listening Room service…', wrap=True)
        self.setup = Gtk.Button(label='Set up phone', halign=Gtk.Align.CENTER, visible=False)
        self.setup.add_css_class('suggested-action')
        self.setup.add_css_class('pill')
        self.setup.connect('clicked', self.set_up)
        self.reach = label('', wrap=True)
        self.reach.set_visible(False)
        self.phones = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER, visible=False)
        self.code = Gtk.DrawingArea(content_width=300, content_height=300, halign=Gtk.Align.CENTER, visible=False)
        self.code.set_draw_func(self.draw)
        self.code.update_property([Gtk.AccessibleProperty.LABEL], ['QR code of the link'])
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
        self.keep = Gtk.CheckButton(label='Also keep playing here', halign=Gtk.Align.CENTER, visible=False)
        self.keep.set_tooltip_text('Keep this room\'s music playing here too, beside the phone')
        self.keep.connect('toggled', self.keep_toggled)
        self.note = label('', ['dim-label'], wrap=True)
        self.note.set_visible(False)
        for widget in (self.spinner, self.message, self.setup, self.reach, self.phones, self.code, self.choice, self.link,
                       self.copy, self.keep, self.note):
            box.append(widget)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(box)
        self.set_child(view)
        self.handed = False
        self.connect('closed', self.on_closed)

    def on_closed(self, *_):
        self.closed = True
        if self.handed:
            self.window.phone_stream.poll_now()     # Now reads the phone stream once the dialog no longer covers it

    def start(self, snapshot):
        offer = desktop_link.phone_offer(snapshot)
        if offer[0] == 'stays':
            return self.failed(offer[1])
        if offer[0] == 'radio':
            return self.radio(offer[1])
        _, body, self.left = offer
        self.was_playing = _music_status(snapshot) == 'Playing'
        room, still = room_for_phone(self.window, snapshot)

        def refused(error):
            words = error_text(error) or 'The Listening Room service gave no link.'
            # Not paired, or a pairing the service no longer accepts: the way on is to set the phone up (again).
            self.failed(words, isinstance(error, (desktop_link.NotPaired, desktop_link.TokenRefused)))
        run_async(lambda: desktop_link.handoff(body, room=room, still=lambda: still_picture(still)), self.arrived,
                  refused, self.window.executor)

    def failed(self, words, set_up=False):
        if self.closed:
            return
        self.spinner.set_visible(False)
        self.message.set_text(words)
        self.setup.set_visible(set_up)

    def set_up(self, *_):
        """Preferences on its phone page, where this desktop is paired with the service."""
        window = self.window
        self.force_close()
        window.open_preferences(page='phone')

    def radio(self, address):
        self.spinner.set_visible(False)
        self.message.set_text(RADIO)
        self.links = {'full': address}
        for widget in (self.link, self.copy):
            widget.set_visible(True)
        self.show_variant('full')
        self.reach_phone(address)

    # -- the link reaches the phone: KDE Connect first, the code and the link as the fallback

    def reach_phone(self, link):
        """Send `link` to the phone paired with KDE Connect when one is reachable; say in words what happened."""
        import online_services

        def found(devices):
            if self.closed:
                return
            if not devices:
                return self.say_reach('No paired phone is reachable through KDE Connect right now, so ' + SCAN)
            if len(devices) == 1:
                return self.share(devices[0], link)
            # Several: only the one the listener picks, never all.
            self.say_reach('Several paired phones are reachable. Choose the one to send the link to, or ' + SCAN)
            for device in devices[:6]:
                button = Gtk.Button(label='Send to ' + device['name'])
                button.connect('clicked', lambda _button, device=device: self.share(device, link))
                self.phones.append(button)
            self.phones.set_visible(True)

        def none(_error):
            if not self.closed:
                self.say_reach('KDE Connect has no paired phone to send the link to, so ' + SCAN)
        self.say_reach('Looking for your phone…')
        run_async(online_services.paired_devices, found, none, reach_pool())

    def share(self, device, link):
        import online_services
        name = device.get('name') or 'the phone'
        self.phones.set_visible(False)

        def sent(_result):
            if not self.closed:
                self.say_reach('Sent to %s. Open the link there to start listening; the code works for any other '
                               'phone.' % name)

        def failed(_error):
            if not self.closed:
                self.say_reach('%s could not be reached through KDE Connect, so the link was not sent. Instead, %s'
                               % (name, SCAN))
        self.say_reach('Sending the link to %s…' % name)
        run_async(lambda: online_services.share_to_phone(device['id'], link), sent, failed, reach_pool())

    def say_reach(self, words):
        self.reach.set_text(words)
        self.reach.set_visible(True)

    def arrived(self, answer):
        # The phone stream is the listener's now, even when the dialog was closed before the link arrived. Its
        # state is read once Now is in view again: the dialog asks the service for nothing but the handoff.
        self.handed = True
        self.window.phone_stream.started(answer, read=self.closed)
        if self.was_playing:
            self.window.command('layer', {'layer': 'music', 'action': 'pause'}, urgent=True, quiet=True)
        if self.closed:
            return
        # The page when the service has one: the room's name and still, the station and the stream choice are
        # there. An older service answers the bare streams, shown as before.
        page = answer.get('page')
        self.links = {'full': page} if page else answer['links']
        self.spinner.set_visible(False)
        self.message.set_text(SAME)
        skipped = [str(entry.get('name')) for entry in answer.get('skipped') or [] if isinstance(entry, dict)] + self.left
        if skipped:
            self.note.set_text('Not in the stream, because it may not leave this machine: ' + ', '.join(skipped[:6]) + '.')
            self.note.set_visible(True)
        for widget in (self.link, self.copy, self.keep):
            widget.set_visible(True)
        self.choice.set_visible(not page)
        self.toggles['full'].set_active(True)
        self.show_variant('full')
        self.reach_phone(self.links['full'])

    def keep_toggled(self, button):
        self.window.command('layer', {'layer': 'music', 'action': 'play' if button.get_active() else 'pause'},
                            urgent=True, quiet=True)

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


def _flat(text, tooltip, callback):
    button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    button.add_css_class('flat')
    button.set_tooltip_text(tooltip)
    button.connect('clicked', lambda *_: callback())
    return button


class PhoneStream:
    """The phone stream's line on Now. It polls the service's state while a handoff is on air (and while the service
    cannot be reached), and stops once the service says the stream ended."""

    def __init__(self, window):
        self.window = window
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, visible=False)
        self.box.add_css_class('phone-stream')
        self.headline = label('', ['now-detail'], wrap=True)
        self.headline.set_halign(Gtk.Align.START)
        row = Gtk.Box(spacing=6)
        self.detail = label('', ['now-detail'], wrap=True)
        self.detail.set_halign(Gtk.Align.START)
        self.next = _flat('Next', 'Next track on the phone stream', self.skip)
        self.stop = _flat('Stop', 'Stop the phone stream', self.end)
        self.back = _flat('Bring back here', 'Bring the music back here from the phone, where it is now', self.bring_back)
        row.append(self.detail)
        for button in (self.next, self.stop, self.back):
            row.append(button)
        self.box.append(self.headline)
        self.box.append(row)
        self.name, self.status, self.read_at, self.on_air = '', None, 0., False
        self.timer = self.polling = self.hide_timer = None
        self.generation = 0

    # -- the handoff's life

    def started(self, answer, read=True):
        self.generation += 1
        self.cancel_timer()
        self.name = str(answer.get('name') or 'Station')
        self.on_air, self.status = True, None
        self.say('Playing on phone · ' + self.name, 'Starting on the phone…', actions=False)
        if read:
            self.poll()

    def ended(self, headline, detail=''):
        self.on_air = False
        self.status = None
        self.cancel_timer()
        self.say(headline, detail, actions=False)
        # The ended line stays a while, then Now is the room's own again.
        self.hide_timer = GLib.timeout_add_seconds(ENDED_SHOWN_SECONDS, self.hide)

    def hide(self):
        self.hide_timer = None
        if not self.on_air and not self.window.closed:
            self.box.set_visible(False)
        return False

    def cancel_timer(self):
        for name in ('timer', 'hide_timer'):
            if getattr(self, name) is not None:
                GLib.source_remove(getattr(self, name))
                setattr(self, name, None)

    def close(self):
        """The window closed: nothing is read or scheduled any more."""
        self.generation += 1
        self.on_air = False
        self.cancel_timer()

    def schedule(self, seconds):
        self.cancel_timer()
        if self.on_air and not self.window.closed:
            self.timer = GLib.timeout_add_seconds(seconds, self.poll)

    def poll_now(self):
        self.cancel_timer()
        self.poll()

    def poll(self):
        self.timer = None
        if not self.on_air or self.polling == self.generation or self.window.closed:
            return False
        self.polling = generation = self.generation
        run_async(desktop_link.handoff_state, lambda state: self.read(generation, state),
                  lambda error: self.unreachable(generation, error), self.window.executor)
        return False

    def read(self, generation, state):
        self.polling = None
        if generation != self.generation or not self.on_air or self.window.closed:
            return
        if state.get('available'):
            self.show(state['status'])
            self.schedule(POLL_SECONDS)
        else:
            reason = str(state.get('reason') or 'the service no longer has it on air').rstrip('.')
            self.ended('The phone stream ended: %s.' % reason)

    def unreachable(self, generation, error):
        self.polling = None
        if generation != self.generation or not self.on_air or self.window.closed:
            return
        if isinstance(error, desktop_link.NotPaired):
            # Unpaired while the phone played: the service ended the stream with the pairing.
            return self.ended('The phone stream ended: this desktop is no longer paired with the service.')
        if isinstance(error, desktop_link.Unreachable):
            words = ('The Listening Room service cannot be reached right now, so this room cannot see or control the '
                     'phone stream.')
        else:       # it answered, but refused or said something this desktop cannot read
            words = 'The Listening Room service did not say how the phone stream is: ' + (error_text(error) or 'no answer')
        self.say('Playing on phone · ' + self.name, words, actions=False)
        self.schedule(UNREACHABLE_POLL_SECONDS)

    # -- what Now shows

    def show(self, status):
        if self.window.closed:
            return
        self.status, self.read_at = dict(status), time.monotonic()
        title = str(status.get('title') or '')
        artist = str(status.get('artist') or '')
        listeners = status.get('listeners')
        count = listeners if isinstance(listeners, int) and not isinstance(listeners, bool) else 0
        heard = ('No one is listening yet' if count == 0 else '1 listening' if count == 1 else '%d listening' % count)
        track = ' · '.join(part for part in (title, artist) if part)
        self.say('Playing on phone · ' + str(status.get('station') or self.name),
                 ' · '.join(part for part in (track, heard) if part), actions=True)
        everyone = ', for everyone listening (%d)' % count if count > 1 else ''
        self.next.set_tooltip_text('Next track on the phone stream' + everyone)
        self.stop.set_tooltip_text('Stop the phone stream' + everyone)

    def say(self, headline, detail, actions):
        self.headline.set_text(headline)
        self.detail.set_text(detail)
        self.detail.set_visible(bool(detail))
        for button in (self.next, self.stop, self.back):
            button.set_visible(actions)
            button.set_sensitive(actions)
        self.box.set_visible(True)

    # -- Next, Stop, Bring back here

    def skip(self):
        generation = self.generation

        def skipped(status):
            if generation != self.generation or not self.on_air:
                return
            if status:
                self.show(status)
            self.schedule(1)        # the service's answer may still name the track it left: read it again soon
        run_async(desktop_link.handoff_next, skipped,
                  lambda error: self.window.toast(error_text(error) or 'The phone stream did not skip.'),
                  self.window.executor)

    def end(self, then=None):
        self.generation += 1
        generation = self.generation
        self.on_air = False
        self.cancel_timer()
        for button in (self.next, self.stop, self.back):
            button.set_sensitive(False)

        def done(_answer):
            if generation != self.generation:
                return
            if then:
                then()
            else:
                self.ended('You stopped the phone stream.', 'Everyone listening on the phone stream has stopped hearing it.')

        def failed(error):
            if generation != self.generation:
                return
            self.on_air = True
            self.say('Playing on phone · ' + self.name, 'The phone stream did not stop: ' + (error_text(error) or 'no answer'),
                     actions=True)
            self.schedule(POLL_SECONDS)
        run_async(desktop_link.handoff_stop, done, failed, self.window.executor)

    def bring_back(self):
        status = dict(self.status or {})
        read_at = self.read_at
        item, title = status.get('item'), str(status.get('title') or 'The phone\'s track')

        def here():
            self.ended('The music came back here from the phone.')
            if not isinstance(item, str) or not item:
                self.window.command('layer', {'layer': 'music', 'action': 'play'}, urgent=True, quiet=True)
                return
            position = status.get('position')
            position = float(position) if isinstance(position, (int, float)) and not isinstance(position, bool) else 0.
            if status.get('playing', True):
                position += time.monotonic() - read_at
            reference = {'provider': 'jellyfin', 'id': item, 'type': 'Audio', 'name': title}
            self.window.command('music', {'item': {'reference': reference, 'name': title, 'position': round(position, 1)},
                                          'source_id': 'library'})
        self.end(here)
