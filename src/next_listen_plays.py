"""Listen's play history: who picked each play, the taste taken from the chosen ones, and "From what I chose".

docs/plans/listening-room-history.md fixes the words. The functions at the top turn plays and taste (the session's
``history.list`` and ``taste.list``) into rows, so the wording is testable without a display. The mixin adds them to
Listen's History page and a shelf to its index. A correction sends ``history.correct`` or ``taste.correct``; nothing
here starts or changes playback, and the page asks the session only while it is showing.
"""
import time

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

import next_station
from next_widgets import label

MARK_WORDS = {'chosen': 'You chose', 'station': 'Station', 'someone_else': 'Someone else'}
CORRECTIONS = {'chosen': 'I chose this', 'station': 'A station played this', 'someone_else': 'Someone else chose this'}
TASTE_TITLE, CHOSEN_TITLE = 'Inferred from what you chose', 'From what I chose'
TASTE_NOTE = ('The artists of the plays you chose yourself. What a station or a room picked, and what someone else '
              'started, never counts.')
NO_TASTE = 'Nothing yet. An artist appears here when you choose something by them.'
NO_CHOSEN = 'Nothing you chose yourself yet. Stations and rooms picked what played.'
SHOWN_PLAYS = 200
SHOWN_CHOSEN = 6


def play_name(play):
    return play.get('name') or 'Untitled'


def play_detail(play, now):
    """Who picked it first, in the plan's words, then what and when."""
    mark = play.get('mark')
    parts = [MARK_WORDS.get(mark, '')]
    if mark == 'station' and play.get('station'):
        parts.append(play['station'])
    if mark == 'someone_else' and play.get('by'):
        parts.append(play['by'])
    parts += [play.get('artist'), next_station.when_words(play.get('time'), now)]
    if play.get('corrected'):
        parts.append('corrected by %s' % play['corrected_by'] if play.get('corrected_by') else 'corrected')
    return ' · '.join(part for part in parts if part)


def corrections(play):
    """[(label, mark)]: the two marks the play does not carry."""
    return [(words, mark) for mark, words in CORRECTIONS.items() if mark != play.get('mark')]


def artist_detail(artist):
    count = int(artist.get('plays') or 0)
    words = '%d chosen play%s' % (count, '' if count == 1 else 's')
    return 'Removed by you · ' + words if artist.get('removed') else words


def chosen_entries(summary, limit=SHOWN_CHOSEN):
    """Rows for the "From what I chose" shelf, from the snapshot's history summary."""
    items = (summary or {}).get('from_chosen')
    return [{'kind': 'chosen', 'name': play_name(item), 'detail': item.get('artist') or ''}
            for item in (items if isinstance(items, list) else [])[:limit] if isinstance(item, dict)]


class PlaysMixin:
    """For ListenPage: uses its window, snapshot, stack, row, section, link_button and menu_button."""

    def init_plays(self):
        self.plays_data = None        # (plays, taste) as last answered
        self.plays_sig = None         # what the page shows
        self.plays_revision = None    # the history revision the answer was asked at
        self.plays_loading = False

    def build_plays(self, column):
        """The History page's plays and taste, above the station runs."""
        self.plays_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        column.append(self.plays_body)
        taste = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=14)
        taste.append(label(TASTE_TITLE, ['listen-title']))
        taste.append(label(TASTE_NOTE, ['section-note'], wrap=True))
        self.taste_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        taste.append(self.taste_body)
        column.append(taste)
        self.runs_title = label('Station runs', ['listen-title'])
        self.runs_title.set_margin_top(14)
        column.append(self.runs_title)

    def history_summary(self):
        summary = (self.snapshot or {}).get('history')
        return summary if isinstance(summary, dict) else {}

    def chosen_shelf(self):
        summary = self.history_summary()
        if self.mode == 'ambience' or not summary.get('total'):
            return None
        return self.section(CHOSEN_TITLE, chosen_entries(summary), trailing=self.link_button('History', self.show_history),
                            note=None if summary.get('from_chosen') else NO_CHOSEN)

    def refresh_plays(self, force=False):
        """Ask the session again when the History page shows and the history moved."""
        if self.stack.get_visible_child_name() != 'history':
            return
        revision = self.history_summary().get('revision')
        if not force and self.plays_data is not None and revision == self.plays_revision:
            return
        if self.plays_loading:
            return
        self.plays_loading, self.plays_revision = True, revision
        answer = {}

        def failed(_message):
            self.plays_loading = False

        def got_taste(taste):
            self.plays_loading = False
            self.plays_data = (answer.get('plays') or [], taste if isinstance(taste, dict) else {})
            self.render_plays()
            if self.history_summary().get('revision') != self.plays_revision:
                self.refresh_plays()

        def got_plays(result):
            answer.update(result if isinstance(result, dict) else {})
            self.window.command('taste.list', {}, done=got_taste, failed=failed)
        self.window.command('history.list', {'limit': SHOWN_PLAYS}, done=got_plays, failed=failed)

    def render_plays(self):
        if self.closed or self.plays_data is None:
            return
        plays, taste = self.plays_data
        artists = [artist for artist in taste.get('artists') or [] if isinstance(artist, dict)]
        signature = (plays, artists, int(time.time() // 3600))
        if signature == self.plays_sig:
            return
        self.plays_sig = signature
        self.rebuilds['plays'] += 1
        now = time.time()
        for body in (self.plays_body, self.taste_body):
            child = body.get_first_child()
            while child:
                following = child.get_next_sibling()
                body.remove(child)
                child = following
        if not plays:
            self.plays_body.append(label('Nothing has played yet.', ['section-note'], wrap=True))
        for play in plays:
            if isinstance(play, dict):
                self.plays_body.append(self.play_row(play, now))
        if not artists:
            self.taste_body.append(label(NO_TASTE, ['section-note'], wrap=True))
        for artist in artists:
            self.taste_body.append(self.artist_row(artist))

    def play_row(self, play, now):
        menu = [(words, lambda mark=mark: self.correct_play(play, mark)) for words, mark in corrections(play)]
        return self.row({'kind': 'play', 'name': play_name(play), 'detail': play_detail(play, now), 'menu': menu})

    def artist_row(self, artist):
        removed = bool(artist.get('removed'))
        words = 'Restore' if removed else 'Not my taste'
        return self.row({'kind': 'artist', 'name': artist.get('name') or 'Unknown artist', 'detail': artist_detail(artist),
                         'dim': removed, 'action': (words, lambda: self.correct_artist(artist, not removed))})

    def correct_play(self, play, mark):
        return self.window.command('history.correct', {'id': play.get('id'), 'mark': mark},
                                   done=lambda _result: self.refresh_plays(force=True))

    def correct_artist(self, artist, removed):
        return self.window.command('taste.correct', {'id': artist.get('id'), 'removed': removed},
                                   done=lambda _result: self.refresh_plays(force=True))
