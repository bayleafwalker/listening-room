# O18M: MCP on the LAN

Proposed 2026-12-06 (acceptance author). The first half of P4 in
[the programme](listening-room-programme.md). Its Decisions 1–5 and the P2 and P4 sections are settled and are not
reopened here. A service beside the library on appservice lets Claude Code and Claude Desktop read the library,
compose stations and rooms, and play on the operator's desktop session, with a token per client and grants checked
on every request. Only the LAN and WireGuard reach it. The public route for claude.ai and ChatGPT is O19O, and
station streams are O18S. O18M keeps a place in the interface for a station stream target and says it is unavailable
until O18S fills it.

## Architecture: the choices the programme left open

- **Transport.** MCP Streamable HTTP (protocol 2025-06-18; 2025-03-26 is also accepted) on `POST /mcp`. Each answer
  is plain `application/json`, with no server-sent events or sessions required. `GET` and `DELETE` on `/mcp` answer
  405. TLS ends at appservice's internal Gateway (Cilium, wildcard certificate, the `https` listener), so the service
  speaks plain HTTP inside the cluster. Reason: Claude Code supports HTTP servers with a static header, and the
  protocol needs no state that a restart would lose.
- **Claude Desktop through a stdio bridge.** Claude Desktop's own remote connectors connect from Anthropic's cloud,
  which a LAN-only service cannot be reached from. Its local configuration starts stdio servers, so the package ships
  `listening-mcp bridge`. The bridge reads JSON-RPC lines on stdin, posts each one to the service with the token, and
  writes the answers to stdout. Like the desktop link, it opens outbound connections only. `npx mcp-remote` with an
  `Authorization` header can stand in for it, but then a third-party package handles the token. Check this
  connector fact again at deployment. Claude Code connects directly over HTTP, or through the same bridge.
- **Where the code lives.** In this repository, as a separate nix output `packages.<system>.listening-mcp`
  (`bin/listening-mcp` with the subcommands `serve`, `token` and `bridge`), plus an OCI image output for the
  cluster. The image has no GTK, GStreamer or models. The entry module is `src/mcp_service.py`, which may import a
  package next to it. It reuses the app's own station, room and source code instead of copying it. Reason: the
  station and source rules (Decision 4) must be the same code on both sides. The repository already builds and
  tests that code.
- **Tokens.** These are random bearer tokens of at least 128 bits. The service keeps only a SHA-256 of each token,
  in its state directory (`--state DIR`, a PVC in the cluster), together with the name, grants, targets and
  revocation. It reads this store on every request, so revoking a token takes effect on the next request without a
  restart. `listening-mcp token add|revoke|list` manages the store (with `kubectl exec` in the cluster). `add`
  prints the token once, as JSON. Nothing else prints it or writes it, and the logs never contain it. There are two
  kinds of token:
  - A *client token* (one per client: Claude Code, Claude Desktop) carries a set of grants from read, compose,
    perform and configure, and the perform targets (`desktop:<name>`, `station:<id>`).
  - A *desktop token* names one desktop session. It can open only the desktop link (and resolve the Play here links
    that the session opens). It is refused on `/mcp`, and a client token is refused on the link. Since O18S and PHC
    it also hands its session's station to a phone and acts on that one handoff only: `POST`, `GET` and
    `DELETE /desktop/handoff` and `POST /desktop/handoff/next` (`handoff-<session>`; PHC decision D4).
    It also lists the stations saved on the service, `GET /desktop/stations` (id, name, created, maker, revision), and
    removes one for every desktop, `DELETE /desktop/stations/ID`. After a change the service sends each linked desktop
    `{"type": "stations"}`, a hint without content; the desktop asks for the list itself and keeps a copy to read
    (`online_stations.py`). An older desktop ignores the hint, and an older service answers 404: the copy stays.
    Since PH (`listening-room-ph.md`) the app obtains it by pairing instead of a file written by hand:
    `POST /desktop/pair` (`{"name"}`, no token, the reach rules; answers `{"code", "pairing", "expires_in"}` and
    grants nothing), then `listening-mcp pair approve CODE --state DIR [--session NAME]` on the state directory
    (`pair list` shows what waits; no request approves), then `POST /desktop/pair/claim` (`{"pairing"}`; answers
    `{"state": "pending"}`, and once `{"state": "approved", "token", "session"}`). `DELETE /desktop/pair` with a
    desktop token revokes that token and ends its handoff. The store keeps a digest of the pairing's secret and
    of the token, at most 16 pairings wait, and each expires after 600 s. It also sets the still of its own
    handoff's page (`PUT /desktop/handoff/still`).
  - On a client, the token sits in a file with mode 0600. The bridge and the link refuse a file that group or
    others can read.
- **Tools and grants.** As in vuoro-cloud D-046:
  - `initialize`, `ping`, `tools/list` and notifications need only a valid token. `tools/call` needs the grant
    that the tool's table row names, and a tool without a row is denied.
  - Authentication comes before parsing. A request without a valid token gets HTTP 401 with `WWW-Authenticate:
    Bearer`, whatever its body.
  - A grant refusal comes before argument checks and has no effect. It is a JSON-RPC error, or a tool result with
    `isError`, and its text names the missing grant (for example "no perform grant").
  - A body is capped at 64 KiB and must be a single JSON-RPC 2.0 object. A batch, a duplicate key or NaN gets
    -32600, and an unknown method gets -32601.
  - Each tool declares its grant in `tools/list` as `_meta["listening-room/grant"]`. These tools must exist with
    these grants:

  | Grant | Tools | Effect |
  |---|---|---|
  | read | `list_stations`, `list_rooms`, `search_library`, `session_status` | none; `session_status(target)` answers only for a target the token names |
  | compose | `create_station`, `create_room` | saves a new station or room on the service and returns `id` and `play_here`; no sound anywhere |
  | perform | `play`, `transport` | acts on `target` (`desktop:<name>` or `station:<id>`) only when the token names that target |
  | configure | `update_station`, `delete_station` | changes or removes a saved station |

  The implementer may add tools, and each one declares its grant. Token management is never a tool.
  Each tool returns its answer as `structuredContent`, with the same JSON as text content.
- **What the oracles call.** Everything else is the implementer's choice.
  - Service commands:
    - `mcp_service.py serve --listen HOST:PORT --state DIR [--allow CIDR]... [--trusted-proxy CIDR]...
      [--allow-origin ORIGIN]...`, with Jellyfin taken from the environment;
    - `mcp_service.py token add NAME --state DIR (--grants LIST [--target T]... | --desktop SESSION)`, which prints
      `{"token": "…", …}` as its last line;
    - `mcp_service.py token revoke NAME --state DIR`;
    - `mcp_service.py token list --state DIR`;
    - `mcp_service.py bridge --service BASE_URL --token-file F`.
  - Tool arguments:
    - `create_station {name, sources: [{source_id, …}]}` uses the app's source ids: `library` with a Jellyfin
      `reference`, `youtube-video` or `twitch-channel` with a `url`. Its result lists `sources`, each with
      `may_leave`.
    - `create_room {name, room_id}` takes a built-in room, plus an optional `station_id`.
    - `update_station {id, name}`, `delete_station {id}`.
    - `play {target, station_id | room_id}`, `transport {target, action}`, `session_status {target}`.
    - `search_library {query}`.
- **Play here.** `play_here` is a `listening-room://play?…` URI that names the service-issued station or room id. The
  desktop app opens it as it opens `listening-room://open` today. It fetches the definition over its desktop link
  and plays it only when the listener chooses to. Creating the link starts nothing.
- **The desktop link.** A separate desktop process, `src/desktop_link.py --service BASE_URL --token-file F [--socket
  S]`, run as a systemd user unit. It is a client of the existing per-user session socket, whose peer-credential
  check stays as it is, and it opens one outbound WebSocket (RFC 6455) to `BASE_URL/desktop/link`. The token goes
  only in the `Authorization: Bearer` header, never in a URL. `wss://` is required, and `ws://` is accepted only
  for a loopback host. Messages are JSON text frames:
  - desktop to service: `{"type":"hello","protocol":1,"status":{...}}` first, then `{"type":"status","status":{...}}`
    on change. `status.available` is false while the session socket cannot be reached.
  - service to desktop: `{"type":"request","id":"…","op":"play"|"transport"|"status","args":{...}}`. `play` takes
    `{"station":{definition}}` or `{"room":{definition}}`, and `transport` takes `{"action":"pause"|"resume"|"next"|"stop"}`.
  - desktop to service: `{"type":"response","id":"…","ok":true,"result":{...}}` or `{"ok":false,"error":"…"}`.
  - The desktop allows these three ops only. It answers any other op with `ok:false` and sends nothing to the
    session, so a compromised service cannot change settings or credentials, open links or delete anything.
  - The session name comes from the desktop token on the service, never from the hello.
  - A newer link for the same session replaces the older one.
  - Liveness uses WebSocket pings at least every 25 s. A link with no pong for 60 s counts as gone.
  - After any failure (refused, dropped or unauthorised) the link reconnects with jittered backoff: the first retry
    within 2 s, doubling to at most 60 s, and never more than one attempt a second.

## Acceptance

### A. Reach and authentication

1. **One service, LAN and WireGuard only.** `listening-mcp serve` runs on appservice beside Jellyfin (namespace
   `media`) behind the internal Gateway, at a LAN name such as `listening.${DOMAIN_0}`. Nothing in O18M adds a
   public route. The public exposure guard still passes with no new allowlist entry, and the cloudflared egress
   policy and tunnel hostnames do not change.
2. **Requests through the tunnel are refused.** A request with a Cloudflare header (`Cf-Connecting-Ip`, `Cf-Ray`) is
   refused with 403, whatever the token. When an allowlist is set (`--allow CIDR`), the service refuses clients
   outside it. The client is the direct peer, or, behind a `--trusted-proxy CIDR`, the right-most
   `X-Forwarded-For` entry that is not a trusted proxy. With no allowlist set, only loopback is allowed. A request
   with an `Origin` header that is not allowed gets 403 (MCP's DNS-rebinding rule).
3. **A token for each client.** A request without a valid client token is refused with 401 on every method and
   every tool, including `initialize` and `tools/list`. That covers a missing header, a scheme other than Bearer, an
   unknown token, a revoked token and a desktop token. The refusal reveals no tool, station or library data.
4. **Revocation and rotation.** `token revoke NAME` makes the next request with that token get 401, while the service
   keeps running. Adding the same name again issues a new token, and the old token stops working.
5. **Tokens stay secret.** No file in the state directory and nothing the service logs contains a token. A token
   travels only in the `Authorization` header. The bridge and the link refuse a token file that group or others can
   read, and they refuse a non-TLS URL to a host that is not loopback. Both fail at once with a message that says
   why.

### B. Grants

6. **Every tool is checked against its grant.** For every tool in `tools/list`, including any the implementer adds:
   - a token with no grants is denied;
   - so is a token whose grants all differ from the tool's grant;
   - the denial names the missing grant and has no effect: no station or room changes, and no desktop receives a
     request;
   - the tools in the table above exist with the grants shown.
7. **Read and compose.** With read, the station and room lists and a library search answer from the service's store
   and Jellyfin (`JELLYFIN_URL`, `JELLYFIN_TOKEN`, `JELLYFIN_USER_ID`). If Jellyfin cannot be reached, the tool
   returns an error result and the service keeps serving. No answer contains the Jellyfin token.
   - With compose, `create_station` and `create_room` save to the state directory and return `id` and a
     `listening-room://play?…` `play_here` that names the id. The saved items survive a restart.
   - Compose and read send nothing to any desktop or station stream.
8. **Configure.** `update_station` and `delete_station` act only with configure.
9. **Perform on the granted target only.**
   - With perform, `play` and `transport` act on `target` only when the token names that target.
   - Another desktop session and its link receive nothing, and neither do other stations or rooms.
   - A desktop that is off or has not connected reports unavailable at once, through `session_status` and as
     `play`/`transport` error results.
   - A connected desktop that does not answer reports unavailable within 10 s.
   - A `station:` target reports unavailable until O18S provides station streams, and its grant is checked first.

### C. The desktop link

10. **Nothing listens on the workstation.** The link process and its children own no listening TCP or UDP socket and
    no listening Unix socket. The session's existing socket is the only listener the desktop side has, and its
    peer-credential check is unchanged.
11. **Closed vocabulary.** The link answers `play`, `transport` and `status` by acting on the session through its socket.
    Any other op, such as a raw session action (`settings`, `online`, `link`, `delete`, `metadata.*`), gets `ok:false`
    and no session action at all. A hello cannot pick another session: the token decides.
12. **Reconnection.** The link keeps retrying while the service is down, with no exit and no busy loop. It connects
    within 10 s after the service comes up, and again within 10 s after its connection drops. With its token refused,
    it retries at most once a second. Without a session socket it stays connected and reports
    `available: false`.
13. **No local-only source leaves the machine.** Nothing the link sends (hello, status or responses) contains the URL
    or id of a source marked local-only (YouTube, Twitch, Decision 4), or a credential or setting from the session.
    A station composed on the service marks each source `may_leave` (library true, YouTube and Twitch false), so
    O18S can skip the ones that may not leave.

### D. Nothing else breaks, and documentation

14. **Existing guarantees hold.** Browsing, searching and composing never start playback. The session socket, roomctl,
    MPRIS and the window behave as before. The full suite and the acceptance probes show no new failures.
15. **Documented.** The README covers the service, its two token kinds and the client setup (Claude Code over HTTP,
    Claude Desktop through the bridge). `CHANGELOG [Unreleased]` names the MCP service. The programme's P4 notes
    that O18M shipped its first half.

## In this repository, and on appservice

- **In this repository** (`tests/test_listening_o18m_oracles.py`, netguard: loopback only). These checks run the real
  `src/mcp_service.py serve` on 127.0.0.1 against fake Jellyfin, fake desktops that speak the link protocol, and
  real `token` commands. They also run the real `src/desktop_link.py` against a fake service and the real session
  socket server (`session_service.Service`), with a fake controller that records every session action. They cover
  criteria 2–13. Criterion 14 is the integration owner's full suite and probe run.
  - On main, the oracles' self-tests pass and every product check fails with a message that names the missing file.
  - Before handing over, the author ran the suite against a throwaway reference stub, which is not committed. The
    stub passed every product check. Then 27 deliberate violations were introduced one at a time, and each one
    failed its check. Among them: a grant skipped on one tool, revocation cached, an unchecked perform target, a
    token stored in plain text, the leftmost `X-Forwarded-For` trusted, the hello choosing the session, compose
    playing, `may_leave` always true, the Jellyfin key echoed, a link that forwards raw ops, a full snapshot sent
    in status, a TCP or Unix listener in the link, retries without backoff, the token in the URL, and a link that
    exits when the service is down.
- **Deployed on appservice** (`tests/probes/listening-o18m-deployed.py`, run by the integration owner from a LAN host
  and from a WireGuard peer, with the tokens below). These checks cover criteria 1, 3, 4, 6 and 9 against the real
  name, and also:
  - the Gateway carries the WebSocket link for 10 idle minutes with no reconnect;
  - the service sees the real client address of LAN and WireGuard clients;
  - the name does not resolve in public DNS;
  - Play here, opened on the desktop, plays only after the listener chooses it.
  Manual steps (recorded in the closeout): Claude Code lists and calls tools, and Claude Desktop does the same
  through the bridge.

## Ownership

- Acceptance author (independent): `tests/test_listening_o18m_oracles.py` and
  `tests/probes/listening-o18m-deployed.py`. Owns adversarial scenarios (forged headers, tokens on the wrong side,
  hostile link ops, canaries for local-only sources and credentials, listener inspection) and records every
  criterion revision below. Never weakens a criterion to make it pass.
- Implementer: everything under `src/`, `nix/`, README, CHANGELOG, the programme note and implementation tests. Owns
  the design inside the interface above, the decomposition and repair.
- Integration owner (the coordinator): merges `test/o18m` together with the implementation (as O13W and O14L did; the
  suite fails on main until then), runs the full suite and the nix build, and releases. Also owns the separate
  appservice change in `clusters/main/kubernetes/media/` with:
  - the HelmRelease, a PVC for the state directory and an HTTPRoute on the internal Gateway's `https` listener;
  - a sops Secret for `JELLYFIN_TOKEN`;
  - the network policy: ingress from the Gateway only, egress to Jellyfin only;
  - where the image comes from (a nix-built image pushed to GHCR is recommended).
  The integration owner validates that change with `mise run validate` and `flux-schema`, deploys it and runs the
  deployed probe.

## Escalate when

- The Gateway cannot carry a WebSocket connection, or it cuts an idle link before 10 minutes and its route timeouts
  cannot fix that. The fallback (HTTP long-poll) is a change of interface.
- The service cannot see the real client address. Then the allowlist in criterion 2 cannot tell LAN and WireGuard
  clients from the tunnel's path, and only the Cloudflare-header refusal and the network design would remain.
- Claude Code or Claude Desktop cannot use a static bearer token at all, even through the bridge.
- A criterion conflicts with an existing guarantee: the session socket's peer check, preview silence, or Decision 4.

## Operator inputs

- The LAN name (default `listening.${DOMAIN_0}`; check that blocky resolves HTTPRoute names on the LAN and over
  WireGuard).
- A WireGuard peer to run the deployed probe from.
- For the deployed probe, four extra tokens: a client token with all four grants and the targets
  `desktop:<name>` and `desktop:probe`, a client token with no grants, a client token revoked before the run, and a
  desktop token for session `probe`. Revoke all four after the run.
- The client tokens are issued with `kubectl exec` by whoever deploys, and the operator places them in the 0600 token
  files on the workstation (Claude Code, Claude Desktop's bridge, the desktop link). A Jellyfin API key and user id
  for the service go in the sops Secret.

## Acceptance revisions

### 2026-12-06, acceptance author: strengthening (source: independent review 2026-12-06)

The independent review of the implementation (`feat/o18m` at `9dfd5f7`) found gaps that the suite did not cover.
No criterion is weakened. Each item below adds checks and states the bar. All of the new checks are in
`tests/test_listening_o18m_oracles.py`.

1. **Hostile play definitions (criterion 11, extended to the Play here path).**
   - A definition from the service, whether a link `play` or a Play here resolution, is accepted only if every
     source is one of these. This applies to `sources`, `fallbacks` and a room's station:
     - a `library` source with a Jellyfin `reference` and no `url`;
     - a built-in catalogue source by id with no `url`;
     - a `youtube-video` or `twitch-channel` source whose `url` is `https` on youtube.com/youtu.be or twitch.tv.
   - Anything else refuses the whole definition: a url to loopback, the LAN, another host or another scheme, an
     unknown source id, a `resolver` flag, or presenter clip `audio`. The link answers `ok:false`,
     `desktop_link.resolve()` raises, and no session action and no fetch happens.
   - The checks are `HostileDefinitions.test_link_path_refuses_hostile_definitions` and
     `HostileDefinitions.test_play_here_path_refuses_hostile_definitions`. Hostile URLs point at a loopback canary
     port that must see no connection, and a library station is the positive control.
2. **Slow and partial requests (criterion 2, extended).** A request whose head and body have not arrived within
   30 s of the connection opening is closed. That covers sending nothing, part of a head, a head with a short body,
   and one byte every 2 s, which defeats a per-read timeout. While 256 idle connections are open, an
   authenticated request is still served within 5 s. The check is
   `SlowClients.test_slow_partial_and_idle_connections` (author-set numbers: `HEAD_BODY_S` 30, `IDLE_BURST` 256,
   `SERVED_S` 5). Control: the same check run on a copy of `9dfd5f7` with a 10 s per-read socket timeout fails only
   the drip case.
3. **A control frame between fragments (criteria 11 and 12).** A ping between the fragments of a text message is
   answered, and the message still assembles. This holds on the service side (`FragmentedFramesService`) and the
   link side (`FragmentedFrames`).
   - The author's own `ws_read` had the same bug: it returned the control frame and dropped the fragments read so
     far. It now hands mid-message control frames to a handler, and a new self-test (`WebSocketOracle`) covers it,
     with a negative control. The fakes and the deployed probe pass handlers.
4. **Request framing (criterion 3, extended).** These requests are refused with a 4xx or 501 (or the connection
   is closed) and have no effect:
   - a request with `Transfer-Encoding` (chunked, chunked with a `Content-Length`, or identity);
   - a request with two `Content-Length` headers, equal or different;
   - a request with a `Content-Length` list.
   A plainly framed call on the same service is the positive control. The check is
   `FramedRequests.test_transfer_encoding_and_duplicate_content_length_refused`.
5. **Play here end to end (criterion 7, extended).**
   - `GET /desktop/play?station=ID|room=ID` answers the desktop token with `{"station"|"room": definition}`. It
     refuses a client token and a missing token.
   - `desktop_link.resolve(uri, service=…, token_file=…)` returns `{name, enter}` and starts nothing on the session.
   - The window asks before playing. The confirmation's default response and its close response play nothing (Cancel
     is the default), and only choosing Play enters, once.
   - The window check drives `next_listen.ListenPage.open_play_here(uri)` in a child process with
     `Adw.AlertDialog`, `run_async` and `resolve` replaced by fakes. It binds to the implementation's entry point at
     `9dfd5f7`, because no GUI probe covers the dialog yet. The checks are
     `PlayHere.test_service_play_definition_and_resolve_start_nothing` and
     `PlayHere.test_window_confirms_and_cancel_is_the_default`.
6. **File modes (criterion 5, extended).** The state directory is 0700, and every non-empty file in it is 0600. This
   holds for a new directory, and also when the directory existed at 0755 with 0644 files: the service either
   tightens the modes, or `token add`/`serve` refuses with a message that names the mode. Empty lock files are
   exempt. The check is `StateModes.test_modes_fresh_and_preexisting`.

**Accepted reading: "close after 401".** For an unauthenticated body over 64 KiB, the service may answer 401 and close
without draining the body. The client then sees the 401 or a closed connection, never a success.
`Authentication.test_authentication_comes_before_parsing` now accepts a closed connection for that body only; every
smaller unauthenticated body must still get 401.

**Results:**
- On main: 53 tests. The 11 self-tests pass, and the 42 product checks fail cleanly.
- On a clean export of `9dfd5f7`: 45 pass and 8 fail. The 8 are `test_link_path_refuses_hostile_definitions`,
  `test_play_here_path_refuses_hostile_definitions`, `test_slow_partial_and_idle_connections`,
  `test_link_answers_a_ping_between_fragments`, `test_service_answers_a_ping_between_fragments`,
  `test_transfer_encoding_and_duplicate_content_length_refused` (chunked is refused; `Transfer-Encoding: identity`
  is served), `test_window_confirms_and_cancel_is_the_default` (the default is Play) and
  `test_modes_fresh_and_preexisting` (a pre-existing directory stays 0755).

### 2026-12-06, acceptance author: the link over TLS (source: deployed run 2026-12-06)

- **Original failure.** In 2.10.0, deployed at the LAN name, the real `listening-desktop-link` crashed on its first
  connection to the TLS endpoint and exited:
  - the crash is in `desktop_link.py` `Link.session`, where `writer = connection.dup()` raises
    `NotImplementedError("Can't dup() SSLSocket instances")`;
  - `Link.run` catches only `OSError`, `EOFError`, `ValueError` and `ssl.SSLError`, so the exception ended the process.
- **Gap.** The suite ran the link only against a plain-HTTP fake service. Criteria 5 (`wss://` is required off
  loopback) and 12 (keep retrying, never exit) were never exercised on the transport that is actually deployed. No
  criterion is weakened. Criteria 10 and 12 are extended to TLS, and criterion 12 now reads "any failure in a
  session, expected or not, ends in a retry".
- **New checks.** The `LinkTls` class in `tests/test_listening_o18m_oracles.py` runs the real `src/desktop_link.py`
  against the fake service over TLS. The fake uses a private CA and a server certificate for `localhost` and
  127.0.0.1, both made with the `openssl` CLI.
  - `test_connects_and_answers_over_tls`: the link connects, answers status, transport and play, acts on the
    session, and owns no listener.
  - `test_idle_tls_link_keeps_pinging`: an idle link is held for 32 s. It sends at least one ping (the plan says at
    least every 25 s), answers the service's ping, is not dropped and reopened, and still answers afterwards.
  - `test_untrusted_certificate_is_refused_and_retried`: without the CA, the link does not connect. It keeps
    retrying, and it stays alive.
  - `test_any_failure_in_a_session_keeps_retrying`: these handshakes are broken: a garbage status line, a wrong
    accept key, and a close right after 101. These frames are hostile: deeply nested JSON, invalid UTF-8, a reserved
    opcode, a masked frame from the service, a 2^62 length, a request with odd types, a 500 kB id, `null`, a close
    with a bad payload, and a reset connection. After each one, the link must still be alive and must answer
    status again, on the same connection or after reconnecting, within 15 s.
  - `TlsOracle` (self-test) checks that the material verifies with Python's default client context with the CA,
    and fails without it.
- **How the link is told to trust a private CA.** The link builds `ssl.create_default_context()`, which honours
  OpenSSL's `SSL_CERT_FILE` (and Nix's `NIX_SSL_CERT_FILE`). The oracles pass the CA that way, and this is now the
  stated requirement: the link trusts the system store, plus whatever `SSL_CERT_FILE` names. The deployed service
  needs neither, because its certificate is the Gateway's publicly trusted wildcard. A dedicated `--ca-file` flag
  is not required.
- **Results on main (`3e17cfa`).**
  - `TlsOracle` and `test_untrusted_certificate_is_refused_and_retried` pass.
  - `test_connects_and_answers_over_tls`, `test_idle_tls_link_keeps_pinging` and
    `test_any_failure_in_a_session_keeps_retrying` fail, all three with the deployed traceback (`Can't dup()
    SSLSocket instances`) in the link's output.
- **Control.** A scratch copy of main with two changes, neither committed, passes all four `LinkTls` checks: the
  writer is the connection itself instead of `dup()`, and `Link.run` retries on any `Exception`. With only the `dup()`
  change, `test_any_failure_in_a_session_keeps_retrying` still fails: the deeply nested JSON raises `RecursionError`
  and the link exits. So the repair needs both.
- **Environment.** These checks need `openssl` on `PATH`. Without it, they fail with a message that says so. The
  package's `checkPhase` runs every suite, so the integration owner adds `pkgs.openssl` to `nativeCheckInputs` in
  `nix/package.nix` and to the dev shell. Today the dev shell finds the host's openssl.

### 2026-12-09, acceptance author: Jellyfin authentication, JF1 (source: deployed 2.13.0)

- **Original failure.** On deployed 2.13.0 `search_library` answered "the library cannot be reached" and no station
  could start. The service sends the legacy `X-Emby-Token: <key>` header (`src/mcp_service.py` `search_library`,
  `src/station_stream.py` `Library._request`; the desktop's stream relay in `src/online_services.py` does too). The
  live Jellyfin has legacy authorization disabled. Verified against it: `X-Emby-Token` and `?api_key=` are answered
  401 on `/System/Info` and on `/Users/<id>/Items`; `Authorization: MediaBrowser Client="...", Device="...",
  DeviceId="...", Version="...", Token="<key>"` is answered 200.
- **Gap.** `FakeJellyfin` answered 200 to every request without looking at the credential, so criterion 7's check
  (`test_search_library_and_jellyfin_down`) passed. No criterion is weakened and no check is removed.
- **Original binding.** Criterion 7: "With read, ... a library search answer[s] from the service's store and
  Jellyfin (`JELLYFIN_URL`, `JELLYFIN_TOKEN`, `JELLYFIN_USER_ID`)." It now reads: the service presents the key to
  Jellyfin as `Authorization: MediaBrowser ..., Token="<key>"`, the form a current Jellyfin accepts, and in no URL.
- **Changed and new checks** in `tests/test_listening_o18m_oracles.py`:
  - `FakeJellyfin` answers 401 unless the request carries that header with the right key (helpers
    `jellyfin_authenticated`, `jellyfin_refuses`, `jellyfin_auth_faults`). `JellyfinFakeOracle` holds the controls:
    `X-Emby-Token`, `X-MediaBrowser-Token`, `X-Emby-Authorization`, `api_key`, `ApiKey`, a Bearer or Emby scheme,
    another key and no credential are all refused.
  - `test_search_library_authenticates_as_jellyfin_requires` (criterion 7) states the header explicitly.
  - `test_search_library_and_jellyfin_down` is unchanged and now depends on the same thing. O18S's `FakeLibrary`
    and O19O's suite use the same helpers and fake; see the Revisions of `listening-room-stations.md`.
- **On main c506f3c (2.13.0)** these fail: `test_search_library_authenticates_as_jellyfin_requires`,
  `test_search_library_and_jellyfin_down`, and O19O's checks that search the library.
- **Not covered by an oracle.** The desktop's loopback stream relay (`online_services._StreamHandler`) is checked only
  by the implementer's `tests/test_listening_online.py`, whose fixture records `X-Emby-Token` and accepts anything.
