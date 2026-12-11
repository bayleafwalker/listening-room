"""JQC acceptance in the real Preferences dialog: Quick Connect, server addresses, and failures that are never silent.

Written by the independent acceptance author from docs/plans/listening-room-jellyfin-quick-connect.md (criteria 1-6, 8
and 9), before the implementation. It reuses the harness of the first window probe (everything above the "scenarios"
marker of listening-next-acceptance.py) and the fakes of the unit oracles (tests/test_listening_jqc_oracles.py: a fake
Jellyfin and a fake Home Assistant on loopback). The real `online_services` runs in the probe's temporary HOME. Run
under private Xvfb and D-Bus by `scripts/listening-dev.sh acceptance OUT jqc`. Nothing leaves this machine: the only
names that are not loopback end in `.invalid`, and Twitch is two fixtures.

Reads by meaning (the plan's "What the oracles bind"):
  * A field is the shown entry row with that title; a button is the shown button with exactly that label.
  * Quick Connect's start control is a shown, sensitive button, not labelled "Cancel", whose own label or whose row's
    title contains "Quick Connect".
  * "Beside a control": a shown label that is new after the press, in the control's preferences group, outside any row
    titled "Status". "As a toast": a title handed to `add_toast` of the Preferences dialog or of a toast overlay.
  * A message counts when it is in words (three words of letters, no fixture secret) and has the case's key words.
    Where the plan names none, it must read as a failure (not, could, failed, invalid, ...), so a progress note such as
    "Waiting for Twitch…" does not count. A fixture's own error text (Twitch) is expected as raised.
  * The probe wraps `online_services.jellyfin_quick_connect` to poll every 0.2 s and, in s_expires, to wait 1.5 s.
Limits are author-set: SHOWN_S 3 for a code or a message, SIGNED_S 5 for an approved code to sign in, and a stopped flow
makes no request from STOP_GRACE_S 0.6 after it was stopped (watched for QUIET_S 1.2, six polls).

NOT EXERCISED here: a real Jellyfin and a real SSO approval, keyboard-only operation, the screen reader's reading of the
code, AudioMuse's and the Presenter's pages (the unit oracles cover their addresses), Twitch against Twitch.

Writes OUTPUT/jqc-acceptance.json (judged by acceptance_verdict.py against expected/jqc.checks). Ends with
"N passed, M failed".
"""
from pathlib import Path

_HARNESS = Path(__file__).with_name('listening-next-acceptance.py')
_TEXT = _HARNESS.read_text()
exec(compile(_TEXT[:_TEXT.index('# ---------------------------------------------------------------- scenarios')], str(_HARNESS), 'exec'), globals())

import re  # noqa: E402

import online_services as online  # noqa: E402
import provider_auth  # noqa: E402
import test_listening_jqc_oracles as jqc  # noqa: E402  (the fakes, the fixtures and the readers of saved state)

SHOWN_S, SIGNED_S, STOP_GRACE_S, QUIET_S = 3., 5., .6, 1.2
READY = jqc.READY
WAIT = {'seconds': 60.}
ALL_TOASTS, SEEN = [], set()


class _Kept(list):
    """The toasts since the last press; `clear()` keeps them for the final secret check."""

    def clear(self):
        ALL_TOASTS.extend(self)
        super().clear()


TOASTS = _Kept()
FAKES = []

os.environ.pop('JELLYFIN_TOKEN', None)
os.environ.pop('HOME_ASSISTANT_TOKEN', None)


def _recording(original):
    def add_toast(self, toast):
        TOASTS.append(toast.get_title() or '')
        return original(self, toast)
    return add_toast


Adw.PreferencesDialog.add_toast = _recording(Adw.PreferencesDialog.add_toast)
Adw.ToastOverlay.add_toast = _recording(Adw.ToastOverlay.add_toast)

if callable(getattr(online, 'jellyfin_quick_connect', None)):
    _quick_connect = online.jellyfin_quick_connect

    def _paced(*positional, **named):
        named.update(wait_seconds=WAIT['seconds'], poll_seconds=.2)
        return _quick_connect(*positional, **named)

    online.jellyfin_quick_connect = _paced


class FixtureTwitch:
    """The device sign-in without Twitch. `plan` says which step fails."""
    plan = {'begin': 'fail', 'finish': 'fail'}

    def __init__(self, client_id):
        if not client_id:
            raise provider_auth.AuthError('Enter a valid Twitch application client ID')

    def begin(self):
        if self.plan['begin'] == 'fail':
            raise provider_auth.AuthError('Twitch did not answer the fixture sign-in request')
        return {'url': 'https://www.twitch.tv/activate', 'code': 'FIXTURE1'}

    def finish(self):
        raise provider_auth.AuthError('Twitch refused the fixture device code')

    def cancel(self):
        pass


def _no_saved_twitch():
    raise provider_auth.AuthError('The saved Twitch fixture sign-in could not be validated')


provider_auth.TwitchDeviceLogin = FixtureTwitch
provider_auth.validate_saved_twitch = _no_saved_twitch


# ------------------------------------------------------------------------------------------------ helpers

WINDOW = DIALOG = None


def observe():
    if DIALOG is not None:
        SEEN.update(w.get_text() for w in walk(DIALOG) if isinstance(w, Gtk.Label) and w.get_text())


def wait_for(condition, limit, tick=.1):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        observe()
        if condition():
            return True
        pump(tick)
    observe()
    return bool(condition())


def fresh():
    """A new installation and a new window: nothing saved, nothing open."""
    global WINDOW, DIALOG
    if DIALOG is not None:
        observe()
        try:
            DIALOG.close()
        except Exception:
            pass
        pump(.4)
    close_windows()
    WINDOW = DIALOG = None
    for fake in FAKES:
        fake.stop()
    FAKES.clear()
    jqc.wipe()
    WAIT['seconds'] = 60.


def open_page(service):
    """The service's own page under Preferences > Connections, opened afresh."""
    global WINDOW, DIALOG
    if DIALOG is None:
        WINDOW = launch()
        WINDOW.activate_action('win.preferences', None)
        pump(1.)
        DIALOG = WINDOW.preferences
    else:
        observe()
        DIALOG.pop_subpage()
        pump(.5)
    TOASTS.clear()
    DIALOG.open_connection(service)
    pump(.9)


def field(title):
    return next((w for w in walk(DIALOG) if isinstance(w, Adw.EntryRow) and shown(w) and w.get_title() == title), None)


def fill(**values):
    """Type into the fields; False when one is missing."""
    titles = {'address': 'Server address', 'username': 'Jellyfin username', 'password': 'Jellyfin password',
              'token': 'Access token', 'token_file': 'Private token file', 'client_id': 'Twitch application client ID'}
    found = True
    for key, value in values.items():
        row = field(titles[key])
        if row is None:
            found = False
        else:
            row.set_text(value)
    pump(.2)
    return found


def button(label):
    return button_with_text(DIALOG, label)


def row_title(widget):
    row = next((a for a in ancestors(widget) if isinstance(a, Adw.PreferencesRow)), None)
    return (row.get_title() or '') if row is not None else ''


def quick_button():
    for w in walk(DIALOG):
        if isinstance(w, Gtk.Button) and not isinstance(w, Gtk.MenuButton) and shown(w) and w.get_sensitive():
            label = ' '.join(texts(w))
            if label != 'Cancel' and 'quick connect' in (label + ' ' + row_title(w)).lower():
                return w
    return None


def group_of(widget):
    return next((a for a in ancestors(widget) if isinstance(a, Adw.PreferencesGroup)), None)


def in_status_row(label):
    return any(isinstance(a, Adw.ActionRow) and a.get_title() == 'Status' for a in ancestors(label))


def beside(widget):
    """The words in the control's group, outside a Status row."""
    group = group_of(widget) if widget is not None else None
    if group is None:
        return set()
    return {w.get_text() for w in walk(group) if isinstance(w, Gtk.Label) and shown(w) and w.get_text() and not in_status_row(w)}


def said(messages, case):
    return next((m for m in messages if jqc.in_words(m, case) == ''), None)


def reported(name, control, press, case='any', limit=SHOWN_S):
    """Press, then two checks: the failure is said beside `control()` and as a toast. Returns whether both held."""
    target = control()
    before = beside(target)
    TOASTS.clear()
    if target is not None and press is not None:
        press()
    near = lambda: said(beside(control()) - before, case)   # noqa: E731
    toast = lambda: said(list(TOASTS), case)                 # noqa: E731
    if target is not None and press is not None:
        wait_for(lambda: near() and toast(), limit)
    missing = '' if target is not None and press is not None else 'the control is not on the page; '
    check(name + ': said beside the control', bool(near()) and not missing,
          missing + 'new words there: %r' % sorted(beside(control()) - before)[:4])
    check(name + ': said as a toast', bool(toast()) and not missing, missing + 'toasts: %r' % TOASTS[:4])
    return bool(near() and toast()) and not missing


def press(label):
    """A callable that clicks the button with that label, or None when it is not on the page."""
    found = button(label)
    return (lambda: click(found)) if found is not None else None


def jellyfin(**options):
    fake = jqc.FakeJellyfin(**options)
    FAKES.append(fake)
    return fake


def start_quick(address):
    """Type the address and start Quick Connect. True when the control was there."""
    fill(address=address)
    start = quick_button()
    TOASTS.clear()
    if start is not None:
        click(start)
    return start is not None


def code_shown(fake, number=1):
    return len(fake.codes) >= number and any(fake.codes[number - 1] in text for text in texts(DIALOG))


def quiet(fake):
    """No request arrives once the grace is over."""
    pump(STOP_GRACE_S)
    before = len(fake.log)
    pump(QUIET_S)
    return fake.paths()[before:]


def connections_json():
    path = jqc.state_folders()[0] / 'connections.json'
    return path.read_text() if path.exists() else ''


def saved_address(service):
    return online.config()[service]['endpoint']


# ------------------------------------------------------------------------------------------------ criteria 1 and 5

def s_quick_connect():
    fresh()
    fake = jellyfin()
    open_page('jellyfin')
    check('P0 a new installation: the Jellyfin page has a Server address field and nothing is signed in (probe premise)',
          field('Server address') is not None and not jqc.signed_in_traces() and READY not in texts(DIALOG))
    check('Q1 the Jellyfin page offers Quick Connect', quick_button() is not None)
    started = start_quick(fake.url)
    shown_code = started and wait_for(lambda: code_shown(fake), SHOWN_S)
    check('Q2 with an address typed, starting it shows the code Jellyfin issued within 3 s', shown_code, repr(fake.codes))
    holder = next((w for w in walk(DIALOG) if isinstance(w, Gtk.Label) and shown(w) and fake.codes and fake.codes[0] in w.get_text()), None)
    words = ' · '.join(sorted(beside(holder))) if holder is not None else ''
    check('Q3 beside the code it says where to enter it: Quick Connect, in Jellyfin\'s profile, settings or user menu',
          bool(shown_code and re.search(r'(?i)quick connect', words) and re.search(r'(?i)profile|settings|user menu', words)), words[:300])
    check('Q4 while it waits there is a Cancel button', bool(shown_code and button('Cancel') is not None and button('Cancel').get_sensitive()))
    polling = shown_code and wait_for(lambda: fake.count(jqc.CONNECT) >= 3, SHOWN_S)
    check('Q5 it polls by itself and saves nothing before the code is approved',
          bool(polling) and not jqc.signed_in_traces(), '%d polls, saved: %r' % (fake.count(jqc.CONNECT), jqc.signed_in_traces()))
    before = beside(quick_button() or holder)
    fake.approve()
    signed = bool(shown_code) and wait_for(lambda: jqc.saved()['user_id'] == jqc.USER_ID, SIGNED_S)
    check('Q6 once the code is approved in Jellyfin it signs in by itself within 5 s: the account is saved',
          signed and jqc.saved()['username'] == jqc.SSO_NAME, repr(jqc.saved()))
    faults = jqc.token_faults() if signed else ['not signed in']
    check('Q7 the access token is in the private token file (mode 600) and not in connections.json', not faults, '; '.join(faults))
    told = signed and wait_for(lambda: any(re.search(r'(?i)signed in', t) for t in beside(quick_button() or holder) - before), SHOWN_S)
    check('Q8 the page says it is signed in, beside the Quick Connect controls', bool(told))
    if signed and not wait_for(lambda: online.checks().get('jellyfin', {}).get('state') == 'working', 2.) and button('Test') is not None:
        click(button('Test'))   # the library check may be the page's own or the Test button's
        wait_for(lambda: online.checks().get('jellyfin', {}).get('state') == 'working', SIGNED_S)
    if DIALOG is not None:
        observe()
        DIALOG.pop_subpage()
        pump(.8)
    check('Q9 after the library check, Connections lists Jellyfin as "Signed in · library ready"',
          bool(signed) and READY in texts(DIALOG), repr([t for t in texts(DIALOG) if 'igned' in t or 'checked' in t][:4]))
    wrong = jqc.wire_faults(fake.log)
    check('W1 every request to Jellyfin carried the MediaBrowser Authorization header; none used X-Emby-Token or api_key',
          bool(signed) and not wrong, '; '.join(wrong[:3]))
    stray = jqc.leaks(os.environ['HOME'], jqc.canaries(fake), skip=[jqc.saved()['token_file']])
    check('W2 the secret and the token are in no file but the token file', bool(signed) and not stray, '; '.join(stray[:3]))


# ------------------------------------------------------------------------------------------------ criterion 2

def s_cancel():
    fresh()
    fake = jellyfin()
    open_page('jellyfin')
    waiting = start_quick(fake.url) and wait_for(lambda: code_shown(fake) and fake.count(jqc.CONNECT) >= 2, SHOWN_S)
    check('P1 Quick Connect is waiting with its code shown (probe premise for X1-X5)', waiting)
    cancel = button('Cancel') if waiting else None
    if cancel is not None:
        click(cancel)
    after = quiet(fake) if cancel is not None else ['not cancelled']
    check('X1 Cancel stops the polling: no request from 0.6 s after it', not after, repr(after[:4]))
    check('X2 after Cancel nothing is saved as signed in', cancel is not None and not jqc.signed_in_traces(), repr(jqc.signed_in_traces()))
    again = cancel is not None and quick_button() is not None
    if again:
        click(quick_button())
    second = again and wait_for(lambda: code_shown(fake, 2), SHOWN_S)
    check('X3 after Cancel a new attempt can be started and shows its own new code', bool(second), repr(fake.codes))
    if second:
        wait_for(lambda: fake.polls.get(fake.secrets[1], 0) >= 2, SHOWN_S)
        DIALOG.pop_subpage()
    after = quiet(fake) if second else ['not waiting']
    check('X4 leaving the page stops the polling', not after, repr(after[:4]))
    third = False
    if second:
        open_page('jellyfin')
        third = start_quick(fake.url) and wait_for(lambda: code_shown(fake, 3) and fake.polls.get(fake.secrets[2], 0) >= 2, SHOWN_S)
        if third:
            DIALOG.close()
    after = quiet(fake) if third else ['not waiting']
    check('X5 closing Preferences stops the polling', not after, repr(after[:4]))
    fake.approve()
    pump(1.)
    check('X6 a code approved after its attempt was stopped signs nobody in',
          bool(third) and not jqc.signed_in_traces() and fake.count(jqc.QUICK_AUTH) == 0, repr(jqc.signed_in_traces()))


def s_expires():
    fresh()
    fake = jellyfin()
    open_page('jellyfin')
    WAIT['seconds'] = 1.5
    waiting = start_quick(fake.url) and wait_for(lambda: code_shown(fake), SHOWN_S)
    check('P2 Quick Connect is waiting, with 1.5 s to wait in this scenario (probe premise for E1-E2)', waiting)
    ok = reported('E1 a code nobody approves: the wait ends by itself and says it expired', quick_button if waiting else (lambda: None),
                  (lambda: None) if waiting else None, 'expired', limit=6.)
    after = quiet(fake) if waiting else ['not waiting']
    check('E2 after that it polls no more and nothing is saved', ok and not after and not jqc.signed_in_traces(), repr(after[:4]))


# ------------------------------------------------------------------------------------------------ criteria 3 and 4

def quick_refusal(name, address, case, fake=None):
    open_page('jellyfin')
    fill(address=address)
    start = quick_button()
    ok = reported(name, quick_button, (lambda: click(start)) if start is not None else None, case)
    pump(.5)
    codes = [code for code in (fake.codes if fake else []) if any(code in text for text in texts(DIALOG))]
    check(name + ': no code shown, nothing saved as signed in', ok and not codes and not jqc.signed_in_traces(),
          repr(jqc.signed_in_traces()))


def s_quick_connect_refused():
    fresh()
    off = jqc.FakeJellyfin(enabled=False)
    FAKES.append(off)
    quick_refusal('R1 Quick Connect turned off on the server', off.url, 'disabled', off)
    quick_refusal('R2 Quick Connect with no server address', '', 'address')
    quick_refusal('R3 Quick Connect on an address that is neither HTTPS nor loopback', 'http://jellyfin.invalid', 'https')
    broken = jellyfin(faults={'initiate': (500, b'"Error processing request."')})
    quick_refusal('G1 Quick Connect when Jellyfin answers HTTP 500', broken.url, 'failure', broken)
    quick_refusal('G2 Quick Connect when the server cannot be reached', jqc.closed_port(), 'network')
    odd = jellyfin(faults={'initiate': (200, b'<html>proxy sign-in</html>')})
    quick_refusal('G3 Quick Connect when the answer is not Jellyfin\'s', odd.url, 'failure', odd)
    denied = jellyfin(approve_after=1, faults={'quick_auth': (401, b'')})
    quick_refusal('G4 Quick Connect when Jellyfin refuses the approved code', denied.url, 'failure')


def password_failure(name, address, user, secret, case):
    open_page('jellyfin')
    fill(address=address, username=user, password=secret)
    reported(name, lambda: button('Sign in'), press('Sign in'), case)
    check(name + ': nothing saved as signed in', not jqc.signed_in_traces(), repr(jqc.signed_in_traces()))


def s_password_failures():
    fresh()
    fake = jellyfin()
    password_failure('F1 password sign-in with no server address', '', jqc.PASSWORD_NAME, jqc.PASSWORD, 'address')
    password_failure('F2 password sign-in with no password', fake.url, jqc.PASSWORD_NAME, '', 'missing')
    password_failure('F3 password sign-in with a wrong password (401)', fake.url, jqc.PASSWORD_NAME, 'wrong-password', 'rejected')
    password_failure('F4 password sign-in for an account Jellyfin does not know (HTTP 500)', fake.url, jqc.SSO_NAME, jqc.PASSWORD, 'rejected')
    password_failure('F5 password sign-in when the server cannot be reached', jqc.closed_port(), jqc.PASSWORD_NAME, jqc.PASSWORD, 'network')
    odd = jellyfin(faults={'by_name': (200, b'<html>proxy sign-in</html>')})
    password_failure('F6 password sign-in when the answer is not Jellyfin\'s', odd.url, jqc.PASSWORD_NAME, jqc.PASSWORD, 'failure')
    password_failure('F7 password sign-in on an address that is neither HTTPS nor loopback', 'http://jellyfin.invalid',
                     jqc.PASSWORD_NAME, jqc.PASSWORD, 'https')


# ------------------------------------------------------------------------------------------------ criterion 6

def s_password_works():
    fresh()
    fake = jellyfin()
    open_page('jellyfin')
    fill(address=fake.url, username=jqc.PASSWORD_NAME, password=jqc.PASSWORD)
    if button('Sign in') is not None:
        click(button('Sign in'))
    signed = wait_for(lambda: jqc.saved()['user_id'] == jqc.USER_ID, SIGNED_S)
    faults = jqc.token_faults() if signed else ['not signed in']
    check('K1 an account with a password still signs in: account saved, token in the private file', signed and not faults, '; '.join(faults))
    row = field('Jellyfin password')
    check('K2 the password entry is cleared and the password is in no file',
          signed and row is not None and row.get_text() == '' and not jqc.leaks(os.environ['HOME'], [jqc.PASSWORD]))
    if signed and button('Test') is not None:
        click(button('Test'))
    ready = signed and wait_for(lambda: online.checks().get('jellyfin', {}).get('state') == 'working', SIGNED_S)
    if DIALOG is not None:
        DIALOG.pop_subpage()
        pump(.8)
    check('K3 after Test, Connections lists Jellyfin as "Signed in · library ready"', bool(ready) and READY in texts(DIALOG))
    check('K4 its requests carried the MediaBrowser Authorization header', signed and not jqc.wire_faults(fake.log),
          '; '.join(jqc.wire_faults(fake.log)[:3]))


# ------------------------------------------------------------------------------------------------ criterion 8

def s_addresses():
    fresh()
    for number, (service, title) in enumerate((('home_assistant', 'Home Assistant'), ('music_assistant', 'Music Assistant'),
                                               ('jellyfin', 'Jellyfin')), 1):
        open_page(service)
        fill(address='media.invalid:8123')
        if button('Save') is not None:
            click(button('Save'))
        saved = wait_for(lambda: saved_address(service) == 'https://media.invalid:8123', 2.)
        check('A%d %s: a host:port typed without a scheme is saved as https://' % (number, title), saved, repr(saved_address(service)))
    for number, (typed, case, wanted) in enumerate((('ftp://files.invalid', 'not HTTP or HTTPS', r'(?i)http'),
                                                    ('https://media.invalid:99999', 'not a valid port', r'(?i)port'),
                                                    ('my server', 'a space in it', r'(?i)address')), 4):
        jqc.wipe()
        online.save_connection('home_assistant', {'endpoint': 'https://kept.invalid'})
        open_page('home_assistant')
        fill(address=typed)
        name = 'A%d Home Assistant: an invalid address (%s) is refused with what is wrong with it' % (number, case)
        ok = reported(name, lambda: field('Server address'), press('Save'), (wanted,))
        blamed = [m for m in TOASTS if re.search(jqc.MISLEADING, m)]
        check(name + ': it blames no sign-in details or query, and the saved address is untouched',
              ok and not blamed and saved_address('home_assistant') == 'https://kept.invalid',
              'toasts: %r, saved: %r' % (TOASTS[:3], saved_address('home_assistant')))
    plain = jqc.FakeHomeAssistant()   # speaks HTTP only, as a server without HTTPS does
    FAKES.append(plain)
    bare = '127.0.0.1:%d' % plain.port
    open_page('home_assistant')
    fill(address=bare, token=jqc.HA_TOKEN)
    reported('A7 Home Assistant: Test on a scheme-less address that does not answer HTTPS suggests http://',
             lambda: button('Test'), press('Test'), 'try_http', limit=8.)
    check('A8 http:// is suggested, never switched to: the saved address is the https one',
          saved_address('home_assistant') == 'https://' + bare, repr(saved_address('home_assistant')))
    open_page('jellyfin')
    fill(address=bare, username=jqc.PASSWORD_NAME, password=jqc.PASSWORD)
    reported('A9 Jellyfin: Sign in on a scheme-less address that does not answer HTTPS suggests http://',
             lambda: button('Sign in'), press('Sign in'), 'try_http', limit=8.)
    open_page('home_assistant')
    fill(address=plain.url, token=jqc.HA_TOKEN)
    if button('Test') is not None:
        click(button('Test'))
    check('A10 Home Assistant: with http:// typed, the same server is checked and answers',
          wait_for(lambda: online.checks().get('home_assistant', {}).get('state') == 'working', SIGNED_S),
          repr(online.checks().get('home_assistant')))


# ------------------------------------------------------------------------------------------------ criterion 9

def s_never_silent():
    fresh()
    denying = jqc.FakeHomeAssistant(status=401)
    FAKES.append(denying)
    open_page('home_assistant')
    fill(address=denying.url, token=jqc.HA_TOKEN)
    reported('N1 Home Assistant: Test when the server rejects the token (401)', lambda: button('Test'), press('Test'), 'access')
    open_page('home_assistant')
    fill(address=jqc.closed_port(), token=jqc.HA_TOKEN)
    reported('N2 Home Assistant: Test when the server cannot be reached', lambda: button('Test'), press('Test'), 'network')
    open_page('home_assistant')
    fill(address=denying.url, token_file='relative/token')
    reported('N3 Home Assistant: Save with a token file path that is not absolute', lambda: button('Save'), press('Save'), (r'(?i)absolute|path',))
    open_page('music_assistant')
    fill(address=jqc.closed_port(), token=jqc.HA_TOKEN)
    reported('N4 Music Assistant: Test when the server cannot be reached', lambda: button('Test'), press('Test'), 'network')
    open_page('home_assistant')
    fill(address=denying.url, token='two words')
    reported('N5 Home Assistant: Save with a token that has a space in it', lambda: button('Save'), press('Save'), (r'(?i)token|space',))

    fresh()   # a dialog in which no Twitch sign-in was begun
    FixtureTwitch.plan['begin'] = 'fail'
    open_page('twitch')
    # Revision 2026-12-11 (coordinator): the plan's key word "begin" was passed as a WORDS key the oracles do not
    # define, so the scenario crashed here and N6-N10 never ran. Same requirement, now as the pattern itself.
    reported('N8 Twitch: Finish before a sign-in was begun', lambda: button('Finish'), press('Finish'), (r'(?i)begin',))
    open_page('twitch')
    fill(client_id='')
    reported('N6 Twitch: Begin sign-in without a client ID', lambda: button('Begin sign-in'), press('Begin sign-in'), (r'(?i)client ID',))
    open_page('twitch')
    fill(client_id='fixtureclient')
    reported('N7 Twitch: Begin sign-in when Twitch does not answer', lambda: button('Begin sign-in'), press('Begin sign-in'), (r'(?i)did not answer',))
    FixtureTwitch.plan['begin'] = 'ok'
    open_page('twitch')
    fill(client_id='fixtureclient')
    if button('Begin sign-in') is not None:
        click(button('Begin sign-in'))
    check('P3 the fixture Twitch sign-in began and shows its code (probe premise for N9)',
          wait_for(lambda: any('FIXTURE1' in text for text in texts(DIALOG)), SHOWN_S))
    reported('N9 Twitch: Finish when Twitch refuses the code', lambda: button('Finish'), press('Finish'), (r'(?i)refused',))
    open_page('twitch')
    reported('N10 Twitch: Check a saved sign-in that cannot be validated', lambda: button('Check'), press('Check'), (r'(?i)could not be validated',))


def s_no_secret_on_screen():
    """Judged last, over every label and toast the run saw."""
    observe()
    needles = [jqc.TOKEN, jqc.STALE_TOKEN, jqc.SECRET_MARK, jqc.PASSWORD, jqc.HA_TOKEN]
    found = sorted({needle[:10] for needle in needles for text in list(SEEN) + ALL_TOASTS if needle in text})
    check('Z1 no Quick Connect secret, access token or password appeared in any label or toast of the run', not found, repr(found))


def main():
    selected = [x for x in args.only.split(',') if x]
    scenarios = (s_quick_connect, s_cancel, s_expires, s_quick_connect_refused, s_password_failures, s_password_works,
                 s_addresses, s_never_silent, s_no_secret_on_screen)
    for fn in [f for f in scenarios if not selected or f.__name__ in selected]:
        print('==', fn.__name__, flush=True)
        try:
            fn()
            crashed = ''
        except Exception:
            traceback.print_exc()
            crashed = traceback.format_exc()[-700:]
        ALL_TOASTS.extend(TOASTS)
        check('C %s ran its checks without crashing' % fn.__name__, not crashed, crashed)
    fresh()


try:
    main()
except Exception:
    traceback.print_exc()
    check('acceptance run completed', False, traceback.format_exc()[-600:])
finally:
    (output / 'jqc-acceptance.json').write_text(json.dumps(RESULTS, indent=2))
    failed = [r for r in RESULTS if not r['pass']]
    print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
    os._exit(1 if failed else 0)
