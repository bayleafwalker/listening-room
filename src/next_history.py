"""What you played, and what the app takes from it: a page pushed from Preferences > Recordings.

The functions at the top turn plays and preferences (play_history, through the session's ``history.*`` and
``preferences.*`` actions) into the words the page shows, so wording is testable without a display. The page lists the
preferences inferred from the plays the listener chose, each with a way to keep or remove it, and the plays
themselves, each with who started it and a way to correct that or forget the play. It loads only when it is opened,
and nothing on it starts or changes playback.
"""
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

import play_history
import session_client

MARK_CHOICES = [play_history.MARK_WORDS[mark] for mark in play_history.MARKS]
SHOWN_PLAYS = 60
PREFERENCES_NOTE = ('Inferred from what you chose yourself. What a station played, and what someone else started, '
                    'never counts. Stations set to Familiar lean towards the artists listed here.')
EMPTY_PREFERENCES = 'Nothing yet. An artist or genre appears here once you have chosen it twice.'
EMPTY_PLAYS = 'Nothing has played yet.'


def summary(counts):
    counts = counts if isinstance(counts, dict) else {}
    chosen, station, other = (int(counts.get(mark) or 0) for mark in play_history.MARKS)
    if not chosen + station + other:
        return EMPTY_PLAYS
    return '%d chosen · %d played by a station · %d chosen by someone else' % (chosen, station, other)


def play_title(play):
    return play.get('title') or play.get('room') or 'A room'


def when(moment, now=None):
    now = time.time() if now is None else now
    if not isinstance(moment, (int, float)) or moment <= 0:
        return 'Earlier'
    form = '%H:%M' if time.localtime(moment)[:3] == time.localtime(now)[:3] else '%-d %b %H:%M'
    if time.localtime(moment).tm_year != time.localtime(now).tm_year:
        form = '%-d %b %Y'
    return time.strftime(form, time.localtime(moment))


def play_detail(play, now=None):
    """Who started it first, then what it was and when."""
    words = play_history.MARK_WORDS.get(play.get('mark'), '')
    if play.get('mark') == 'other' and play.get('by'):
        words = 'Chosen by %s' % play['by']
    if play.get('mark') == 'station' and play.get('station'):
        words = 'Played by %s' % play['station']
    parts = [words, play.get('artist'), play.get('room') if play.get('title') else None, when(play.get('at'), now)]
    if play.get('corrected'):
        parts.append('corrected by you')
    return ' · '.join(part for part in parts if part)


def preference_detail(row):
    kind = 'Artist' if row.get('kind') == 'artist' else 'Genre'
    count = int(row.get('plays') or 0)
    chosen = 'chosen %d time%s' % (count, '' if count == 1 else 's')
    if row.get('verdict') == 'remove':
        return '%s · removed by you · %s' % (kind, chosen)
    if row.get('verdict') == 'keep':
        return '%s · kept by you · %s' % (kind, chosen)
    return '%s · %s' % (kind, chosen)


def preference_actions(row):
    """(button label, verdict to send) for one preference."""
    if row.get('verdict') == 'remove':
        return [('Restore', 'clear')]
    if row.get('verdict') == 'keep':
        return [('Stop keeping', 'clear'), ('Remove', 'remove')]
    return [('Keep', 'keep'), ('Remove', 'remove')]


def _request(action, args=None):
    return session_client.request(action, args or {}, timeout=3)


def load():
    return _request('preferences.list'), _request('history.list', {'limit': SHOWN_PLAYS})


class HistoryPage:
    """Builds the page inside `dialog` (a PreferencesDialog: its run, toast and push_page are used)."""

    def __init__(self, dialog):
        self.dialog = dialog
        self.rows = {'preferences': [], 'plays': []}
        self.page = Adw.PreferencesPage(title='What you played')
        self.preferences = Adw.PreferencesGroup(title='From what you chose', description=PREFERENCES_NOTE)
        self.plays = Adw.PreferencesGroup(title='Plays', description=EMPTY_PLAYS)
        self.page.add(self.preferences)
        self.page.add(self.plays)
        dialog.push_page(self.page, 'What you played')
        self.reload()

    def reload(self):
        self.dialog.run(load, self.show)

    def show(self, result):
        preferences, plays = result
        self.fill('preferences', self.preferences,
                  [self.preference_row(row) for row in preferences.get('preferences') or []], EMPTY_PREFERENCES)
        self.plays.set_description(summary(plays.get('counts')))
        self.fill('plays', self.plays, [self.play_row(play) for play in plays.get('plays') or []], None)

    def fill(self, name, group, rows, empty):
        for row in self.rows[name]:
            group.remove(row)
        if not rows and empty:
            rows = [Adw.ActionRow(title=empty, activatable=False)]
        for row in rows:
            group.add(row)
        self.rows[name] = rows

    def send(self, action, args, notice):
        def done(_result):
            self.dialog.toast(notice)
            self.reload()
        self.dialog.run(lambda: _request(action, args), done)

    def preference_row(self, item):
        row = Adw.ActionRow(title=item['name'], subtitle=preference_detail(item), activatable=False)
        row.set_use_markup(False)
        if not item.get('active'):
            row.add_css_class('dim-label')
        for label, verdict in preference_actions(item):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.set_tooltip_text('%s %s' % (label, item['name']))
            notice = {'keep': 'Keeping %s', 'remove': 'Removed %s from your preferences',
                      'clear': '%s follows your history again'}[verdict] % item['name']
            button.connect('clicked', lambda *_, verdict=verdict, notice=notice: self.send(
                'preferences.correct', {'key': item['key'], 'verdict': verdict}, notice))
            row.add_suffix(button)
        return row

    def play_row(self, play):
        row = Adw.ActionRow(title=play_title(play), subtitle=play_detail(play), activatable=False)
        row.set_use_markup(False)
        marks = Gtk.DropDown.new_from_strings(MARK_CHOICES)
        marks.set_valign(Gtk.Align.CENTER)
        marks.set_selected(play_history.MARKS.index(play['mark']))
        marks.set_tooltip_text('Who started this play')
        marks.update_property([Gtk.AccessibleProperty.LABEL], ['Who started %s' % play_title(play)])

        def chosen(dropdown, _param):
            mark = play_history.MARKS[dropdown.get_selected()]
            if mark != play['mark']:
                self.send('history.mark', {'id': play['id'], 'mark': mark},
                          'Marked as %s' % play_history.MARK_WORDS[mark].lower())
        marks.connect('notify::selected', chosen)
        row.add_suffix(marks)
        forget = Gtk.Button(label='Forget', valign=Gtk.Align.CENTER)
        forget.set_tooltip_text('Forget this play of %s' % play_title(play))
        forget.connect('clicked', lambda *_: self.send('history.forget', {'id': play['id']}, 'That play is forgotten'))
        row.add_suffix(forget)
        return row
