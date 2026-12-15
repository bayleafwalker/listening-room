"""Independent acceptance oracles for XMAS (Christmas rooms: Advent window, Jouluaatto, Blue hour).

Owned by the XMAS acceptance author, written from docs/plans/listening-room-christmas-rooms.md and the XMAS design
set (concepts.md, integration.md), not from an implementation. Criteria numbers are the plan's.

Three kinds of test live here:
* PREMISES and the acceptance revision R1 (classes Premises, PinnedSuites): pass on main and must keep passing.
* PRODUCT checks, one class per room and concern (Advent*, Jouluaatto*, BlueHour*) plus the shared mechanism
  (SeasonMechanism, Doorway, Records). A room that has not landed FAILS with "NOT IMPLEMENTED YET (XMAS): <room> ...",
  never with an error, so a gate per room is read straight from the run (the plan's "Acceptance gates per room").
* LOOP checks (*Loop): read the built scene loops; they skip when LISTENING_HUB_ASSETS is not set (the package
  checkPhase), and run under scripts/listening-dev.sh test.

The clock is always pinned with LISTENING_HOURS_AT (the product's own knob, read by room_hours at call time). Nothing
reaches the network (tests/netguard.py); sessions run on the session test double in a temporary HOME.

What the checks bind in the product is the plan's section "What the oracles bind". Author-set numbers are the plan's
section "Author-set numbers"; each constant below names its criterion.
"""
import ast
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
PLAN = ROOT / 'docs/plans/listening-room-christmas-rooms.md'
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(TESTS))

NOT_YET = 'NOT IMPLEMENTED YET (XMAS): '

JUNE = '2026-06-21T13:00:00+03:00 Europe/Helsinki'
IN_SEASON = '2026-12-20T18:00:00+02:00 Europe/Helsinki'
YEAR_ROUND = ('midnight-library', 'night-drive', 'northern-quiet', 'velvet-circuit', 'after-hours', 'atomic-lounge',
              'finnish-discoveries', 'wizard-valley', 'long-chant')       # written out, not read from the product
ADVENT, JOULU, BLUE = 'advent-window', 'jouluaatto', 'blue-hour-snow'
CHRISTMAS = (ADVENT, JOULU, BLUE)
NAMES = {ADVENT: 'Advent window', JOULU: 'Jouluaatto', BLUE: 'Blue hour'}

# The verified stream list of concepts.md (2026-12-11).
STREAMS = {
    'somafm-christmas-lounge': 'https://somafm.com/christmas.pls',
    'somafm-jolly-soul': 'https://somafm.com/jollysoul.pls',
    '181fm-christmas-soundtracks': 'https://listen.181fm.com/181-xsoundtrax_128k.mp3',
    '181fm-christmas-classics': 'https://listen.181fm.com/181-xtraditional_128k.mp3',
    'yle-radio-suomi': 'https://icecast.live.yle.fi/radio/YleRS/icecast.audio',
    'yle-klassinen': 'https://icecast.live.yle.fi/radio/YleKlassinen/icecast.audio',
}
OPTIONAL_STREAMS = {'yle-vega': 'https://icecast.live.yle.fi/radio/YleVega/icecast.audio'}

PLATE_MAX_BYTES = 900_000           # criterion 12
ROOM_MAX_BYTES = 1_000_000          # criterion 12: plate, masks, tuning
ASPECT_TOLERANCE = .01              # criterion 12: 16:9 within 1 %
EFFECT_KINDS = (2, 4)               # criterion 14: kinds of motion (a kind may have several rects, one per lamp)
MAX_RECTS = 12                      # criterion 14: existing rooms use 2-10 rects
FLICKER_RISE = .05                  # criterion 14: a 5 % swing of a rect's mean luminance is a rise
OPEN_SHARE = {'interior': (.02, .35), 'outdoor': (.35, 1.)}     # criterion 15
LIGHT_ZONES_MAX = .15               # criterion 17 (O14L's derived-zone bound)
NIGHT_DARKER = .08                  # criterion 18
FOCAL_OVER_MEAN = 1.5               # criterion 18 (existing rooms are not bound by it; one measures 1.41)
DUSK_TINT = 2.                      # criterion 18: dusk's tint moves the mean RGB by 2/255 or more
CONTRAST_MIN = 4.5                  # criterion 20
DELTA_E_MIN = 5.                    # criterion 20
DESCRIPTION_MAX = 600               # criterion 21
SETTLE_S = 10.

FORBIDDEN_COPY = r'(?i)festive|magical|cosy vibes|!'
FORBIDDEN_PROMPT = (r'(?i)\bin the style of\b|santa|joulupukki|tonttu|rudolph|coca|disney|pixar|ghibli|moomin|'
                    r'kinkade|larsson|marvel|lego|starbucks|ikea|\blogo\b|trademark')
# Revision R3 (2026-12-11): a prompt recorded verbatim may name a forbidden term only to exclude it. A negation opens
# an exclusion that runs to the end of its clause (; . : or a line end) and is closed early by any word that turns
# the clause back into a request (with, featuring, but, except, an article, ...). An 'Avoid:' line is a negation.
NEGATION = re.compile(r'(?i)\b(?:no|without|avoid|not|never|nor)\b')
REQUEST_AGAIN = re.compile(r'(?i)\b(?:with|featuring|feature|showing|show|shows|include|includes|including|depict|'
                           r'depicting|paint|painted|add|but|except|instead|plus|a|an|the)\b')


def requested_terms(prompt):
    """The forbidden terms (FORBIDDEN_PROMPT) a prompt asks for: every match outside an exclusion clause."""
    excused = []
    for clause in re.finditer(r'[^;.:\n]+', prompt):
        text, start = clause.group(), clause.start()
        negation = NEGATION.search(text)
        if not negation:
            continue
        again = REQUEST_AGAIN.search(text, negation.end())
        excused.append((start + negation.start(), start + (again.start() if again else len(text))))
    for line in re.finditer(r'(?im)^avoid:([^;.:\n]*)', prompt):
        tail = line.group(1)
        again = REQUEST_AGAIN.search(tail)
        excused.append((line.start(1), line.start(1) + (again.start() if again else len(tail))))
    return [m.group() for m in re.finditer(FORBIDDEN_PROMPT, prompt)
            if not any(a <= m.start() and m.end() <= b for a, b in excused)]


def prompt_records(path):
    """(room id, file, asset) for every asset of a prompts-*.json, in either shape the repository uses: a list of
    assets that carry room_id (prompts-interiors.json) or a dict keyed by room id (prompts-exteriors.json)."""
    assets = json.loads(path.read_text()).get('assets', [])
    if isinstance(assets, dict):
        return [(room, asset.get('file'), asset) for room, asset in assets.items()]
    return [(asset.get('room_id'), asset.get('file'), asset) for asset in assets]

def pin(value):
    return mock.patch.dict(os.environ, {'LISTENING_HOURS_AT': value})


def helsinki(stamp):
    return stamp + ' Europe/Helsinki'


def offered(when):
    """The ids rooms() offers at `when` (a LISTENING_HOURS_AT value)."""
    import room_catalogue
    with pin(when):
        return [room['id'] for room in room_catalogue.rooms()]


def recipe(room_id):
    import room_catalogue
    return next((r for r in room_catalogue.RECIPES if r.get('id') == room_id), None)


def catalogue_sources():
    data = json.loads((SOURCE / 'catalogue.json').read_text())
    items = data.get('sources', data) if isinstance(data, dict) else data
    return {item['id']: item for item in items if isinstance(item, dict) and 'id' in item}


# -- colour (criterion 20) -------------------------------------------------------------------------------------

def _linear(channel):
    channel /= 255.
    return channel / 12.92 if channel <= .03928 else ((channel + .055) / 1.055) ** 2.4


def _rgb(hex_colour):
    return [int(hex_colour[i:i + 2], 16) for i in (1, 3, 5)]


def luminance(hex_colour):
    r, g, b = (_linear(c) for c in _rgb(hex_colour))
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + .05) / (low + .05)


def lab(hex_colour):
    r, g, b = (_linear(c) for c in _rgb(hex_colour))
    x = (.4124 * r + .3576 * g + .1805 * b) / .95047
    y = .2126 * r + .7152 * g + .0722 * b
    z = (.0193 * r + .1192 * g + .9505 * b) / 1.08883
    f = (lambda t: t ** (1 / 3) if t > .008856 else 7.787 * t + 16 / 116)
    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def delta_e(a, b):
    return sum((p - q) ** 2 for p, q in zip(lab(a), lab(b))) ** .5


# -- session (criteria 7, 8) -----------------------------------------------------------------------------------

class Session:
    """The real controller on the session test double, in a private folder (as tests/test_listening_uxq_l_oracles)."""

    def __init__(self, test):
        import room_session
        import session_service
        from test_listening_session import FakeBackend
        self.tmp = tempfile.TemporaryDirectory(prefix='xmas-session-')
        test.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.backend = FakeBackend()
        self.controller = room_session.Controller(self.backend, Path(self.tmp.name) / 'desk')
        self.controller._home_action = lambda *_: None
        self.controller._route_preferred = lambda: None
        test.addCleanup(self.controller.close)
        self.service = session_service.Service(self.controller)

    def snapshot(self):
        return self.service.execute('inspect', {})

    def settle(self, done, seconds=SETTLE_S):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if done() and not self.controller.transition:
                return True
            time.sleep(.05)
        return bool(done())

    def enter(self, **args):
        """(error text or '', the snapshot after the attempt settled)."""
        errors_before = dict(self.controller.errors)
        try:
            self.service.execute('enter', args)
        except Exception as error:      # noqa: BLE001 - the refusal itself is what is judged
            return str(error), self.snapshot()
        self.settle(lambda: self.snapshot().get('active') or self.controller.errors != errors_before)
        snapshot = self.snapshot()
        new = [str(v) for k, v in self.controller.errors.items() if errors_before.get(k) != v and v]
        return ' '.join(new), snapshot


def active_room(snapshot):
    active = snapshot.get('active') or {}
    return active.get('room_id') or active.get('id')


# ============================================================================================ premises and R1

class PromptCheck(unittest.TestCase):
    """Revision R3: controls for criterion 29's prompt check. Exclusions pass; any request still fails."""

    def test_exclusions_are_not_requests(self):
        for prompt in ('Constraints: no Santa, Joulupukki, tonttu or elf figures; no flags',
                       'no logos, brands, watermarks, mascots, characters, copyrighted or trademarked designs',
                       'Avoid: snowfall, people, faces, characters, Moomin-like figures, branded food',
                       'Avoid: lit candle flames, snowfall, Santa, elves, reindeer characters, snowmen with faces',
                       'paint it without Disney influence', 'it must not look like Ghibli or Pixar'):
            with self.subTest(prompt=prompt):
                self.assertEqual(requested_terms(prompt), [])

    def test_requests_still_fail(self):
        for prompt, term in (('A cosy room with Santa by the stove', 'Santa'),
                             ('Painted in the style of Kinkade', 'in the style of'),
                             ('no snowfall; Santa waves from the lane', 'Santa'),
                             ('no snowfall, but a Joulupukki at the window', 'Joulupukki'),
                             ('without people, featuring Rudolph on the roof', 'Rudolph'),
                             ('no people except a tonttu', 'tonttu'),
                             ('no snow and a Coca-Cola truck', 'Coca'),
                             ('Santa, but no snow', 'Santa'),
                             ('Avoid: clutter. Style: Ghibli watercolour', 'Ghibli'),
                             ('Avoid: clutter, the Moomin look', 'Moomin'),
                             ('Subject: a Disney castle\nAvoid: snowfall', 'Disney')):
            with self.subTest(prompt=prompt):
                self.assertIn(term.lower(), [t.lower() for t in requested_terms(prompt)])

    def test_both_record_shapes_are_read(self):
        found = {}
        for path in sorted((SOURCE / 'artwork').glob('prompts-*.json')):
            for room, file, asset in prompt_records(path):
                self.assertIsInstance(asset, dict, path.name)
                found[room] = file
        self.assertEqual(found.get('northern-quiet'), 'northern-quiet.jpg')     # dict shape (prompts-exteriors.json)
        self.assertIn('midnight-library', found)                                # list shape (prompts-interiors.json)


class Premises(unittest.TestCase):
    """What the oracles and the probe stand on; these pass on main."""

    def test_plan_has_forty_numbered_criteria_and_the_decisions(self):
        text = PLAN.read_text()
        self.assertEqual(len(re.findall(r'(?m)^\d+\. \*\*', text)), 40, 'forty numbered criteria')
        for decision in ('D1', 'D2', 'D3', 'D4'):
            self.assertIn('**%s ' % decision, text)
        self.assertIn('## Acceptance revisions', text)

    def test_the_nine_year_round_rooms_are_offered_in_june(self):
        self.assertEqual([i for i in offered(JUNE) if i in YEAR_ROUND], list(YEAR_ROUND))

    def test_the_verified_existing_source_is_in_the_catalogue(self):
        self.assertEqual(catalogue_sources()['yle-klassinen']['url'], STREAMS['yle-klassinen'])

    def test_room_hours_reads_the_pin_at_call_time(self):
        import room_hours
        with pin(IN_SEASON):
            self.assertEqual(room_hours.state()['season'], 'winter')
        with pin(JUNE):
            self.assertEqual(room_hours.state()['season'], 'summer')


class PinnedSuites(unittest.TestCase):
    """Criterion 11, acceptance revision R1: every suite run by tests/run_suites.py sees the June pin unless the caller
    set one, so the room lists of O13W, O16A and O16R do not depend on the build date."""

    def run_copy(self, environment):
        with tempfile.TemporaryDirectory(prefix='xmas-r1-') as folder:
            shutil.copy(TESTS / 'run_suites.py', folder)
            shutil.copy(TESTS / 'netguard.py', folder)
            Path(folder, 'suites-manual.txt').write_text('# none\n')
            report = Path(folder) / 'seen.json'
            Path(folder, 'test_listening_seen.py').write_text(
                'import json, os\nopen(%r, "w").write(json.dumps(os.environ.get("LISTENING_HOURS_AT")))\n' % str(report))
            env = {k: v for k, v in os.environ.items() if k != 'LISTENING_HOURS_AT'}
            env.update(environment)
            result = subprocess.run([sys.executable, str(Path(folder) / 'run_suites.py')], env=env,
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout[-500:] + result.stderr[-500:])
            return json.loads(report.read_text())

    def test_an_unset_clock_is_pinned_to_june(self):
        self.assertEqual(self.run_copy({}), JUNE, 'R1: run_suites.py pins LISTENING_HOURS_AT for every suite')

    def test_a_caller_pin_wins(self):
        self.assertEqual(self.run_copy({'LISTENING_HOURS_AT': IN_SEASON}), IN_SEASON)

    def test_empty_still_means_the_real_clock(self):
        self.assertEqual(self.run_copy({'LISTENING_HOURS_AT': ''}), '')

    def test_the_probes_use_the_same_pin(self):
        self.assertIn(JUNE, (TESTS / 'probes/o6_env.py').read_text())
        self.assertIn(JUNE, (ROOT / 'scripts/listening-dev.sh').read_text())


# ============================================================================================ season (1-6)

ADVENT_EDGES = [   # (LISTENING_HOURS_AT, offered?) for a room whose window is Advent Sunday to 6 January
    (helsinki('2026-11-28T23:59:59+02:00'), False), (helsinki('2026-11-29T00:00:00+02:00'), True),
    (helsinki('2026-12-11T12:00:00+02:00'), True), (helsinki('2026-12-24T12:00:00+02:00'), True),
    (helsinki('2027-01-06T23:59:59+02:00'), True), (helsinki('2027-01-07T00:00:00+02:00'), False),
]
ADVENT_YEARS = [
    (helsinki('2027-11-27T12:00:00+02:00'), False), (helsinki('2027-11-28T00:00:00+02:00'), True),
    (helsinki('2028-12-02T23:59:59+02:00'), False), (helsinki('2028-12-03T00:00:00+02:00'), True),
    (helsinki('2025-11-29T12:00:00+02:00'), False), (helsinki('2025-11-30T00:00:00+02:00'), True),
    (helsinki('2026-01-03T12:00:00+02:00'), True), (helsinki('2026-03-15T12:00:00+02:00'), False), (JUNE, False),
]
ADVENT_ZONES = [
    ('2026-11-29T04:30:00+00:00 America/New_York', False), ('2026-11-29T05:30:00+00:00 America/New_York', True),
    ('2027-01-07T04:30:00+00:00 America/New_York', True), ('2027-01-07T05:30:00+00:00 America/New_York', False),
    ('2026-11-28T11:30:00+00:00 Pacific/Auckland', True),
    ('2026-11-29T00:30:00+02:00', True), ('2026-11-28T23:30:00+02:00', False),
    ('2026-11-29T00:30:00+02:00 Not/AZone', True), ('2026-11-28T23:30:00+02:00 Not/AZone', False),
]
BLUE_EDGES = [
    (helsinki('2026-11-30T23:59:59+02:00'), False), (helsinki('2026-12-01T00:00:00+02:00'), True),
    (helsinki('2027-01-06T23:59:59+02:00'), True), (helsinki('2027-11-30T12:00:00+02:00'), False),
    (helsinki('2027-12-01T00:00:00+02:00'), True), (JUNE, False),
    ('2026-12-01T04:30:00+00:00 America/New_York', False), ('2026-12-01T05:30:00+00:00 America/New_York', True),
]
BLUE_ENDS = {   # criterion 39 / D2: the declared end decides these
    'epiphany': [(helsinki('2027-01-07T00:00:00+02:00'), False), (helsinki('2027-02-15T12:00:00+02:00'), False)],
    'february': [(helsinki('2027-01-07T00:00:00+02:00'), True), (helsinki('2027-02-28T23:59:59+02:00'), True),
                 (helsinki('2027-03-01T00:00:00+02:00'), False), (helsinki('2028-02-29T12:00:00+02:00'), True),
                 (helsinki('2028-03-01T00:00:00+02:00'), False)],
}


class RoomCase(unittest.TestCase):
    ROOM = None

    def require(self):
        found = recipe(self.ROOM)
        if not found:
            self.fail(NOT_YET + '%s is not a room in room_catalogue.RECIPES' % self.ROOM)
        return found

    def judge_pins(self, table):
        self.require()
        wrong = []
        for when, expected in table:
            ids = offered(when)
            if ids.count(self.ROOM) != (1 if expected else 0):
                wrong.append('%s: offered %d times, expected %s' % (when, ids.count(self.ROOM), 'once' if expected else 'never'))
        if wrong:
            self.fail(NOT_YET + '%s season: ' % self.ROOM + '; '.join(wrong))


class SeasonChecks:
    EDGES = ADVENT_EDGES

    def test_offered_in_season_only(self):
        self.judge_pins([(IN_SEASON, True), (JUNE, False)])

    def test_edges(self):
        self.judge_pins(self.EDGES)

    def test_time_zones(self):
        self.judge_pins(self.ZONES)

    def test_known_all_year(self):
        found = self.require()
        self.assertIn('season', found, '%s declares its season window (integration.md 1.1)' % self.ROOM)


class AdventSeason(SeasonChecks, RoomCase):
    ROOM, ZONES = ADVENT, ADVENT_ZONES

    def test_advent_every_year(self):
        self.judge_pins(ADVENT_YEARS)


class JouluaattoSeason(SeasonChecks, RoomCase):
    ROOM, ZONES = JOULU, ADVENT_ZONES

    def test_advent_every_year(self):
        self.judge_pins(ADVENT_YEARS)


class BlueHourSeason(SeasonChecks, RoomCase):
    ROOM, EDGES, ZONES = BLUE, BLUE_EDGES, []

    def end(self):
        to = str((self.require().get('season') or {}).get('to', ''))
        if to == '01-06':
            return 'epiphany'
        if to.startswith('02-'):
            return 'february'
        self.fail('criterion 39: Blue hour ends on 6 January or the last day of February, not %r' % to)

    def test_its_own_end(self):
        self.judge_pins(BLUE_ENDS[self.end()])

    def test_after_epiphany_it_plays_classical(self):
        if self.end() != 'february':
            return
        import room_catalogue
        with pin(helsinki('2027-01-20T18:00:00+02:00')):
            room = next((r for r in room_catalogue.rooms() if r['id'] == BLUE), {})
        self.assertEqual(room.get('source_id'), 'yle-klassinen', 'criterion 39: from 7 January Blue hour plays Yle Klassinen')
        self.assertNotRegex(room.get('description', '') + room.get('subtitle', ''), r'(?i)christmas soundtracks',
                            'criterion 39: the card no longer names the Christmas channel')


class SeasonMechanism(unittest.TestCase):
    """Criteria 1, 5, 6: the season machinery on its own (needs no painting)."""

    def baseline(self, when=IN_SEASON):
        return [i for i in offered(when) if i not in CHRISTMAS]

    def with_extra(self, season, when=IN_SEASON):
        import room_catalogue
        extra = {'id': 'xmas-probe-room', 'name': 'Probe room', 'subtitle': 'A probe', 'source_id': 'somafm-drone-zone',
                 'view_ids': ('room-northern-quiet',), 'description': 'A probe room.', 'tags': ['probe']}
        if season is not ...:
            extra['season'] = season
        records, raised = [], None
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        root.addHandler(handler)
        stderr = io.StringIO()
        try:
            with mock.patch.object(room_catalogue, 'RECIPES', tuple(room_catalogue.RECIPES) + (extra,)), \
                    contextlib.redirect_stderr(stderr), pin(when):
                before = list(room_catalogue.RECIPES)
                try:
                    ids = [r['id'] for r in room_catalogue.rooms()]
                except Exception as error:      # noqa: BLE001
                    ids, raised = None, error
                unchanged = list(room_catalogue.RECIPES) == before
        finally:
            root.removeHandler(handler)
        lines = [r for r in records if r.levelno >= logging.WARNING and 'xmas-probe-room' in r.getMessage()]
        lines += [l for l in stderr.getvalue().splitlines() if 'xmas-probe-room' in l]
        return ids, raised, lines, unchanged

    def test_year_round_rooms_unchanged(self):
        self.assertEqual(self.baseline(JUNE), list(YEAR_ROUND))
        self.assertEqual([i for i in offered(IN_SEASON) if i in YEAR_ROUND], list(YEAR_ROUND),
                         'criterion 1: in season the nine keep their order')

    def test_a_recipe_without_season_is_year_round(self):
        ids, raised, _, _ = self.with_extra(..., when=JUNE)
        self.assertIsNone(raised)
        self.assertIn('xmas-probe-room', ids)

    def test_a_valid_window_is_honoured(self):
        ids, raised, _, _ = self.with_extra({'from': 'advent', 'to': '01-06'}, when=JUNE)
        self.assertIsNone(raised, 'criterion 5: rooms() raised %r' % raised)
        if 'xmas-probe-room' in ids:
            self.fail(NOT_YET + 'rooms() offers a recipe with season advent..01-06 in June')
        ids, _, _, _ = self.with_extra({'from': 'advent', 'to': '01-06'}, when=IN_SEASON)
        self.assertIn('xmas-probe-room', ids, 'a recipe in its window is offered')

    def test_malformed_seasons_are_never_offered_and_never_fatal(self):
        bad = [{'from': 'advent', 'to': '13-40'}, {'from': 'easter', 'to': '01-06'}, {'from': '12-01'},
               {'from': '02-30', 'to': '03-01'}, {'from': 12, 'to': 106}, 'advent', ['12-01', '01-06'],
               {'from': '', 'to': ''}, {'from': 'advent', 'to': None}]
        problems = []
        for season in bad:
            for when in (IN_SEASON, JUNE):
                ids, raised, lines, unchanged = self.with_extra(season, when)
                if raised is not None:
                    problems.append('%r at %s: rooms() raised %r' % (season, when[:10], raised))
                    continue
                if 'xmas-probe-room' in ids:
                    problems.append(NOT_YET + '%r at %s: the room is offered' % (season, when[:10]))
                if [i for i in ids if i != 'xmas-probe-room' and i not in CHRISTMAS] != self.baseline(when):
                    problems.append('%r at %s: other rooms changed' % (season, when[:10]))
                if not lines:
                    problems.append(NOT_YET + '%r at %s: nothing logged naming the room' % (season, when[:10]))
                if len(lines) > 1:
                    problems.append('%r at %s: %d log lines for one rooms() call' % (season, when[:10], len(lines)))
                if not unchanged:
                    problems.append('%r: RECIPES was modified' % (season,))
        if problems and all(p.startswith(NOT_YET) for p in problems):
            self.fail(NOT_YET + 'criterion 5: ' + '; '.join(p[len(NOT_YET):] for p in problems))
        self.assertEqual(problems, [], 'criterion 5')

    def test_midnight_in_one_process(self):
        """Criterion 6: rooms() answers by the new date at once, in the same process."""
        if not recipe(ADVENT):
            self.fail(NOT_YET + 'advent-window is not a room in room_catalogue.RECIPES')
        before = offered(helsinki('2027-01-06T23:59:30+02:00'))
        after = offered(helsinki('2027-01-07T00:00:30+02:00'))
        again = offered(helsinki('2027-01-06T23:59:30+02:00'))
        self.assertIn(ADVENT, before, NOT_YET + 'Advent window is offered at 23:59:30 on 6 January')
        self.assertNotIn(ADVENT, after, NOT_YET + 'Advent window is gone at 00:00:30 on 7 January, without a restart')
        self.assertEqual(before, again, 'the answer follows the clock both ways (no cached result)')


# ============================================================================================ entry and saved (7-9)

RETURN_DATE = r'(?i)\b{d}\s*(?:st|nd|rd|th)?\s+(?:of\s+)?{m}|\b{m}\s+{d}\b|\b{d}\.\s*{n}\.'


def names_day(text, day, month_name, month_number):
    short = month_name[:3]
    pattern = RETURN_DATE.format(d=day, m='(?:%s|%s)' % (month_name, short), n=month_number)
    return re.search(pattern, text or '') is not None


class EntryChecks:
    RETURNS = ()      # (refused at, (day, month name, month number) it returns)

    def test_refused_out_of_season(self):
        self.require()
        problems = []
        for when, (day, month, number) in self.RETURNS:
            with pin(when):
                session = Session(self)
                error, snapshot = session.enter(room_id=self.ROOM)
                started = [c for c in session.backend.calls if c[0].startswith('start_')]
            label = when[:10]
            if active_room(snapshot) == self.ROOM or started:
                problems.append('%s: the room was entered or something started (%r)' % (label, started))
            if not error:
                problems.append('%s: no refusal was given' % label)
                continue
            if re.search(r'(?i)not found', error):
                problems.append('%s: says %r instead of when the room returns' % (label, error))
            if NAMES[self.ROOM].lower() not in error.lower():
                problems.append('%s: %r does not name the room' % (label, error))
            if not names_day(error, day, month, number):
                problems.append('%s: %r does not name the day it returns (%s %s)' % (label, error, day, month))
        if problems:
            self.fail(NOT_YET + 'criterion 7: ' + '; '.join(problems))

    def test_entered_in_season(self):
        self.require()
        with pin(IN_SEASON):
            session = Session(self)
            error, snapshot = session.enter(room_id=self.ROOM)
        self.assertEqual(active_room(snapshot), self.ROOM, 'in season the room is entered (%r)' % error)

    def test_saved_room_survives(self):
        """Criterion 8 at the session: saved in season; out of season still listed, unchanged and enterable."""
        self.require()
        with pin(IN_SEASON):
            session = Session(self)
            error, snapshot = session.enter(room_id=self.ROOM)
            self.assertEqual(active_room(snapshot), self.ROOM, 'premise: the room is entered in season (%r)' % error)
            session.service.execute('save', {'name': 'My %s' % NAMES[self.ROOM]})
            session.settle(lambda: any(v.get('room_id') == self.ROOM for v in session.controller.variants()))
            saved = next((v for v in session.controller.variants() if v.get('room_id') == self.ROOM), None)
            self.assertIsNotNone(saved, 'premise: a room saved from %s' % self.ROOM)
            copy = json.dumps(saved, sort_keys=True)
        with pin(JUNE):
            later = next((v for v in session.controller.variants() if v['id'] == saved['id']), None)
            self.assertIsNotNone(later, 'the saved room is still listed out of season')
            self.assertEqual(json.dumps(later, sort_keys=True), copy, 'its stored recipe is unchanged')
            session.service.execute('leave', {})
            session.settle(lambda: not session.snapshot().get('active'))
            session.backend.calls.clear()
            error, snapshot = session.enter(variant_id=saved['id'])
            self.assertEqual((snapshot.get('active') or {}).get('id'), saved['id'],
                             'out of season the saved room is entered (%r)' % error)
            self.assertIn(('start_music', saved['music']['source_id']), session.backend.calls)


class AdventEntry(EntryChecks, RoomCase):
    ROOM = ADVENT
    RETURNS = [(JUNE, (29, 'November', 11)), (helsinki('2027-01-07T00:00:30+02:00'), (28, 'November', 11))]


class JouluaattoEntry(EntryChecks, RoomCase):
    ROOM = JOULU
    RETURNS = [(JUNE, (29, 'November', 11)), (helsinki('2027-01-07T00:00:30+02:00'), (28, 'November', 11))]


class BlueHourEntry(EntryChecks, RoomCase):
    ROOM = BLUE
    RETURNS = [(JUNE, (1, 'December', 12)), (helsinki('2027-03-02T12:00:00+02:00'), (1, 'December', 12))]


class YearChecks:
    """Criterion 9."""

    def test_phone_commands_never_list_it(self):
        self.require()
        import online_services
        with tempfile.TemporaryDirectory() as home:
            tool = Path(home) / '.local/bin/listening-roomctl'
            tool.parent.mkdir(parents=True)
            tool.write_text('#!/bin/sh\n')
            tool.chmod(0o755)
            for when in (IN_SEASON, JUNE):
                with pin(when), mock.patch.object(Path, 'home', return_value=Path(home)):
                    commands = online_services.remote_commands()
                listed = [k for k in commands if k.endswith('-' + self.ROOM)]
                self.assertEqual(listed, [], 'criterion 9: phone commands list %s at %s' % (self.ROOM, when[:10]))
                for room_id in YEAR_ROUND:
                    self.assertIn('listening-room-enter-' + room_id, commands)

    def test_score_and_known_out_of_season(self):
        self.require()
        import atmosphere_catalogue
        with pin(JUNE):
            scores = [item['id'] for item in atmosphere_catalogue.scores()]
        self.assertTrue(any(self.ROOM in s for s in scores), 'criterion 9: the room\'s score is listed out of season')


class AdventYear(YearChecks, RoomCase):
    ROOM = ADVENT


class JouluaattoYear(YearChecks, RoomCase):
    ROOM = JOULU


class BlueHourYear(YearChecks, RoomCase):
    ROOM = BLUE


class ImportOutOfSeason(RoomCase):
    """Criteria 9 and 27: `scene-import --room` works for a Christmas room out of season; in season the imported scene
    is the room's view and has no snow without a sky map. Reuses O13W's sandbox (synthetic release, real roomctl)."""
    ROOM = ADVENT

    def test_scene_import_room_in_and_out_of_season(self):
        self.require()
        import test_listening_o13w_oracles as o13w
        o13w.Base.setUpClass()
        self.addCleanup(o13w.Base.tearDownClass)
        box = o13w.Sandbox(self)
        box.env['LISTENING_HOURS_AT'] = JUNE
        release, _ = box.release(o13w.Base.master)
        result = box.import_(release, o13w.Base.master, '--room', self.ROOM)
        self.assertEqual(result.returncode, 0, 'criterion 9: out of season the import is accepted: ' + result.stderr[-400:])
        box.env['LISTENING_HOURS_AT'] = IN_SEASON
        rooms, _ = box.view()
        mine = next((r for r in rooms if r['id'] == self.ROOM), None)
        self.assertIsNotNone(mine, 'in season the room is offered')
        self.assertTrue(str(mine.get('view_id', '')).startswith('scene-'), 'criterion 27: the imported scene is the view')
        code = 'import json, room_weather; print(json.dumps(room_weather.maps_for(%r) is None))' % mine['view_id']
        answer = o13w.run([sys.executable, '-c', code], env=box.env)
        self.assertEqual(answer.stdout.strip().splitlines()[-1:], ['true'],
                         'criterion 27: a scene without sky.png gets no weather maps')


# ============================================================================================ doorway (10, 36)

DOORWAY = {   # label: (pin, what the proposal must be)
    'dec20-night': (helsinki('2026-12-20T18:00:00+02:00'), 'christmas'),
    'dec20-dusk': (helsinki('2026-12-20T15:30:00+02:00'), 'christmas'),
    'dec23-evening': (helsinki('2026-12-23T20:00:00+02:00'), JOULU),
    'dec24-evening': (helsinki('2026-12-24T17:00:00+02:00'), JOULU),
    'dec26-evening': (helsinki('2026-12-26T19:00:00+02:00'), JOULU),
    'dec27-evening': (helsinki('2026-12-27T19:00:00+02:00'), 'not-' + JOULU),
    'june': (JUNE, 'year-round'),
    'nov28-evening': (helsinki('2026-11-28T20:00:00+02:00'), 'year-round'),
    'jan07-evening': (helsinki('2027-01-07T18:00:00+02:00'), 'not-' + ADVENT + ',' + JOULU + ',' + BLUE),
    'jan15-evening': (helsinki('2027-01-15T18:00:00+02:00'), 'not-' + ADVENT + ',' + JOULU + ',' + BLUE),
    'jan15-sydney': ('2027-01-15T19:00:00+11:00 Australia/Sydney', 'year-round'),
}


class Doorway(unittest.TestCase):
    """Criteria 10 and 36 through `listening-roomctl inspect` (O16R's child process, one per run)."""

    @classmethod
    def setUpClass(cls):
        import test_listening_o16r_oracles as o16r
        cls.reports = o16r.inspect_pins([(label, value[0]) for label, value in DOORWAY.items()])

    def proposal(self, label):
        arrival = (self.reports.get(label) or {}).get('arrival') or {}
        return ((arrival.get('doorway') or {}).get('proposal') or {}).get('room')

    def judge(self, wanted_kinds):
        problems = []
        for label, (when, wanted) in DOORWAY.items():
            if wanted not in wanted_kinds:
                continue
            room = self.proposal(label)
            if wanted == 'christmas':
                if room not in CHRISTMAS or room not in offered(when):
                    problems.append('%s: proposes %r' % (label, room))
            elif room != wanted:
                problems.append('%s: proposes %r, not %s' % (label, room, wanted))
        if problems:
            self.fail(NOT_YET + 'criteria 10/36: ' + '; '.join(problems))

    def test_in_season_evenings_propose_a_christmas_room_offered_then(self):
        """Criterion 10 (Advent window's gate)."""
        self.judge(('christmas',))

    def test_jouluaatto_is_proposed_on_23_to_26_december(self):
        """Criteria 10 and 36 (Jouluaatto's gate)."""
        self.judge((JOULU,))

    def test_never_outside_the_window(self):
        problems = []
        for label, (when, wanted) in DOORWAY.items():
            room = self.proposal(label)
            if room is None:
                problems.append('%s: no proposal' % label)
            elif wanted == 'year-round' and room not in YEAR_ROUND:
                problems.append('%s: proposes %r' % (label, room))
            elif wanted.startswith('not-') and room in wanted[4:].split(','):
                problems.append('%s: proposes %r' % (label, room))
            elif room in CHRISTMAS and room not in offered(when):
                problems.append('%s: proposes %r, which is not offered then' % (label, room))
        self.assertEqual(problems, [], 'criterion 10')


# ============================================================================================ recipes (22, 31, 34, 38)

class RecipeChecks:
    SOURCE_ID = None
    ALTERNATIVES = ()
    LEAD = None

    def test_recipe(self):
        found = self.require()
        self.assertEqual(found.get('name'), NAMES[self.ROOM])
        views = tuple(found.get('view_ids') or ())
        self.assertEqual(views[:1], ('room-' + self.ROOM,), 'the room\'s own painting is its first view')
        self.assertGreaterEqual(len(views), 2, 'a year-round view follows (criterion 26)')
        self.assertIn('christmas', [t.lower() for t in found.get('tags', [])])
        for field in ('name', 'subtitle', 'description'):
            self.assertNotRegex(found.get(field, ''), FORBIDDEN_COPY, 'criterion 22: %s' % field)

    def test_sources_are_the_verified_streams(self):
        self.require()
        sources = catalogue_sources()
        problems = []
        for source_id in (self.SOURCE_ID,) + tuple(self.ALTERNATIVES):
            item = sources.get(source_id)
            if not item:
                problems.append('%s is not in catalogue.json' % source_id)
            elif item.get('url') != STREAMS[source_id] or item.get('kind') != 'radio':
                problems.append('%s: %r %r' % (source_id, item.get('kind'), item.get('url')))
            elif not str(item.get('website', '')).startswith('https://'):
                problems.append('%s has no https website' % source_id)
        for source_id, url in OPTIONAL_STREAMS.items():
            if source_id in sources and sources[source_id].get('url') != url:
                problems.append('%s: %r' % (source_id, sources[source_id].get('url')))
        if problems:
            self.fail(NOT_YET + '; '.join(problems))

    def test_plays_its_source(self):
        self.require()
        import room_catalogue
        for when, source_id in self.PLAYS:
            with pin(when):
                room = next((r for r in room_catalogue.rooms() if r['id'] == self.ROOM), {})
            self.assertEqual(room.get('source_id'), source_id, '%s at %s' % (self.ROOM, when[:10]))
            self.assertTrue(room.get('available'), 'the source exists in the catalogue')


class AdventRecipe(RecipeChecks, RoomCase):
    ROOM, SOURCE_ID, ALTERNATIVES = ADVENT, 'somafm-christmas-lounge', ('somafm-jolly-soul',)
    PLAYS = [(IN_SEASON, 'somafm-christmas-lounge')]

    def test_season_is_advent_to_epiphany(self):
        self.assertEqual(self.require().get('season', {}).get('from'), 'advent')
        self.assertEqual(self.require().get('season', {}).get('to'), '01-06')


class JouluaattoRecipe(RecipeChecks, RoomCase):
    ROOM, SOURCE_ID, ALTERNATIVES = JOULU, 'yle-radio-suomi', ('yle-klassinen',)
    PLAYS = [(helsinki('2026-12-24T12:00:00+02:00'), 'yle-radio-suomi'),
             (helsinki('2026-12-25T20:00:00+02:00'), 'yle-radio-suomi'),
             (helsinki('2026-12-26T23:59:00+02:00'), 'yle-radio-suomi'),
             (helsinki('2026-12-23T23:59:00+02:00'), 'yle-klassinen'),
             (helsinki('2026-12-27T00:01:00+02:00'), 'yle-klassinen'),
             (helsinki('2026-12-01T18:00:00+02:00'), 'yle-klassinen')]


class BlueHourRecipe(RecipeChecks, RoomCase):
    ROOM, SOURCE_ID, ALTERNATIVES = BLUE, '181fm-christmas-soundtracks', ('181fm-christmas-classics',)
    PLAYS = [(IN_SEASON, '181fm-christmas-soundtracks')]

    def test_says_from_181fm(self):
        self.assertRegex(self.require().get('description', ''), r'181\.FM')


# ============================================================================================ scene (12-23, 28, 29)

def light_zones(room_id):
    import test_listening_o14l_oracles as o14l
    return o14l.light_zones(o14l.tuning(room_id))


def raster(polygons, width, height):
    import numpy as np
    from PIL import Image, ImageDraw
    image = Image.new('L', (width, height), 0)
    draw = ImageDraw.Draw(image)
    for polygon in polygons:
        draw.polygon([(x * width, y * height) for x, y in polygon], fill=255)
    return np.asarray(image) > 127


class SceneChecks:
    KIND = 'interior'
    ACCENT = None             # an exact accent when concepts.md fixes one that passes criterion 20
    LEAD = None
    WORDS = ()

    def scene(self):
        self.require()
        import visual_scenes
        found = visual_scenes.SCENES.get('room-' + self.ROOM)
        if not found:
            self.fail(NOT_YET + 'visual_scenes.SCENES has no room-%s' % self.ROOM)
        return found

    def plate(self):
        path = SOURCE / 'artwork' / self.scene()['plate']
        if not path.is_file():
            self.fail(NOT_YET + 'the plate %s is not in src/artwork' % path.name)
        return path

    def painting(self, width=960):
        from PIL import Image
        with Image.open(self.plate()) as image:
            image = image.convert('RGB')
            return image.resize((width, round(width * image.height / image.width)), Image.LANCZOS)

    def test_scene_entry(self):
        found = self.scene()
        for key in ('title', 'accent', 'description', 'motion', 'audio_tone', 'plate', 'effects', 'rigid'):
            self.assertTrue(found.get(key), 'criterion 13: SCENES[room-%s] has %s' % (self.ROOM, key))

    def test_plate_and_budget(self):
        from PIL import Image
        path = self.plate()
        with Image.open(path) as image:
            width, height = image.size
        self.assertGreaterEqual(width, 1440, 'criterion 12: at least 1440 px wide')
        self.assertLess(abs(width / height - 16 / 9) / (16 / 9), ASPECT_TOLERANCE, 'criterion 12: 16:9 (%dx%d)' % (width, height))
        self.assertLessEqual(path.stat().st_size, PLATE_MAX_BYTES, 'criterion 12: plate budget')
        total = path.stat().st_size + sum(p.stat().st_size for p in (
            SOURCE / 'weather' / (self.ROOM + '-open.png'), SOURCE / 'weather' / (self.ROOM + '-depth.png'),
            SOURCE / 'scene_tuning' / (self.ROOM + '.json')) if p.is_file())
        self.assertLessEqual(total, ROOM_MAX_BYTES, 'criterion 12: room budget')

    def test_effects(self):
        effects = self.scene()['effects']
        kinds = sorted({e['kind'] for e in effects})
        self.assertTrue(EFFECT_KINDS[0] <= len(kinds) <= EFFECT_KINDS[1], 'criterion 14: %d kinds of motion %r' % (len(kinds), kinds))
        self.assertLessEqual(len(effects), MAX_RECTS, 'criterion 14: %d effect rectangles' % len(effects))
        known = ('rain', 'mist', 'glint', 'glow', 'water', 'steam', 'fire', 'candle', 'electrical', 'cloud', 'smoke', 'shimmer')
        for effect in effects:
            self.assertIn(effect['kind'], known)       # motion_engine's kinds (motion_engine.py, "Unknown room visual effect")
            x0, y0, x1, y1 = effect['rect']
            self.assertTrue(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1, effect)
        for kind in self.KINDS:
            self.assertIn(kind, kinds, 'criteria 32/35/40: a %s effect' % kind)

    def test_light_zones(self):
        self.scene()
        zones = light_zones(self.ROOM)
        if not zones:
            self.fail(NOT_YET + 'criterion 17: src/scene_tuning/%s.json names no light zone' % self.ROOM)
        width, height = 400, 225
        area = raster([z['polygon'] for z in zones], width, height).mean()
        self.assertLessEqual(area, LIGHT_ZONES_MAX, 'criterion 17: zones cover %.1f %%' % (100 * area))
        warm = [z for z in zones if z['kind'].split('-')[0] in ('candle', 'fire', 'electrical')]
        middle = [z for z in warm if any(.2 <= x <= .8 and .2 <= y <= .8 for x, y in z['polygon'])]
        self.assertTrue(middle, 'criterion 17: a warm zone in the middle 60 %')

    def test_open_air_maps(self):
        self.scene()
        import numpy as np
        from PIL import Image
        import room_weather
        for suffix in ('open', 'depth'):
            path = SOURCE / 'weather' / ('%s-%s.png' % (self.ROOM, suffix))
            if not path.is_file():
                self.fail(NOT_YET + 'criterion 15: src/weather/%s is missing' % path.name)
        rooms_json = json.loads((SOURCE / 'weather/rooms.json').read_text())
        self.assertIn(self.ROOM, rooms_json, 'criterion 15: the masks are derived from rooms.json polygons')
        self.assertIsNotNone(room_weather.maps_for('room-' + self.ROOM))
        with Image.open(SOURCE / 'weather' / (self.ROOM + '-open.png')) as image:
            share = float((np.asarray(image.convert('L')) > 127).mean())
        low, high = OPEN_SHARE[self.KIND]
        self.assertTrue(low <= share <= high, 'criterion 15: open air is %.1f %% of the painting (%s: %d-%d %%)'
                        % (100 * share, self.KIND, 100 * low, 100 * high))

    def test_snow_stays_in_the_open_air_and_shows(self):
        self.test_open_air_maps()
        import numpy as np
        import room_hours
        import test_listening_o20w_oracles as o20w
        image = self.painting()
        width, height = image.size
        # Revision R4 (2026-12-11): judged against the author's hand-drawn reference air mask (O20W's REFERENCE,
        # drawn from the committed painting), as the seam "Author-chosen seams" promised; it was the room's own
        # open map, which can only show that the weather follows the implementer's mask, not that the mask is right.
        if 'air' not in o20w.REFERENCE.get('room-' + self.ROOM, {}):
            self.fail(NOT_YET + 'criterion 15: no reference air mask for room-%s in the O20W oracles' % self.ROOM)
        air = o20w.reference_mask('room-' + self.ROOM, 'air', width, height)
        allowed = o20w.dilate(air, o20w.tolerance_px(width))
        inner = ~o20w.dilate(~air, o20w.tolerance_px(width))
        off = np.asarray(room_hours.compose(image, 'night', None, room_id='room-' + self.ROOM, t=0.))
        outside, counts = 0, []
        times = o20w.sample_times(8)
        for t in times:
            on = np.asarray(room_hours.compose(image, 'night', 'winter', room_id='room-' + self.ROOM, t=float(t)))
            moved = o20w.difference(on, off) > o20w.THRESHOLD
            outside += int((moved & ~allowed).sum())
            d = o20w.detect(on, off)
            ys, xs = np.clip(d['y'].astype(int), 0, height - 1), np.clip(d['x'].astype(int), 0, width - 1)
            counts.append(int((inner[ys, xs] & (d['peak'] >= o20w.VISIBLE_PEAK)).sum()))
        stray = int(3e-5 * int(air.sum()) * len(times))
        self.assertLessEqual(outside, stray, 'criterion 15: %d snow pixels outside the open air (allowed %d)' % (outside, stray))
        self.assertGreaterEqual(float(np.median(counts)), 5, 'criterion 15: visible flakes in the open air %r' % counts)

    def test_the_hour_grades_it_and_the_light_still_reads(self):
        self.scene()
        import numpy as np
        import room_hours
        image = self.painting(640)
        width, height = image.size
        frames = {phase: np.asarray(room_hours.compose(image, phase, None, room_id='room-' + self.ROOM, t=0.), float)
                  for phase in ('night', 'dusk', 'day')}
        lum = {phase: (frame / 255.) @ [.2126, .7152, .0722] for phase, frame in frames.items()}
        mean = {phase: float(value.mean()) for phase, value in lum.items()}
        self.assertLessEqual(mean['night'], (1 - NIGHT_DARKER) * mean['day'], 'criterion 18: night is graded %r' % mean)
        tinted = float(np.abs(frames['dusk'] - frames['day']).mean())
        self.assertGreaterEqual(tinted, DUSK_TINT, 'criterion 18: dusk is graded (mean RGB change %.2f/255)' % tinted)
        warm = [z['polygon'] for z in light_zones(self.ROOM) if z['kind'].split('-')[0] in ('candle', 'fire', 'electrical')]
        if not warm:
            self.fail(NOT_YET + 'criterion 18: no warm light zone to read at night')
        zone = raster(warm, width, height)
        ratio = float(lum['night'][zone].mean()) / max(1e-6, mean['night'])
        self.assertGreaterEqual(ratio, FOCAL_OVER_MEAN, 'criterion 18: at night the warm zones are %.2fx the frame mean' % ratio)

    def test_accent(self):
        import visual_scenes
        accent = self.scene()['accent']
        self.assertRegex(accent, r'^#[0-9a-fA-F]{6}$')
        if self.ACCENT:
            self.assertEqual(accent.lower(), self.ACCENT.lower(), 'concepts.md\'s accent')
        self.assertGreaterEqual(contrast(accent, '#111114'), CONTRAST_MIN, 'criterion 20: dark text on the accent')
        close = {identity: round(delta_e(accent, other['accent']), 1) for identity, other in visual_scenes.SCENES.items()
                 if identity != 'room-' + self.ROOM and re.fullmatch(r'#[0-9a-fA-F]{6}', other.get('accent', ''))
                 and delta_e(accent, other['accent']) < DELTA_E_MIN}
        self.assertEqual(close, {}, 'criterion 20 / D4: %s looks the same as these rooms\' accents (CIE76 dE)' % accent)

    def test_description_for_a_screen_reader(self):
        self.require()
        import accessibility
        import room_catalogue
        import test_listening_o16a_oracles as o16a
        with pin(IN_SEASON):
            room = next((r for r in room_catalogue.rooms() if r['id'] == self.ROOM), None)
            others = {accessibility.describe(r)['description'] for r in room_catalogue.rooms() if r['id'] != self.ROOM}
        self.assertIsNotNone(room, 'in season the room is offered')
        entry = accessibility.describe(room)
        problems = o16a.authored_problems(entry, NAMES[self.ROOM], recipe(self.ROOM).get('description'), others)
        if entry.get('source') != 'authored':
            self.fail(NOT_YET + 'criterion 21: accessibility.AUTHORED has no %s' % self.ROOM)
        self.assertEqual(problems, [], 'criterion 21')
        self.assertLessEqual(len(entry['description']), DESCRIPTION_MAX)
        named = [w for w in self.WORDS if re.search(w, entry['description'], re.I)]
        self.assertGreaterEqual(len(named), 2, 'criterion 21: names what is painted %r' % (self.WORDS,))

    def test_score_and_chime(self):
        self.require()
        import room_score
        import test_listening_o16r_oracles as o16r
        profile = room_score.PROFILES.get(self.ROOM)
        if not profile:
            self.fail(NOT_YET + 'criterion 23: room_score.PROFILES has no %s' % self.ROOM)
        self.assertEqual(profile.get('lead'), self.LEAD, 'criterion 23: concepts.md\'s lead')
        mine = room_score.describe(self.ROOM)['key']
        others = {r: room_score.describe(r)['key'] for r in room_score.PROFILES if r != self.ROOM}
        self.assertNotIn(mine, others.values(), 'criterion 23: a key no other room uses (%s)' % mine)
        with tempfile.TemporaryDirectory(prefix='xmas-chime-') as home:
            for kind in ('arrival', 'closing'):
                out = Path(home) / (kind + '.wav')
                result = subprocess.run([sys.executable, str(SOURCE / 'roomctl.py'), 'chime', kind, '--room', self.ROOM,
                                         '--out', str(out)], env=o16r.sandbox_env(home), capture_output=True, text=True,
                                        timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr[-400:])
                samples, rate = o16r.load_wav(out)
                self.assertEqual(o16r.judge_chime(kind, samples, rate), [], 'criterion 23: %s chime' % kind)

    def test_sound_bed_is_synthesised(self):
        self.require()
        import atmosphere_catalogue
        sounds = {s['id']: s for s in atmosphere_catalogue.SOUNDS}
        recorded = [p.name for p in SOURCE.rglob('*') if p.suffix.lower() in ('.wav', '.flac', '.ogg', '.mp3', '.opus')
                    and re.search(r'(?i)xmas|christmas|joulu|advent|sleigh|bell|snow', p.name)]
        self.assertEqual(recorded, [], 'criterion 28: no recorded sample in the repository')
        for sound_id in sounds:
            if re.search(r'(?i)snow|joulu|advent|kiuas|tupa', sound_id):
                self.assertTrue(sounds[sound_id].get('provenance') or sounds[sound_id].get('description'),
                                'criterion 28: %s records how it is made' % sound_id)

    def test_provenance(self):
        plate = self.plate().name
        records = []
        for path in sorted((SOURCE / 'artwork').glob('prompts-*.json')):
            data = json.loads(path.read_text())
            for room, file, asset in prompt_records(path):
                if room == self.ROOM or file == plate:
                    records.append((path.name, data.get('generation_method') or data.get('method'), asset))
        if not records:
            self.fail(NOT_YET + 'criterion 29: no prompt record for %s in src/artwork/prompts-*.json' % plate)
        _, method, asset = records[0]
        self.assertTrue(method, 'criterion 29: the generation method is recorded')
        self.assertTrue(asset.get('prompt'), 'criterion 29: the prompt is recorded')
        self.assertEqual(requested_terms(asset['prompt']), [],
                         'criterion 29: the prompt asks for a style, brand or character (R3: exclusions are allowed)')
        self.assertIn('CC0', (SOURCE / 'artwork/LICENSE').read_text())

    def test_review_record(self):
        self.scene()
        section = PLAN.read_text().split('## Review records', 1)[1].split('\n## ', 1)[0]
        if self.ROOM not in section:
            self.fail(NOT_YET + 'criteria 12/15/29: the plan has no review record for %s' % self.ROOM)


class AdventScene(SceneChecks, RoomCase):
    ROOM, LEAD = ADVENT, 'glass'
    KINDS = ('candle', 'fire')
    WORDS = (r'window', r'candle', r'stove|fire', r'snow')


class JouluaattoScene(SceneChecks, RoomCase):
    ROOM, LEAD = JOULU, 'bell'
    KINDS = ('candle', 'smoke', 'glow')
    WORDS = (r'himmeli', r'sauna', r'candle', r'window', r'oat')


class BlueHourScene(SceneChecks, RoomCase):
    ROOM, LEAD, KIND, ACCENT = BLUE, 'bell', 'outdoor', '#8FB4DE'
    KINDS = ('candle', 'smoke')
    WORDS = (r'lane', r'lantern', r'snow', r'church', r'house')


class AdventCandles(RoomCase):
    """Criterion 33's premise; the count itself is measured in the window by the probe (AW-33*)."""
    ROOM = ADVENT

    def test_four_candles_are_painted_lit_in_the_still(self):
        found = self.require()
        self.assertTrue(found)
        import visual_scenes
        if 'room-' + ADVENT not in visual_scenes.SCENES:
            self.fail(NOT_YET + 'visual_scenes.SCENES has no room-advent-window')
        candles = [e for e in visual_scenes.SCENES['room-' + ADVENT]['effects'] if e['kind'] == 'candle']
        self.assertTrue(candles, 'criterion 32: the sill candles flicker as a candle effect')


# ============================================================================================ fallback (26)

def rendered_assets():
    """Revision R6: the rendered scene assets this run can see. LISTENING_HUB_ASSETS when the caller set it (the dev
    script, the installed app), else the build's link at ./assets (nix/package.nix links the rendered assets there
    for checkPhase). Never src/assets: the source tree has no rendered scenes."""
    candidates = [os.environ.get('LISTENING_HUB_ASSETS'), ROOT / 'assets', Path.cwd() / 'assets']
    for candidate in candidates:
        if candidate and any(Path(candidate).glob('*.mp4')):
            return Path(candidate)
    return None


class FallbackChecks:
    def test_missing_art_falls_back_with_a_poster(self):
        self.require()
        import ambience
        import room_catalogue
        assets = rendered_assets()
        if assets is None:
            self.fail('criterion 26 needs the rendered scene assets and found none: set LISTENING_HUB_ASSETS (run '
                      'scripts/listening-dev.sh test, which builds .#listening-hub.assets) or link them at ./assets')
        # The views are judged as the app sees them with its rendered assets (R6), whatever this process inherited.
        with mock.patch.object(ambience, 'ASSETS', assets):
            real = ambience.presets()
            without = [dict(p, available=False) if p.get('id') == 'room-' + self.ROOM else p for p in real]
            with pin(IN_SEASON), mock.patch.object(ambience, 'presets', return_value=without):
                room = next((r for r in room_catalogue.rooms() if r['id'] == self.ROOM), None)
        self.assertIsNotNone(room, 'in season the room is offered')
        self.assertNotEqual(room.get('view_id'), 'room-' + self.ROOM, 'criterion 26: the next view is shown')
        self.assertTrue(room.get('view_id'), 'criterion 26: a year-round view is the fallback')
        self.assertTrue(room.get('poster_path') and Path(room['poster_path']).is_file(), 'criterion 26: a poster')


class AdventFallback(FallbackChecks, RoomCase):
    ROOM = ADVENT


class JouluaattoFallback(FallbackChecks, RoomCase):
    ROOM = JOULU


class BlueHourFallback(FallbackChecks, RoomCase):
    ROOM = BLUE


# ============================================================================================ loops (13, 14)

ASSETS = os.environ.get('LISTENING_HUB_ASSETS')


class LoopChecks:
    def assets(self):
        if not ASSETS or not Path(ASSETS).is_dir():
            self.skipTest('needs the built assets (scripts/listening-dev.sh test sets LISTENING_HUB_ASSETS)')
        self.require()
        loop = Path(ASSETS) / ('room-%s.mp4' % self.ROOM)
        if not loop.is_file():
            self.fail(NOT_YET + 'the built assets have no %s' % loop.name)
        return Path(ASSETS)

    def test_validate_vistas(self):
        directory = self.assets()
        import validate_vistas
        import visual_scenes
        only = {'room-' + self.ROOM: visual_scenes.SCENES['room-' + self.ROOM]}
        with mock.patch.object(validate_vistas, 'SCENES', only), contextlib.redirect_stdout(io.StringIO()):
            results = validate_vistas.validate(directory)
        self.assertEqual([r['scene'] for r in results], ['room-' + self.ROOM])

    def test_effects_never_flash(self):
        directory = self.assets()
        import numpy as np
        import test_listening_o14l_oracles as o14l
        import visual_scenes
        width, height = 480, 270
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(directory / ('room-%s.mp4' % self.ROOM)),
                                       '-vf', 'scale=%d:%d' % (width, height), '-f', 'rawvideo', '-pix_fmt', 'gray', '-'])
        frames = np.frombuffer(raw, np.uint8).reshape(-1, height, width).astype(float)
        times = [i / 24. for i in range(len(frames))]
        reports = {}
        for effect in visual_scenes.SCENES['room-' + self.ROOM]['effects']:
            x0, y0, x1, y1 = effect['rect']
            box = frames[:, int(y0 * height):max(int(y0 * height) + 1, int(y1 * height)),
                         int(x0 * width):max(int(x0 * width) + 1, int(x1 * width))]
            series = box.mean(axis=(1, 2))
            rel = list(series / max(1e-6, float(np.median(series))) - 1.)
            report = o14l.flash_report(times, rel, FLICKER_RISE)
            reports[effect['kind'] + str(effect['rect'])] = report
        fast = {k: r['rises_per_s'] for k, r in reports.items() if r['rises_per_s'] > o14l.RISES_PER_S}
        self.assertEqual(fast, {}, 'criterion 14: effects that rise more than 3 times a second: %r' % reports)


class AdventLoop(LoopChecks, RoomCase):
    ROOM = ADVENT


class JouluaattoLoop(LoopChecks, RoomCase):
    ROOM = JOULU


class BlueHourLoop(LoopChecks, RoomCase):
    ROOM = BLUE


# ============================================================================================ records (30)

class Records(unittest.TestCase):
    def changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        sections = re.split(r'(?m)^## ', text)
        return [s for s in sections if s.startswith('[Unreleased]') or re.match(r'\[?2\.(1[5-9]|[2-9]\d)', s)]

    def test_changelog_names_the_rooms_and_their_season(self):
        for room in CHRISTMAS:
            if not any(NAMES[room] in s and re.search(r'(?i)advent|december|season', s) for s in self.changelog()):
                self.fail(NOT_YET + 'criterion 30: CHANGELOG does not describe %s and when it is offered' % NAMES[room])

    def test_readme_mentions_them_as_seasonal(self):
        text = (ROOT / 'README.md').read_text()
        for room in CHRISTMAS:
            if NAMES[room] not in text:
                self.fail(NOT_YET + 'criterion 30: README does not mention %s' % NAMES[room])
        self.assertRegex(text, r'(?i)seasonal|in season|advent')


if __name__ == '__main__':
    unittest.main()
