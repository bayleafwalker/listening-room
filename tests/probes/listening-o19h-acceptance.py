"""O19H acceptance in the real window: the History page's marks and corrections, taste, "From what you chose".

Written by the independent acceptance author from docs/plans/listening-room-history.md (criteria 16 and 17, and the
room rule of criterion 2), before the implementation. It reuses the harness of the first window probe (everything above
the "scenarios" marker of listening-next-acceptance.py: the real controller over the fake backend, the session test
double, the widget oracles). Run under private Xvfb and D-Bus by `scripts/listening-dev.sh acceptance OUT o19h`. Nothing
reaches the network or the desktop session.

Reads by meaning where the plan leaves the layout open:
  * A play's row on History is the largest ancestor of the mapped label whose text is exactly the play's name that holds
    no other fixture play's name. Its words are every label text inside it.
  * A row's controls are the buttons inside it, plus the buttons inside the popover of any menu button inside it
    (the app's "More actions for ..." menus), read by their label.
  * An artist's row in the taste section is the largest ancestor of a button labelled "Not my taste" or "Restore" that
    holds exactly one such button; it belongs to the artist whose name is among its words.
  * The "From what you chose" section is the smallest ancestor of the mapped label with exactly that text that holds a
    fixture name; with no such ancestor the section is empty.
  * "Sent" is the session test double's command log (what `session_client.request` was asked).
Limits are author-set: 2 s for a correction to show, 1.5 s for a page to settle.

NOT EXERCISED here: a play started over MCP (the unit oracles' SomeoneElse runs the real service and link; here a play
becomes "someone else" by correction), the name of the client on a someone-else row (criterion 16 states it; it needs a
link), keyboard-only operation, and the screen reader wire (the O16A probe's subject).

Writes OUTPUT/o19h-acceptance.json (judged by acceptance_verdict.py against expected/o19h.checks). Ends with
"N passed, M failed".
"""
from pathlib import Path

_HARNESS = Path(__file__).with_name('listening-next-acceptance.py')
_TEXT = _HARNESS.read_text()
exec(compile(_TEXT[:_TEXT.index('# ---------------------------------------------------------------- scenarios')], str(_HARNESS), 'exec'), globals())

MARK_WORDS = {'chosen': 'You chose', 'station': 'Station', 'someone_else': 'Someone else'}
CORRECTIONS = {'chosen': 'I chose this', 'station': 'A station played this', 'someone_else': 'Someone else chose this'}
TASTE_TITLE, CHOSEN_TITLE = 'Inferred from what you chose', 'From what you chose'
SHOWN_S, SETTLE_S = 2., 1.5


def piece(identity, name, artist):
    return {'provider': 'jellyfin', 'id': identity, 'type': 'Audio', 'name': name, 'artist': artist, 'album': 'Probe album'}


FIRST = piece('probe-c1', 'Probe chosen piece', 'Probe Quartet')
SECOND = piece('probe-c2', 'Probe second choice', 'Probe Singer')
PICKS = [piece('probe-s%d' % n, 'Probe station piece %d' % n, 'Probe Ensemble') for n in (1, 2, 3)]
FIXTURE_NAMES = [FIRST['name'], SECOND['name']] + [p['name'] for p in PICKS]
queue = patch('online_services.jellyfin_queue', return_value=copy.deepcopy(PICKS))
queue.start()


# ------------------------------------------------------------------------------------------------ helpers

def session(action, arguments=None):
    """The session's answer, or None with the refusal in LAST_ERROR (a build without O19H has no such action)."""
    global LAST_ERROR
    try:
        LAST_ERROR = ''
        return service.execute(action, arguments or {})
    except Exception as error:
        LAST_ERROR = '%s: %s' % (action, error)
        return None


LAST_ERROR = ''


def plays():
    answer = session('history.list')
    return answer.get('plays') if isinstance(answer, dict) and isinstance(answer.get('plays'), list) else None


def play_of(name):
    return next((p for p in plays() or [] if p.get('name') == name), None)


def taste():
    answer = session('taste.list')
    return answer if isinstance(answer, dict) else {}


def wait_for(condition, limit, tick=.1):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if condition():
            return True
        pump(tick)
    return bool(condition())


def mapped_labels(root, text):
    return [w for w in walk(root) if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_text() == text]


def words(widget):
    """The row's own words: its label texts, without the labels of its buttons and menus."""
    return ' · '.join(w.get_text() for w in walk(widget) if isinstance(w, Gtk.Label)
                      and not any(isinstance(a, (Gtk.Button, Gtk.Popover)) for a in ancestors(w)))


def holds(widget, names):
    inside = {w.get_text() for w in walk(widget) if isinstance(w, Gtk.Label)}
    return [name for name in names if name in inside]


def page_of(widget):
    """The page a widget is on: its ancestor that is a direct child of the nearest stack (the window when there is none)."""
    page = widget
    for ancestor in ancestors(widget):
        if isinstance(ancestor, (Gtk.Stack, Adw.ViewStack)):
            return page
        page = ancestor
    return page


def history_page(window):
    """The pushed History page: the page that holds the mapped "Back to Music" control."""
    back = [w for w in named(window, 'Back to Music') if w.get_mapped()]
    return page_of(back[0]) if back else None


def play_row(window, name):
    page = history_page(window)
    found = mapped_labels(page, name) if page is not None else []
    if not found:
        return None
    row = found[0]
    for ancestor in ancestors(found[0]):
        # A row ends where its list begins: at the box whose children are the rows (it holds other rows' controls too).
        if ancestor is page or holds(ancestor, FIXTURE_NAMES) != [name] or not row_like(ancestor, row):
            break
        row = ancestor
    return row


def row_like(ancestor, inner):
    """False once `ancestor` holds a button outside `inner` that is a taste control or a section heading's worth of
    other rows: a play's row never holds "Not my taste" or "Restore"."""
    return not any(isinstance(w, Gtk.Button) and (w.get_label() or '') in ('Not my taste', 'Restore') for w in walk(ancestor))


def row_controls(row):
    """{label: button} of the row's own buttons and of the buttons in its menus."""
    found = {}
    for widget in walk(row):
        if isinstance(widget, Gtk.MenuButton):
            popover = widget.get_popover()
            for item in (walk(popover.get_child()) if popover is not None and popover.get_child() is not None else []):
                if isinstance(item, Gtk.Button):
                    found.setdefault(item.get_label() or ' '.join(texts(item)), item)
        elif isinstance(widget, Gtk.Button):
            found.setdefault(widget.get_label() or ' '.join(texts(widget)), widget)
    return found


def top_of(widget, window):
    ok, bounds = widget.compute_bounds(window)
    return bounds.get_y() if ok else None


def taste_rows(window):
    """{artist words: (row, button label)} for every mapped Not my taste / Restore button."""
    rows = []
    page = history_page(window)
    buttons = [w for w in (walk(page) if page is not None else []) if isinstance(w, Gtk.Button) and w.get_mapped()
               and (w.get_label() or ' '.join(texts(w))) in ('Not my taste', 'Restore')]
    for button in buttons:
        row = button
        for ancestor in ancestors(button):
            if (ancestor is page or len([b for b in buttons if b is ancestor or b.is_ancestor(ancestor)]) != 1
                    or holds(ancestor, FIXTURE_NAMES) or mapped_labels(ancestor, TASTE_TITLE)):
                break
            row = ancestor
        rows.append((words(row), button))
    return rows


def taste_button(window, artist):
    found = [button for text, button in taste_rows(window) if artist in text]
    return found[0] if len(found) == 1 else None


def chosen_section(window):
    """The fixture names listed under "From what you chose" on the page showing, or None when the title is not shown."""
    titles = mapped_labels(window, CHOSEN_TITLE)
    if not titles:
        return None
    for ancestor in ancestors(titles[0]):
        if isinstance(ancestor, (Gtk.Window, Gtk.Stack, Adw.ViewStack)):
            break
        listed = [name for name in holds(ancestor, FIXTURE_NAMES) if any(w.get_mapped() for w in mapped_labels(ancestor, name))]
        if listed:
            return listed
    return []


def open_listen(window):
    goto(window, 'listen')
    pump(SETTLE_S)
    back = one(window, 'Back to Music')
    if back is not None and back.get_mapped():
        click(back)
        pump(SETTLE_S)


def history_links(window):
    """Buttons labelled History that are not a scope chip (the Listen scopes are a toggle group)."""
    return [w for w in walk(window) if isinstance(w, Gtk.Button) and not isinstance(w, (Gtk.ToggleButton, Gtk.MenuButton))
            and shown(w) and ' '.join(texts(w)) == 'Played'
            and not any(isinstance(a, getattr(Adw, 'ToggleGroup', ())) for a in ancestors(w))]


def open_history(window):
    open_listen(window)
    for button in history_links(window):
        click(button)
        pump(SETTLE_S)
        if history_page(window) is not None:
            return True
    return False


def sent_since(mark, action):
    return [arguments for name, arguments in COMMANDS[mark:] if name == action]


def choose(item):
    controller.dispatch('online', {'service': 'jellyfin', 'item': copy.deepcopy(item)})
    settle()


def track_ends():
    backend.media = {'eof_reached': True}
    controller.refresh()
    settle()


def now_playing():
    music = (controller.active or {}).get('music') or {}
    return (music.get('reference') or {}).get('name') or music.get('name')


# ------------------------------------------------------------------------------------------------ scenarios

def scenario(fn):
    try:
        fn()
    except Exception:
        traceback.print_exc()
        check(fn.__name__ + ' (scenario crashed)', False, traceback.format_exc()[-700:])
        try:
            close_windows()
        except Exception:
            pass


def s_only_a_choice():
    leave_all()
    choose(FIRST)
    check('P0 the fixture\'s chosen library piece is playing (probe premise)', now_playing() == FIRST['name'], repr(now_playing()))
    listed = plays()
    check('S1 the session lists the play as chosen (history.list)',
          bool(listed) and [(p.get('name'), p.get('mark')) for p in listed] == [(FIRST['name'], 'chosen')], repr(listed or LAST_ERROR))
    window = launch()
    open_listen(window)
    section = chosen_section(window)
    check('F1 Music shows a "From what you chose" section that lists the chosen piece', section == [FIRST['name']], repr(section))
    opened = open_history(window)
    row = play_row(window, FIRST['name'])
    check('H1 with only a chosen play, a Played link on Music opens the Played page and the play is on it',
          opened and row is not None and MARK_WORDS['chosen'] in words(row), repr((opened, row is not None and words(row)[:120])))


def s_history_and_taste():
    close_windows()
    saved = controller.dispatch('station.save', {'station': {'name': 'Probe station', 'end_policy': 'stop', 'sources': [
        {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': 'probe-album', 'type': 'MusicAlbum', 'name': 'Probe album'}}]}})['station']
    controller.dispatch('station.start', {'id': saved['id']})
    settle()
    station_first = now_playing()
    track_ends()
    station_second = now_playing()
    choose(SECOND)
    check('P1 the station played two of its pieces and the second choice is playing (probe premise)',
          station_first in [p['name'] for p in PICKS] and station_second in [p['name'] for p in PICKS]
          and station_first != station_second and now_playing() == SECOND['name'], repr((station_first, station_second, now_playing())))
    expected = [(SECOND['name'], 'chosen'), (station_second, 'station'), (station_first, 'station'), (FIRST['name'], 'chosen')]
    listed = plays()
    check('S2 the session marks the station\'s pieces station and the listener\'s picks chosen, newest first',
          bool(listed) and [(p.get('name'), p.get('mark')) for p in listed] == expected, repr(listed and [(p.get('name'), p.get('mark')) for p in listed] or LAST_ERROR))
    feature = bool(listed)
    window = launch()
    on_history = open_history(window)
    rows = {name: play_row(window, name) for name, _ in expected}
    tops = [top_of(rows[name], window) if rows[name] is not None else None for name, _ in expected]
    check('H2 Played lists every play by name, newest at the top',
          on_history and all(top is not None for top in tops) and tops == sorted(tops) and len(set(tops)) == len(tops), repr(tops))
    wrong = [(name, mark, words(rows[name])[:120] if rows[name] is not None else None) for name, mark in expected
             if rows[name] is None or MARK_WORDS[mark] not in words(rows[name])
             or any(other in words(rows[name]) for key, other in MARK_WORDS.items() if key != mark)]
    check('H3 each row says who chose it: "You chose", "Station" or "Someone else", and only that one', not wrong and feature, repr(wrong[:2]))
    check('H3b a station row names its station', rows[station_first] is not None and 'Probe station' in words(rows[station_first]),
          repr(rows[station_first] is not None and words(rows[station_first])[:120]))
    offered = {name: sorted(label for label in row_controls(rows[name]) if label in CORRECTIONS.values()) if rows[name] is not None else None
               for name, _ in expected}
    should = {name: sorted(label for key, label in CORRECTIONS.items() if key != mark) for name, mark in expected}
    check('H5 each row offers exactly the two other marks as corrections ("I chose this", "A station played this", "Someone else chose this")',
          offered == should, repr({name: offered[name] for name in offered if offered[name] != should[name]}))

    # ---- taste
    heading = mapped_labels(window, TASTE_TITLE)
    artists = taste_rows(window)
    check('T1 Played has a section "%s" listing Probe Quartet and Probe Singer, each with "Not my taste", and no station artist' % TASTE_TITLE,
          bool(heading) and sorted(label for _, b in artists for label in [b.get_label() or ' '.join(texts(b))]) == ['Not my taste'] * 2
          and taste_button(window, 'Probe Quartet') is not None and taste_button(window, 'Probe Singer') is not None
          and not any('Probe Ensemble' in text for text, _ in artists), repr([text[:80] for text, _ in artists]))
    mark = len(COMMANDS)
    button = taste_button(window, 'Probe Singer')
    if button is not None:
        click(button)
    removed = wait_for(lambda: any(a.get('removed') for a in taste().get('artists') or [] if a.get('name') == 'Probe Singer'), SHOWN_S)
    check('T2 "Not my taste" sends taste.correct and the session removes the artist',
          removed and any(a.get('removed') is True for a in sent_since(mark, 'taste.correct')), repr(sent_since(mark, 'taste.correct') or LAST_ERROR))
    restore = wait_for(lambda: taste_button(window, 'Probe Singer') is not None
                       and (taste_button(window, 'Probe Singer').get_label() or '') == 'Restore', SHOWN_S)
    check('T3 the removed artist stays listed, now with "Restore"', restore, repr([text[:80] for text, _ in taste_rows(window)]))
    open_listen(window)
    section = chosen_section(window)
    check('F2 "From what you chose" drops the removed artist\'s piece and keeps the other, with no station piece',
          section == [FIRST['name']], repr(section))
    on_history = open_history(window)
    button = taste_button(window, 'Probe Singer')
    if button is not None and (button.get_label() or '') == 'Restore':
        click(button)
    back = wait_for(lambda: any(a.get('removed') is False for a in taste().get('artists') or [] if a.get('name') == 'Probe Singer'), SHOWN_S)
    check('T4 "Restore" brings the artist back', back and removed, repr(taste().get('artists') or LAST_ERROR))

    # ---- correcting a mark
    rows = {name: play_row(window, name) for name, _ in expected}
    target = play_of(FIRST['name']) or {}
    control = row_controls(rows[FIRST['name']]).get(CORRECTIONS['someone_else']) if rows[FIRST['name']] is not None else None
    mark = len(COMMANDS)
    if control is not None:
        click(control)
    changed = wait_for(lambda: (play_of(FIRST['name']) or {}).get('mark') == 'someone_else', SHOWN_S)
    sent = sent_since(mark, 'history.correct')
    check('H6 "Someone else chose this" sends history.correct for that play and the session changes its mark',
          changed and any(a.get('id') == target.get('id') and a.get('mark') == 'someone_else' for a in sent), repr(sent or LAST_ERROR))
    shown_change = wait_for(lambda: play_row(window, FIRST['name']) is not None
                            and MARK_WORDS['someone_else'] in words(play_row(window, FIRST['name']))
                            and MARK_WORDS['chosen'] not in words(play_row(window, FIRST['name'])), SHOWN_S)
    check('H7 the row shows the new mark within 2 s', shown_change and changed,
          repr(play_row(window, FIRST['name']) is not None and words(play_row(window, FIRST['name']))[:120]))
    row = play_row(window, FIRST['name'])
    check('H4 a corrected row says it was corrected', changed and row is not None and 'corrected' in words(row).lower(),
          repr(row is not None and words(row)[:120]))
    check('T5 the taste section follows the correction: Probe Quartet has no chosen play left and is no longer listed',
          changed and wait_for(lambda: taste_button(window, 'Probe Quartet') is None and taste_button(window, 'Probe Singer') is not None, SHOWN_S),
          repr([text[:80] for text, _ in taste_rows(window)]))
    for play in plays() or []:
        if play.get('mark') == 'chosen':
            session('history.correct', {'id': play['id'], 'mark': 'station'})
    open_listen(window)
    section = chosen_section(window)
    check('F3 with no chosen play left, "From what you chose" lists nothing (or is not shown)',
          feature and changed and not section, repr(section))


def s_room():
    leave_all()
    before = plays()
    backend.calls.clear()
    enter_room('midnight-library')
    started = any(call[0] == 'start_music' for call in backend.calls)
    check('P2 entering Midnight library started the room\'s own music (probe premise)', started, repr(backend.calls[:4]))
    after = plays()
    new = (after or [])[:len(after or []) - len(before or [])]
    check('R1 the room\'s own music is one play marked station, not the listener\'s choice',
          started and before is not None and len(new) == 1 and new[0].get('mark') == 'station' and new[0].get('by') is None,
          repr(new or LAST_ERROR))
    names = [entry.get('name') for entry in taste().get('from_chosen') or []]
    check('R2 it adds nothing to "From what you chose"', started and after is not None and (new[0].get('name') if new else '') not in names, repr(names))


def main():
    build_app()
    selected = [x for x in args.only.split(',') if x]
    for fn in [f for f in (s_only_a_choice, s_history_and_taste, s_room) if not selected or f.__name__ in selected]:
        print('==', fn.__name__, flush=True)
        before = len(RESULTS)
        scenario(fn)
        crashed = any('(scenario crashed)' in r['criterion'] for r in RESULTS[before:])
        check('C %s ran its checks without crashing' % fn.__name__, not crashed)
    close_windows()


try:
    main()
except Exception:
    traceback.print_exc()
    check('acceptance run completed', False, traceback.format_exc()[-600:])
finally:
    (output / 'o19h-acceptance.json').write_text(json.dumps(RESULTS, indent=2))
    failed = [r for r in RESULTS if not r['pass']]
    print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
    os._exit(1 if failed else 0)
