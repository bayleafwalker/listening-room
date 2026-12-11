# JQC: Jellyfin sign-in with Quick Connect, and connections that are never silent

Status: acceptance written (branch `test/jqc`), implementation pending.

## Why

A Jellyfin account that signs in through single sign-on (SSO, for example Authentik) has no Jellyfin
password. The desktop app's only sign-in is username and password (Preferences > Connections > Jellyfin),
so such an account cannot connect. An attempted sign-in also "reported nothing": a failure was written only
to the Status row of the lower "Check this connection" group, away from the button that was pressed, and
nothing was saved.

The address that was entered was not saved either: `connections.json` stayed untouched. A server address
typed without a scheme, such as `jellyfin.apps.example.org`, is refused with a message about "sign-in
details or query parameters", which it does not have, again only in the bottom Status row.

Jellyfin's Quick Connect solves the first part without a password. The server hands out a short code, the
user approves the code in Jellyfin (where they are already signed in through SSO), and the client then
receives an access token.

| Step | Request | Answer |
|---|---|---|
| Is it on? | `GET /QuickConnect/Enabled` | `true` or `false` |
| Start | `POST /QuickConnect/Initiate` | `{Secret, Code, Authenticated: false, ...}`; 401 when Quick Connect is off |
| Poll | `GET /QuickConnect/Connect?secret=S` | the same record; `Authenticated: true` once approved; 404 when the secret is unknown or expired |
| Finish | `POST /Users/AuthenticateWithQuickConnect` `{"Secret": S}` | `{AccessToken, User: {Id, Name}}` |

Every request carries `Authorization: MediaBrowser Client=..., Device=..., DeviceId=..., Version=...`
(`http_fetch.jellyfin_authorization`), with `Token="..."` once there is one. Jellyfin refuses
`X-Emby-Token` and `api_key`.

## Acceptance criteria

1. **Quick Connect sign-in.** Jellyfin's connection page offers Quick Connect. With a server address
   entered, starting it shows the code and says where to enter it in Jellyfin. The app polls by itself
   until the code is approved, then stores the access token in the private token file (mode 0600, never
   in `connections.json`), saves `user_id` and `username`, and after a library check the connection reads
   "Signed in · library ready". A stale saved token does not prevent signing in.
2. **Bounded and cancellable.** Waiting ends by itself with a clear message within about five minutes,
   and earlier when the server says the code is no longer valid. Cancel, leaving the page and closing
   Preferences each stop the polling: no request is made after that, and nothing is saved. After Cancel a
   new attempt can be started.
3. **Refused in words.** Quick Connect turned off on the server, no server address, or an address that is
   neither HTTPS nor loopback: a clear message that names the reason, no code shown, nothing saved as
   signed in. The non-HTTPS address is refused before any request.
4. **Never silent.** Every sign-in failure, by password or by Quick Connect (empty address, missing
   username or password, 401/403, HTTP 500, network error, malformed answer), is shown in words right
   beside the sign-in control that was used and as a toast. Jellyfin answers HTTP 500 for an unknown
   user: password sign-in then says the account or password was not accepted, or points SSO accounts to
   Quick Connect, rather than a bare status code.
5. **Secrets stay private.** The Quick Connect secret and the access token never appear in logs, in
   `connections.json` or any other file except the token file, in interface text, or in error messages.
   The password is never shown. Every Jellyfin request carries the MediaBrowser `Authorization` header;
   none uses `X-Emby-Token` or `api_key`; the token is never in a URL.
6. **Password sign-in keeps working** as before, for accounts that have a password.
7. **Documented.** The README (Optional providers or FAQ) and the CHANGELOG (`[Unreleased]`, or the
   release that ships it) mention Quick Connect for SSO accounts.

8. **Server addresses, on every connection that has one** (Jellyfin, Music Assistant, AudioMuse, Home
   Assistant, Presenter writing, Presenter voice). An address without a scheme, a bare host name or
   `host:port`, with or without a path, is accepted and saved as `https://`. HTTP is never guessed, not
   even on loopback: it is used only when typed. When an address that was typed without a scheme cannot
   be reached, the error suggests `http://` for a server without HTTPS; the saved address does not
   change. An invalid address is refused with a message about what is wrong with that address (not a
   valid port, not HTTP or HTTPS, no host name, sign-in details, a query), shown beside the address
   field and as a toast; the saved address stays as it was.
9. **Never silent, on every Connections page.** Every action (Save, Test, Sign in, Quick Connect, the
   Twitch device sign-in steps Begin and Finish, Check a saved sign-in) shows its failure in words
   beside the control that was pressed and as a toast, never only in the bottom Status row.

## What the oracles bind

The implementer owns the design. The oracles need these fixed points, and nothing else about the code:

- `online_services.jellyfin_quick_connect(show_code, cancel_event=None, wait_seconds=..., poll_seconds=...)`
  runs the whole flow for the saved server address. It calls `show_code(code)` exactly once, with the code
  as a string, before it waits. It returns once signed in (token, `user_id` and `username` saved, like
  `jellyfin_login`) and raises `online_services.ConnectionError` with a displayable message otherwise.
  Setting `cancel_event` ends it without further requests. `wait_seconds` defaults to between 60 and 330,
  `poll_seconds` to between 1 and 10; both are keyword arguments. The secret never leaves the function.
- The page calls it as `online_services.jellyfin_quick_connect` at press time (module attribute, as it
  calls `jellyfin_login`), and passes at most `show_code` and `cancel_event` positionally. The probe wraps
  it to shorten the two times.
- On the page, the probe reads by meaning:
  - Quick Connect's start control is a shown, sensitive button, not labelled "Cancel", whose own label
    or whose row's title contains "Quick Connect".
  - While waiting, a shown button labelled exactly "Cancel" stops it.
  - "Beside a control" means a shown label that appears, after the press, in the same preferences
    group as the button that was pressed (or as the address field, for an invalid address), outside any
    row titled "Status". The Status row may repeat the message; it does not count.
  - Controls are found by the titles and labels the pages have today: the fields "Server address",
    "Jellyfin username", "Jellyfin password", "Access token", "Private token file" and "Twitch
    application client ID"; the buttons "Sign in", "Save", "Test", "Begin sign-in", "Finish", "Check".
  - Where to enter the code: the group that shows the code mentions "Quick Connect" and one of
    "profile", "settings" or "user menu".
  - A toast is anything handed to `add_toast` of the Preferences dialog or of a toast overlay.
- `online_services.save_connection` is where an address becomes `https://`: it returns and stores the
  full address. After a scheme-less address was saved, `test_connection`, `jellyfin_login` and
  `jellyfin_quick_connect` mention `http://` in the error when the server cannot be reached.
- The probe replaces `provider_auth.TwitchDeviceLogin` and `provider_auth.validate_saved_twitch` with
  fixtures that raise `provider_auth.AuthError`, as the Preferences probe does.
- "In words" means at least three words of letters. Each case also has key words:

  | Case | The message mentions |
  |---|---|
  | Quick Connect off | "Quick Connect" and one of: not enabled, disabled, turned off, switched off, not available |
  | no address | "address" |
  | not HTTPS | "HTTPS" |
  | waiting ran out | one of: expired, timed out, ran out, not approved |
  | password, 401/403 or 500 | "account", "password" or "Quick Connect" |
  | missing username or password | "username" or "password" |
  | network error | one of: reach, connect, server |
  | scheme-less address not reached | "http://" |
  | invalid address | what is wrong: "port", "HTTP", "address"/"host", "sign-in"/"user"/"password", "query" |
  | Home Assistant 401 | one of: rejected, access, token, sign |
  | Finish before Begin (Twitch) | "begin" |
  | token file path not absolute | "absolute" or "path" |
  | token with a space | "token" or "space" |
  | a Twitch fixture's `AuthError` | the error's own text, as raised |
  | any other failure | a failure word (not, could, failed, invalid, unexpected, error, again, check, rejected, refused), so a progress note does not count |

## Oracles

- `tests/test_listening_jqc_oracles.py`: the service, against a fake Jellyfin on loopback (criteria 1-8; a fake Home Assistant for criterion 8).
  Run with `scripts/listening-dev.sh test test_listening_jqc_oracles`.
- `tests/probes/listening-jqc-acceptance.py`: the real Preferences page on a private Xvfb, against the
  same fake, a fake Home Assistant and fixture Twitch sign-ins (criteria 1-6, 8 and 9). Run with `scripts/listening-dev.sh acceptance OUTDIR jqc`; the target is
  `tests/probes/expected/jqc.checks`.

Author-set limits: a code or a message shows within 3 s; an approved code signs in within 5 s; a stopped
flow makes no request from 0.6 s after it was stopped.

Not exercised: a real Jellyfin server and a real SSO approval (the integration owner's live check),
keyboard-only operation, the screen reader's reading of the code, and the `JELLYFIN_TOKEN` environment
variable taking precedence over a token saved by Quick Connect.

## Acceptance revisions

- 2026-12-10, widening, before any implementation (source: the operator's real failure and direction,
  relayed by the coordinator). Added criterion 8 (server addresses on every connection) and criterion 9
  (never silent on every Connections page); criterion 4 is now the Jellyfin case of 9. "Beside a
  control" no longer counts a row titled "Status". Oracles: class `Addresses` and `FakeHomeAssistant`
  in the suite; scenarios `s_addresses` and `s_never_silent` in the probe. Criteria 1-7 are unchanged.
