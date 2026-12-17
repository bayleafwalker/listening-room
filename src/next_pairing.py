"""Preferences > Phone and desktop > Play on your phone: pairing this desktop with the Listening Room service.

Pairing is what "Continue on phone" needs and what used to be two files written by hand (docs/plans/
listening-room-ph.md, criteria 13-17). The listener types the service's address and presses Pair; the service
answers a code, shown here; whoever looks after the service approves that code there; this group asks every
CLAIM_SECONDS whether that happened and, once it has, keeps the token the service hands over (desktop_link.
save_pairing: a file of mode 0600). Unpair asks the service to revoke the token and removes it from this machine.
Cancel, or closing Preferences, gives the code up on the service too, and a token claimed in that very moment is
revoked there and never kept. A set-up written by hand is used and shown as such, never undone here (PD6).

Nothing here shows a token, the pairing's secret, a file, an option or a command: what to do on the service is in
the README, for the person who runs it. This group installs nothing on a phone; the KDE Connect room commands are
the group below it.
"""
import threading
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk

import desktop_link
from next_async import error_text, run_async

CLAIM_SECONDS = 2             # how often the service is asked whether the code was approved (at most twice a second,
                              # at least every 5 s: PH criterion 13)
NOT_PAIRED = 'Not connected yet. Enter the address of your Listening Room service, then pair.'
BY_HAND = ('Connected to %s by a set-up made outside this app. Continue on phone uses it; it is changed where it was '
           'made. Pairing here takes its place.')


class PairingGroup:
    def __init__(self, dialog):
        self.dialog = dialog
        self.group = Adw.PreferencesGroup(title='Play on your phone', description=(
            'Connect this desktop to your Listening Room service once. After that, Continue on phone sends what '
            'plays to a page on the phone, with the room\'s name and picture.'))
        self.state = Adw.ActionRow(title='This desktop', subtitle=NOT_PAIRED, activatable=False)
        self.state.set_subtitle_lines(0)
        self.address = Adw.EntryRow(title='Service address')
        self.address.set_input_purpose(Gtk.InputPurpose.URL)
        self.address.connect('entry-activated', lambda *_: self.pair())
        self.pair_row = self.action_row('Pair this desktop', 'Pair', self.pair, 'Shows a code to approve on the service.',
                                        suggested=True)
        self.code = Gtk.Label(selectable=True, valign=Gtk.Align.CENTER)
        self.code.add_css_class('title-1')
        self.code.add_css_class('numeric')
        self.code_row = Adw.ActionRow(title='Code', activatable=False, subtitle=(
            'Approve this code on the Listening Room service. Whoever looks after the service can do that; this '
            'desktop is paired as soon as it is done. Keep this open meanwhile.'))
        self.code_row.set_subtitle_lines(0)
        self.code_row.add_suffix(self.code)
        self.cancel_row = self.action_row('Waiting for the approval', 'Cancel', self.cancel)
        self.unpair_row = self.action_row('Stop playing on the phone from here', 'Unpair', self.unpair,
                                          'The service forgets this desktop, and this desktop forgets the service.')
        for row in (self.state, self.address, self.pair_row, self.code_row, self.cancel_row, self.unpair_row):
            self.group.add(row)
        self.waiting = None         # {'service', 'pairing', 'deadline'} while a code waits for its approval
        self.timer, self.asking, self.generation = None, False, 0
        self.verified = False
        self.show()
        # The service is asked whether it still accepts this desktop when the group comes into view, once.
        self.group.connect('map', lambda *_: self.verify())
        dialog.connect('closed', lambda *_: self.close())

    @staticmethod
    def action_row(title, label, callback, subtitle=None, suggested=False):
        row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=False)
        button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
        if suggested:
            button.add_css_class('suggested-action')
        button.connect('clicked', lambda *_: callback())
        row.add_suffix(button)
        row.button = button
        return row

    # -- what the group shows

    def show(self, words=None, again=False):
        """The rows for the state this desktop is in. `words` replace the state line; `again` offers Pair although
        a pairing is kept (the service no longer accepts it)."""
        paired = desktop_link.pairing()
        waiting = self.waiting is not None
        own = paired is not None and not paired['by_hand']
        entering = (not own or again) and not waiting
        if paired and (again or not own) and not self.address.get_text():
            self.address.set_text(paired['service'])
        self.state.set_subtitle(words or ('Paired with %s. Continue on phone is ready.' % paired['host'] if own
                                          else BY_HAND % paired['host'] if paired else NOT_PAIRED))
        self.address.set_visible(entering)
        self.pair_row.set_visible(entering)
        self.pair_row.button.set_sensitive(True)
        self.code_row.set_visible(waiting)
        self.cancel_row.set_visible(waiting)
        self.unpair_row.set_visible(own and not waiting)        # only what this app made is undone here
        self.unpair_row.button.set_sensitive(True)

    def verify(self):
        """Ask the service once whether it still accepts this desktop; when it does not, offer to pair again."""
        paired = desktop_link.pairing()
        if paired is None or self.verified or self.dialog.closed:
            return
        self.verified = True
        generation = self.generation

        def answered(accepted):
            if accepted is False and generation == self.generation and not self.dialog.closed and self.waiting is None:
                self.show('The service at %s no longer accepts this desktop. Pair again to continue on the phone.'
                          % paired['host'], again=True)
        run_async(desktop_link.pairing_accepted, answered, None, self.dialog.executor)

    # -- Pair

    def pair(self):
        if self.waiting is not None or self.dialog.closed:
            return
        try:
            service = desktop_link.pair_address(self.address.get_text())    # refused here: nothing is sent
        except ValueError as error:
            return self.state.set_subtitle(str(error))
        self.generation += 1
        generation = self.generation
        self.pair_row.button.set_sensitive(False)
        self.state.set_subtitle('Asking the service for a code…')

        def asked(answer):
            if generation != self.generation or self.dialog.closed:
                return
            # `lock` orders the worker's save against Cancel: either the pairing is kept before Cancel, or never.
            self.waiting = {'service': service, 'pairing': answer['pairing'], 'lock': threading.Lock(),
                            'cancelled': False, 'saved': False, 'deadline': time.monotonic() + answer['expires_in']}
            self.code.set_text(answer['code'])
            self.show('Waiting for the code to be approved on the service…')
            self.schedule()

        def failed(error):
            if generation == self.generation and not self.dialog.closed:
                self.pair_row.button.set_sensitive(True)
                self.state.set_subtitle(error_text(error))
        run_async(lambda: desktop_link.pair_ask(service), asked, failed, self.dialog.executor)

    def schedule(self):
        self.stop_timer()
        self.timer = GLib.timeout_add_seconds(CLAIM_SECONDS, self.claim)

    def stop_timer(self):
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None

    def claim(self):
        """One question to the service: was the code approved? The secret goes in the request's body."""
        self.timer = None
        waiting, generation = self.waiting, self.generation
        if waiting is None or self.dialog.closed:
            return False
        if time.monotonic() >= waiting['deadline']:
            self.over('The code was not approved in time, so this desktop is not paired. Pair again for a new code.')
            return False
        if self.asking:
            self.schedule()
            return False
        self.asking = True

        def work():
            claimed = desktop_link.pair_claim(waiting['service'], waiting['pairing'])
            if claimed is None:
                return None
            failure = None
            with waiting['lock']:          # never held over a request: Cancel waits at most for two small writes
                if not waiting['cancelled']:
                    try:
                        # Kept before anything is shown: the token goes from the answer into its private file alone.
                        desktop_link.save_pairing(waiting['service'], claimed['token'], claimed['session'])
                        waiting['saved'] = True
                        return True
                    except OSError as error:
                        failure = error
            desktop_link.revoke(waiting['service'], claimed['token'])    # not kept (given up, or unwritable): revoked
            if failure is not None:
                raise failure
            return None

        def answered(paired):
            self.asking = False
            if generation != self.generation or self.dialog.closed:
                return
            if not paired:
                return self.schedule()
            self.waiting = None
            self.address.set_text('')
            self.show()
            self.dialog.toast('This desktop is paired')

        def failed(error):
            self.asking = False
            if generation != self.generation or self.dialog.closed:
                return
            if isinstance(error, desktop_link.PairingOver):
                return self.over(str(error))
            if isinstance(error, OSError):
                return self.over('The service approved the code, but this desktop could not keep the pairing. '
                                 'Pair again.')
            self.schedule()         # the service could not be asked just now: the code still stands, so ask again
        run_async(work, answered, failed, self.dialog.executor)
        return False

    def over(self, words):
        """The wait ended: say why, and offer Pair again (no words: it ended paired after all)."""
        self.generation += 1
        self.waiting = None
        self.stop_timer()
        if words is None:
            self.address.set_text('')
        self.show(words, again=words is not None)

    def give_up(self):
        """End the wait for good: no claim in flight keeps a token after this, and the service forgets the code.
        False when the claim had kept the pairing just before (it then stands, and Unpair undoes it)."""
        waiting = self.waiting
        if waiting is None:
            return True
        with waiting['lock']:
            waiting['cancelled'] = True
            saved = waiting['saved']
        if not saved:
            # Its own thread, not the dialog's pool: that one is shut down when Preferences closes.
            threading.Thread(target=desktop_link.pair_withdraw, args=(waiting['service'], waiting['pairing']),
                             name='pairing-withdraw', daemon=True).start()
        return not saved

    def cancel(self):
        if self.give_up():
            return self.over('Pairing was cancelled. The code no longer works.')
        self.over(None)
        self.dialog.toast('This desktop is paired')

    # -- Unpair

    def unpair(self):
        if self.dialog.closed:
            return
        self.generation += 1
        generation = self.generation
        self.unpair_row.button.set_sensitive(False)
        self.state.set_subtitle('Unpairing…')

        def done(confirmed):
            if generation != self.generation or self.dialog.closed:
                return
            if confirmed is None:           # not a pairing this app made (it changed meanwhile): nothing was undone
                return self.show()
            self.show('Unpaired. The service no longer accepts this desktop.' if confirmed else
                      'Unpaired here. The service could not be told, so it lists this desktop until someone removes '
                      'it there.')
        run_async(desktop_link.unpair, done, lambda _error: done(False), self.dialog.executor)

    def close(self):
        """Preferences closed: a code that waits is given up, here and on the service (its secret is kept nowhere)."""
        self.give_up()
        self.generation += 1
        self.waiting = None
        self.stop_timer()
