# O19O: a public MCP route for claude.ai and ChatGPT

Proposed 2026-12-06 (acceptance author). The second half of P4 in [the programme](listening-room-programme.md);
[O18M](listening-room-mcp.md) shipped the first half and is not reopened here. This round is the plan and its
oracles only. Nothing in the cluster, DNS, Cloudflare or Authentik has changed, and nothing may change before the
operator confirms the exposure (see [Operator confirmation](#operator-confirmation-before-anything-is-applied)).

## Outcome

claude.ai and ChatGPT reach the `listening-mcp` service on appservice through one first-level `kotona.app` name
served by the existing cloudflared tunnel. They sign in with OAuth 2.1 at Authentik, as pre-registered clients. An
access token proves who is asking and that it was issued for this resource. What that identity may do is decided
by grants that the service itself holds and reads on every request. The LAN route of O18M keeps working unchanged,
and nothing that works on the LAN works through the tunnel.

## What the connectors require

Read on 2026-12-06 from the MCP authorization specification (revisions 2025-11-25 and 2026-07-28), Anthropic's
"Authentication for connectors" page, OpenAI's Apps SDK authentication page, vuoro-cloud's gateway and client
distribution contract, and appservice's tunnel, guard and Authentik configuration. Nothing here was tried against
a live connector. The [Unverified](#unverified) section lists what that leaves open.

| Requirement | claude.ai | ChatGPT | This plan |
|---|---|---|---|
| Resource server: `401` with `WWW-Authenticate: Bearer resource_metadata="…"` | required to start sign-in | supported | criterion 3 |
| Protected resource metadata (RFC 9728), `resource` equal to the URL the user entered | required | required | criterion 3 |
| `authorization_servers` | only the first entry is used | each entry is tried | exactly one issuer per resource |
| Authorization server metadata | RFC 8414 or OpenID Connect discovery | either | Authentik's OpenID Connect discovery |
| PKCE S256, advertised in `code_challenge_methods_supported` | always sent | metadata without the field is unsupported | Authentik (unverified) |
| Client registration | client metadata document, dynamic registration, or a client id (and optional secret) the user enters when adding a custom connector | client metadata document (preferred), dynamic registration, or a predefined client | pre-registered confidential clients only |
| Redirect URI | `https://claude.ai/api/mcp/auth_callback` | shown on the connector's page: `https://chatgpt.com/connector_platform_oauth_redirect`, or `https://chatgpt.com/connector/oauth/{callback_id}` when the server gives no RFC 9207 `iss` | exact match, registered per client |
| `resource` parameter (RFC 8707) | sent | sent on both requests; the token should carry it as `aud` | see "How the token audience is bound" |
| The server validates the audience | MUST (spec) | MUST (spec) | criterion 5 |
| Egress | `160.79.104.0/21`, for the MCP server and for the authorization server's discovery and token endpoints | published ranges | WAF lists (operator) |

The programme chose pre-registered clients (P4, and Decision 5 for vuoro-cloud's model). The 2025-11-25 revision
ranks pre-registration first when a client has it, and the 2026-07-28 revision deprecates dynamic registration.
The service therefore serves no registration endpoint and Authentik is not asked to offer one.

## Threat model

What is protected: the library's contents and the listener's habits (what is saved, what plays, whether someone
is home), the stations and rooms saved on the service, sound in the home (perform), the LAN tokens, the OAuth
client secrets, and Authentik itself, whose token endpoint becomes reachable from one more network.

| # | Who or what | What they try | What stops it |
|---|---|---|---|
| T1 | Anyone on the internet | Read or call anything without signing in | Criteria 3–5 and 8: discovery documents only; every other request is refused before its body is read |
| T2 | Another customer of the same connector cloud (same egress addresses, so an address list cannot tell them apart) | Point their own connector at the name | Criteria 5 and 6: the address is never a credential; a valid token of an enrolled subject is |
| T3 | Someone with an Authentik account who was not enrolled | Sign in and use the tools | Criterion 6: a valid token of an unenrolled subject gets `403` and nothing; Authentik's application policy is a second barrier, not the only one |
| T4 | A token issued to another application of the same Authentik (the GPT Action's client, any other) or to the other connector | Replay it here | Criterion 5: issuer and audience are checked by the service for each resource |
| T5 | Someone holding a LAN client or desktop token | Use it from outside | Criteria 2 and 7: LAN tokens are refused on the public listener, and the LAN listener still refuses the tunnel |
| T6 | A client forging `X-Forwarded-For`, `Host`, `Origin` or Cloudflare headers | Look like a LAN client, escape a rate limit, or poison the discovery document | Criteria 3, 7, 13 and 14 |
| T7 | The model in the chat, steered by text it read (prompt injection) | Delete or overwrite stations, start sound at home | Criteria 9–11: read only by default, configure never public, perform only when the operator opted in and named the target; Play here still needs the listener's choice on the desktop |
| T8 | A wrong or hostile tunnel row (the tunnel is remote-managed, so its rows are outside Git and outside the guard) | Publish the LAN listener, or another path | Criteria 2 and 4: each listener refuses the other's credentials, and the public listener serves nothing but its resources |
| T9 | Floods of requests or of bad tokens | Exhaust the service, or make it hammer Authentik with introspection calls | Criterion 14, and the edge rate-limit rule |
| T10 | A leaked log, backup or state volume | Recover a credential | Criteria 15 and 16 |
| T11 | An Authentik outage, or its key or secret rotated | Fail open | Criterion 5: every failure to get a clear "active" answer is a refusal |

Accepted, and stated to the operator before confirmation:

- Cloudflare terminates TLS, so it can read access tokens and tool results. Anthropic and OpenAI receive whatever
  the tools return: library titles, saved stations, and (with perform) what a desktop is playing.
- Authentik's token endpoint and discovery documents for the new providers become reachable from Anthropic's and
  OpenAI's ranges. Today the machine endpoints answer only OpenAI's Actions ranges.
- Out of scope: a compromised Authentik, Cloudflare, Anthropic or OpenAI account, and a compromised cluster.

## Architecture and interface contract

### Two listeners in one service

`serve` gains a second listener. `--listen` stays the LAN listener of O18M, with every rule it has. `--public-listen
HOST:PORT` with `--public-config FILE` adds the public listener. The two share the state directory, the stations and
rooms, and the desktop links, and nothing else:

- The public listener serves only the configured resources and their metadata documents. It has no `/mcp`, no
  `/desktop/link`, no `/desktop/play`, no `/healthz`, and no authorization-server endpoint.
- The LAN listener serves none of the public paths and accepts no access token.
- Routing decides which listener a request reaches: the public HTTPRoute points at the public port, the LAN route at
  the LAN port. If either route is wrong, the request meets a listener that refuses its credential. A header that
  marks a request as public was rejected, because a route that forgets the header would fail open.

### Public resources

The configuration is a JSON file with no secret in it:

```json
{
  "resources": [
    {
      "name": "claude",
      "resource": "https://<public-name>/claude/mcp",
      "issuer": "https://<auth-public-name>/application/o/listening-mcp-claude/",
      "introspection_endpoint": "https://<authentik>/application/o/introspect/",
      "client_id": "listening-mcp-claude",
      "client_secret_env": "LISTENING_OAUTH_SECRET_CLAUDE",
      "audience": "listening-mcp-claude",
      "scopes": ["openid"],
      "grants": ["read"]
    }
  ],
  "limits": {"failed_auth_per_minute": 10, "requests_per_minute": 120, "anonymous_per_minute": 60}
}
```

- `resource` is the URL the user types into the connector. Its path is the path the listener serves. It is `https`
  and has a path.
- One resource per pre-registered client. Authentik gives each provider its own issuer and client id, and claude.ai
  uses only the first `authorization_servers` entry, so a resource names exactly one issuer.
- `audience` defaults to `client_id`. `grants` defaults to `["read"]`. `scopes` and `limits` are optional.
- `client_secret_env` names the environment variable that holds the client's secret, as `JELLYFIN_TOKEN` is passed
  today. A `client_secret` key in the file is refused.
- `introspection_endpoint` is `https`; plain `http` is accepted only for a loopback host.
- `bearer_shape` is `jwt` (the default) or `any` (revision 2026-12-07b). With `jwt`, a bearer that is not three
  dot-separated, non-empty base64url segments is refused with `401` before any call to the authorization server.
  `any` turns that check off for the resource. Another value is refused at start.

### Discovery endpoints

- `GET /.well-known/oauth-protected-resource<path>` for each resource (RFC 9728, the well-known segment inserted
  before the resource's path) answers without a token:
  `{"resource": …, "authorization_servers": [issuer], "bearer_methods_supported": ["header"]}`, plus
  `scopes_supported` when `scopes` is configured.
- With more than one resource there is no document at the root `/.well-known/oauth-protected-resource`.
- A request to a resource without a valid token gets `401` and
  `WWW-Authenticate: Bearer resource_metadata="<origin>/.well-known/oauth-protected-resource<path>"`. When a token
  was sent and refused, the header also carries `error="invalid_token"`.
- Every value in these answers comes from the configuration. The `Host` header and `X-Forwarded-Host` are never
  used to build them.
- Authorization-server metadata is Authentik's own document at
  `<issuer>.well-known/openid-configuration`. The service serves none.

### How the token audience is bound

The service validates every access token by RFC 7662 introspection at `introspection_endpoint`, on every request,
authenticating with the client id and secret of the resource the token was presented to. A token is accepted only
when all of these hold in the answer:

- `active` is exactly `true`;
- `iss` equals the resource's `issuer`, compared as strings;
- `aud` (a string or a list) contains the resource's `audience`, compared as strings;
- `exp` is a finite number in the future;
- `sub` is a non-empty string;
- `token_type`, when present, is `Bearer` in any case (revision 2026-12-07); `access_token` and every other value
  are refused (settled 2026-12-07b);
- `nbf`, when present, is a number that is not in the future (revision 2026-12-07);
- no key appears twice in the answer (revision 2026-12-07).

Anything else is a refusal: a missing field, another type, an answer that is not JSON, an error status, a refused
client secret, no answer within 10 s, or no connection. No positive answer is cached.

The client's credentials must reach the authorization server as they are, whatever characters the secret holds
(revision 2026-12-07). In HTTP Basic, the id and the secret are each form-urlencoded before they are joined, as
RFC 6749 section 2.3.1 says. Sending them in the form body is the other allowed way.
In Basic, a space travels as `%20`, not as `+` (revision 2026-12-07b): Authentik percent-decodes the header and
leaves a `+` as it is, and `%20` is the one form that both that reading and a strict form decoder accept.

**Why the shape is checked (revision 2026-12-07b).** Authentik introspects refresh tokens as well as access tokens
and sets no `token_type`, so the answer alone cannot tell them apart. Its access tokens are signed JWTs and its
refresh tokens are not. The shape check is therefore what refuses a refresh token with Authentik, and the
`token_type` rule stays for servers that do set it. The shape proves nothing else: a JWT-shaped bearer is still
introspected, and the service never verifies a signature.

Two bindings are supported by the same check:

- **Authentik (first choice).** Authentik's access tokens carry the client id as `aud`, and it is not known to honour
  the RFC 8707 `resource` parameter. Each provider is therefore dedicated to one resource and used by nothing
  else, and `audience` is its client id. A token issued to any other provider fails the `aud` check, and
  Authentik also only introspects a token for the provider that issued it. This is the same reading as the
  audience check of the service behind the existing GPT Action on appservice.
- **An authorization server that honours RFC 8707.** `audience` is the resource URL.

Introspection was chosen over verifying a signed token locally because revocation at Authentik then takes effect
on the next request, appservice already uses it for the same purpose, and the service stays free of a
cryptography dependency. The cost is one call to Authentik per request and a public route that is down when
Authentik is.

### How OAuth identities map to the existing grants

- The service keeps *identities* in its state directory, beside the LAN tokens. An identity is a name, a resource,
  a subject (`sub`), a set of grants from read, compose, perform and configure, and perform targets.
- `listening-mcp identity add|revoke|list` manages them, as `token` manages LAN tokens. Adding a name again
  replaces it. The store is read on every request.
- A valid token whose `(resource, sub)` matches no live identity gets `403` on every method.
- The effective grants of a request are the identity's grants that are also in the resource's `grants` ceiling.
  From there on, the request is handled as O18M handles a client token: grant before arguments, perform targets
  named, refusals without effect.
- No OAuth scope carries a grant. The token says who and for which resource; authority lives in the service's
  store, where revoking it is immediate. `scopes` exists only so the connectors request what Authentik needs.

### LAN tokens stay LAN-only

- A LAN client token or desktop token presented on the public listener gets `401`, whatever address the request
  claims. The service recognises it locally and does not send it to the authorization server.
- An access token presented on the LAN listener gets `401`, on `/mcp` and on the desktop paths.
- The LAN listener keeps refusing any request with a Cloudflare header, a client outside its allow-list, or an
  Origin that is not allowed. The allow-list never applies to the public listener, as a permission or otherwise.

### The client address and X-Forwarded-For

The public listener uses the client address for two things only: rate limits and logs. It is the direct peer, or,
when the peer is a `--trusted-proxy`, the right-most `X-Forwarded-For` hop that is not a trusted proxy. Cloudflare
appends the address it saw, and the Gateway appends the tunnel pod, so the left of the header is the client's own
text and is never read. A right-most hop that is not an address is refused with `400` or `403`. `Cf-Connecting-Ip`
is not trusted.

### Rate limits

Three budgets, each a count per rolling minute, kept in memory:

| Budget | Key | Default | Counts |
|---|---|---|---|
| `failed_auth_per_minute` | client address | 10 | requests whose bearer token was refused |
| `requests_per_minute` | identity (resource and subject) | 120 | requests of an enrolled identity |
| `anonymous_per_minute` | client address | 60 | requests without a bearer token, the metadata documents included |

A request over a budget gets `429` with `Retry-After` and has no effect. While an address is over its failed
budget, no request with a bearer token from it causes an introspection call, except one whose token was accepted
recently (below). The edge rate-limit rule stays the first line; these budgets are what the service guarantees by
itself.

**Lockout (revision 2026-12-26).** An IPv6 client address counts with its /64. A fourth budget,
`failed_auth_total_per_minute` (default twelve times `failed_auth_per_minute`), bounds the failed introspections of
all addresses together; past it a token is refused with `503` and `Retry-After`, unasked. The digest of a token that
was accepted for an enrolled identity is remembered for an hour (at most 256 digests, in memory). Such a token skips
both failed budgets, and 4 of the 16 introspection slots are kept for such tokens. It is still introspected, and its
identity still read, on every request; a `401` or a missing identity forgets it. No answer is cached.

**No amplification (revision 2026-12-07).** A token that will be refused anyway must not cost one call to the
authorization server per request. For one client address in one minute, the introspection calls that end in a
refusal number at most `failed_auth_per_minute`, whatever the reason: an invalid token (`401`), an unenrolled
subject (`403`) or an identity over its requests budget (`429`). How the service keeps to the bound is the
implementer's choice. Two things it may not do: remember a positive answer as authority, or keep refusing a
subject after it has been enrolled.

**A refusal without a call draws on no budget (revision 2026-12-07b).** The service may refuse to start one more
introspection call while many are in flight. That refusal is a `503` with `Retry-After`. It is not a failed token
and does not count against the address's failed budget.

### Which tools are exposed publicly

Less by default:

- A resource without `grants` offers the read tools only.
- `grants` may add compose and perform. `configure` in a ceiling is refused at start: `update_station` and
  `delete_station` are not offered publicly in O19O.
- `tools/list` on a resource shows only the tools whose grant is in its ceiling. A tool outside it cannot be
  called, whatever the identity holds.
- `list_history` and `list_taste` are not offered publicly, whatever the ceiling and the identity (revision
  2026-12-26): a desktop's listening history does not go to a connector's vendor.
- Token and identity management are never tools.

Recommended first deployment: read and compose for both connectors, perform for neither. Perform is a separate
choice in the confirmation, because it lets a cloud chat start sound in the home.

### What the oracles call

Everything else is the implementer's choice.

- `mcp_service.py serve --listen HOST:PORT --state DIR --public-listen HOST:PORT --public-config FILE
  [--allow CIDR]... [--trusted-proxy CIDR]... [--allow-origin ORIGIN]...`. `--trusted-proxy` and `--allow-origin`
  apply to both listeners. `--public-listen` and `--public-config` are given together or not at all.
- `mcp_service.py identity add NAME --state DIR --resource RESOURCE --subject SUB --grants LIST [--target T]...`
  (`LIST` may be empty), `identity revoke NAME --state DIR`, `identity list --state DIR`.
- The configuration keys above, and RFC 7662 introspection as an `application/x-www-form-urlencoded` `POST` with
  the `token` field and the client's credentials (HTTP Basic or in the form).

## Acceptance

### A. Reach

1. **One public name, and nothing else public.** One first-level `kotona.app` name reaches the public listener
   through the existing tunnel, for the resource paths and their metadata paths only. The public exposure guard
   passes with the new entries added in the same appservice commit as the route. Nothing is applied before the
   operator's confirmation. (Deployed probe.)
2. **The LAN listener is unchanged.** Every O18M criterion still holds with the public listener running. A request
   with a Cloudflare header is refused with `403` on the LAN listener whatever its token and `X-Forwarded-For`. The
   LAN listener serves no public resource path (`404`) and no public metadata.
3. **Discovery.** Each resource's metadata document and `401` challenge are as "Discovery endpoints" states, and
   do not change with the `Host` header.
4. **Nothing else on the public listener.** Every other path answers `404` for `GET` and `POST`, with no
   credential, a LAN token, a desktop token or a valid access token: `/`, `/mcp`, `/healthz`, `/desktop/link`,
   `/desktop/play`, `/.well-known/oauth-authorization-server`, `/.well-known/openid-configuration`, `/register`,
   `/token`, `/authorize`, and near misses of a resource path. No desktop link opens there. `GET` on a resource
   with a valid token answers `405`.

### B. Tokens

5. **Only a valid access token for this resource.** A request to a resource is served only with a bearer token
   that passes every check in "How the token audience is bound". Each of these gets `401` on every method: no
   header, another scheme, an unknown, inactive or expired token, `active` that is not exactly `true`, a missing
   or wrong `iss`, `aud`, `exp` or `sub`, a token of the other resource, of another application or of a foreign
   issuer. A token in the query string, a cookie or another header is not a credential. When the authorization
   server answers nonsense, an error or a refusal of the service's own secret, cannot be reached, or does not
   answer within 10 s, the request is refused with `401` or `503`, the LAN listener keeps answering, and service
   resumes when the server does. The introspection call is authenticated with the credentials of the resource the
   token was presented to, and never carries the token in a URL.
   Revision 2026-12-07: an answer that describes a refresh token or any other non-access type, an `exp` that is no
   finite number, an `nbf` in the future or a key that appears twice is refused with `401` or `503`. A client secret
   that contains `+`, `%`, `:`, a space or `&` authenticates as itself.
6. **Enrolment.** A valid token whose subject has no live identity for that resource gets `403` on every method,
   including `initialize` and `tools/list`. An identity enrolled for one resource grants nothing on another.
7. **LAN tokens stay LAN-only, and access tokens stay public-only.** As "LAN tokens stay LAN-only" states, in both
   directions, with any `X-Forwarded-For`, and without the LAN token reaching the authorization server.
8. **A refusal gives nothing and does nothing.** Authentication comes before the body is parsed. No `401`, `403`
   or `429` answer contains a tool name, a station, room or library item, a desktop's status or a secret, and no
   refused request changes a station or room or reaches a desktop.

### C. Grants

9. **The public catalogue is within the ceiling.** As "Which tools are exposed publicly" states. Each listed tool
   declares the same grant as on the LAN.
10. **Every tool is checked against its grant.** For every tool in the LAN catalogue, including any the
    implementer adds, and for identities with no grant, each single grant, and all four: a call succeeds only if
    the identity holds the tool's grant and the resource's ceiling contains it. Every other call is refused
    without effect, and when the grant is within the ceiling the refusal names it. Read, compose and perform each
    work where both allow them. Composing plays nothing.
11. **Perform reaches only a named target.** `play`, `transport` and `session_status` act on a target only when
    the identity names it. No other desktop receives anything.
12. **Revocation on the next request.** Revoking an identity, narrowing its grants, and revoking the token at the
    authorization server each take effect on the very next request, with the service running.

### D. Abuse

13. **The client address cannot be chosen by the client.** As "The client address and X-Forwarded-For" states:
    rotating the left of `X-Forwarded-For` does not escape a budget, a header from a peer that is no trusted proxy
    is ignored, and an unreadable right-most hop is refused without an introspection call.
14. **Rate limits.** The three budgets hold at their defaults and at configured values, with `429` and
    `Retry-After`, no effect, and no introspection call for an address over its failed budget. One identity or
    address over its budget does not limit another.
    Revision 2026-12-07: the bound in "No amplification" holds for an identity over its budget, for an unenrolled
    subject, and for a mix of refusals from one address. A subject enrolled afterwards is served on its next
    request from an address that is not limited.

### E. Configuration, secrets and the rest

15. **An unsafe configuration does not start.** `serve` exits with a message that names the problem, and no
    traceback, for: configure or an unknown grant in a ceiling, a secret variable that is unset or missing, a
    `client_secret` in the file, plain-`http` introspection off loopback, a resource that is not `https` or has no
    path, two resources on one path, a missing issuer, no resources, and either public option without the other.
16. **No credential in a log or in the state directory.** Neither holds an access token (accepted or refused), a
    client secret or a LAN token, after requests of every kind.
17. **Existing guarantees hold.** The O18M oracles, the full suite and the acceptance probes show no new failure.
    A service started without the public options behaves exactly as before. (Integration owner's run.)
18. **Documented.** The README covers the public listener, its configuration, identities and the connector setup
    for claude.ai and ChatGPT. `CHANGELOG` names the public route. The programme's P4 notes that O19O shipped.

### F. Deployed, after the operator's confirmation

19. **The deployed probe passes** ([listening-room-public-mcp-probe.md](listening-room-public-mcp-probe.md)),
    including one real connection from claude.ai and one from ChatGPT, or a recorded reason why a connector was
    left out.
20. **Rollback was rehearsed.** Removing the tunnel row makes the public name stop answering, and the LAN route
    keeps working, before the route is declared live.

## In this repository, and deployed

- **In this repository** (`tests/test_listening_o19o_oracles.py`, netguard: loopback only). The real
  `src/mcp_service.py serve` runs with both listeners on 127.0.0.1, against a fake authorization server, O18M's
  fake Jellyfin and fake desktops, and the real `token` and `identity` commands. The checks cover criteria 2–16.
  - The fake authorization server speaks RFC 7662 at Authentik's path and is a worst case on purpose: it answers
    `active: true` for any token it issued, whichever client asks. Issuer, audience, expiry and subject are
    therefore the service's own checks.
  - On main (`6a920fa`): 25 tests. The 6 self-tests pass (the fake server, the challenge reader, this plan's
    presence). The 19 product checks fail, none errors, each with the service's own message:
    `unrecognized arguments: --public-listen …`.
  - Before handing over, the author ran the suite against a throwaway reference stub, which is not committed. It
    passed every check. Then 28 deliberate violations were introduced one at a time, and each failed at least one
    product check: the audience, issuer or expiry not checked; `active` accepted when merely truthy; a LAN token
    accepted on the public path, or sent to the authorization server; an access token accepted on the LAN
    listener; the left-most `X-Forwarded-For` hop used; an unreadable hop treated as the peer; each of the three
    budgets missing; metadata built from the `Host` header; the ceiling ignored; configure allowed in a ceiling;
    an unenrolled subject given an empty session; enrolment not tied to the resource; positive introspection
    cached for 30 s; `/healthz` on the public listener; failing open when the server is down; no introspection
    timeout; a token accepted from the query string; introspection with another resource's credentials; Origin
    not checked; a secret accepted in the file; a tool name in a `401` or a `403`; tokens logged.
- **Deployed** ([the probe description](listening-room-public-mcp-probe.md)). Criteria 1, 19 and 20, and every
  fact the loopback suite cannot show: the tunnel's headers, the edge rules, real Authentik and the real
  connectors.

## The appservice change (described, not made)

The integration owner prepares it as one appservice change and does not merge it before the confirmation. Read
from appservice at `12ced213` and its LAN deployment branch; none of it was edited.

- **`media/listening-mcp`:** the two new `serve` options, a second Service port for the public listener, the
  configuration as a ConfigMap, the client secrets as a sops Secret passed in the environment, and the image that
  carries O19O.
- **Route:** an HTTPRoute for the public listener with exact paths only (each resource and its metadata path).
  The GPT Action's pattern needs no new Gateway listener or certificate: a LAN-style hostname on the `https` listener
  that only the tunnel row names as its origin Host. Authentik's pattern (`https-public` with an origin
  certificate for the first-level name) also works. Either way the cloudflared egress policy already allows the
  Gateway, so it needs no new origin. If the owner routes the tunnel straight to the pod instead, the egress
  policy changes and that is part of the confirmation.
- **Public exposure allowlist:** the new HTTPRoute, with exactly the hostnames and exposure paths the guard's
  `--inventory` prints, and the cloudflared entry's reason updated to name the new hostname.
- **Network policy:** `listening-mcp` may reach Authentik for introspection, as the GPT Action's service does. Ingress
  stays the Gateway.
- **Authentik (identity class):** one OAuth2 provider and application per connector in the blueprint, each
  confidential, with the authorization-code and refresh-token grants, the connector's exact redirect URI, an
  access-token validity of an hour or less, and a policy binding to a small group. Each provider is used by this
  resource and nothing else.
- **Cloudflare (dashboard or API, outside Git):** the tunnel's public hostname rows for the new name (the resource
  and metadata paths, then a catch-all `404`), a WAF rule that blocks the name for sources outside the connector
  ranges, the machine-endpoint rule and the Access bypass application extended to the new providers' paths and to
  Anthropic's range, and the one rate-limit rule extended to the new name.

## Operator confirmation before anything is applied

Nothing in this section has happened. The integration owner brings the operator one message that contains:

1. the appservice change as an unmerged pull request, with `mise run validate` green on it and the guard's
   `--inventory` difference against main pasted in;
2. the list of Cloudflare changes, row by row and rule by rule, as they will be entered;
3. the oracle result on the implementation (all of `tests/test_listening_o19o_oracles.py` passing) and the release
   that carries it;
4. the choices below, each with its default.

| Choice | Default | Outcome of the alternatives |
|---|---|---|
| Expose at all | no | Without it O19O stops at a tested, unexposed listener |
| Public name | `listen.kotona.app` | Any first-level name the edge certificate covers; it appears in public DNS and certificate logs |
| Connectors | claude.ai only, at first | With ChatGPT: a second resource and provider |
| Ceiling per connector | read, at first | With compose: stations can be saved from a chat. With perform: a chat can start, pause and stop sound on the named desktop |
| Who is enrolled | the operator's own Authentik account | Each further person is one `identity add` |
| A temporary `probe` resource and Authentik provider for the deployed probe | yes, removed at its end | No: audience and revocation are checked against real Authentik only by observation |
| Authentik's machine endpoints open to Anthropic's range | yes (claude.ai cannot sign in otherwise) | No: ChatGPT only |
| Library and playback details leave the home to Anthropic and OpenAI | accepted | Not accepted: do not expose |

The operator confirms by answering, in the session or on the pull request, with this sentence filled in:

> I confirm the O19O public exposure: `<name>` through the appservice tunnel to the listening-mcp public listener,
> connectors `<list>`, ceilings `<per connector>`, appservice commit `<sha>`.

**A desktop target shares listening history.** An identity that names `desktop:<session>` lets the connector's
vendor read what that desktop plays, and a vendor that asks over time holds its listening history. The history and
taste tools are withheld on the public listener, but `session_status` is not. The first exposure is therefore
claude.ai only, read-only (`"grants": ["read"]`), with no target on any identity, whatever the table's defaults
allow later.

A different commit, name, connector or ceiling needs a new confirmation. After it, the order is:

1. merge the appservice change (with no tunnel row, nothing is reachable from outside), and run the O18M deployed
   probe again;
2. enter the WAF and Access rules, then the tunnel rows;
3. run the deployed probe's negative checks before any identity exists;
4. enrol the identity, connect the connectors, and run the rest of the probe;
5. rehearse the rollback's first step once, and restore.

Steps 2 and 5 need the Cloudflare dashboard or the API credentials the appservice documentation designates. The
integration owner checks which of the two it can use before asking the operator to do them.

## Rollback

Each step stands alone, in order of speed. The LAN route is untouched by all of them.

1. **Seconds, no Git change:** delete the tunnel's public hostname rows for the name. The CNAME goes with them.
   Check from outside the LAN that the name no longer answers.
2. **Seconds, on the service:** `listening-mcp identity revoke NAME --state DIR` for every identity (`identity list
   --state DIR` names them; `DIR` is the running service's state directory). Every public request then gets `403`.
3. **Minutes, at Authentik:** end the tokens themselves: delete the user's access and refresh tokens, or deactivate
   the user, or rotate the provider's client secret (and the service's copy) and restart the Authentik worker.
4. **Full removal:** revert the appservice change (the options, the port, the route, the allowlist entries, the
   network policy rule and the blueprint providers), remove the WAF and Access additions and the address list,
   rotate both client secrets and restart the Authentik worker.

**What does not revoke (revision 2026-12-26).** On Authentik 2026.11.1, removing the application's group or user
binding, or the application itself, does not stop access: introspection and refresh check neither, and each refresh
rotates the refresh token with a new lifetime. A binding only stops new sign-ins. Revocation is step 2, or step 3.

Roll back at once on: any `2xx` to a negative check of the probe, a credential found in a log, a burst of `4xx`
or `429` that nobody can explain, an Authentik lockout of a household account, or a cloudflared crash loop.

## Ownership

- **Acceptance author (independent):** this plan, `tests/test_listening_o19o_oracles.py` and the deployed probe's
  description, and the probe script once the names exist. Owns the adversarial scenarios and records every
  criterion revision below. Never weakens a criterion to make it pass.
- **Implementer:** everything under `src/` and `nix/`, the README, the CHANGELOG, the programme note and
  implementation tests. Owns the design inside the interface above, the decomposition and repair. Does not edit
  the oracles.
- **Integration owner (the coordinator):** merges `test/o19o` together with the implementation (the suite fails on
  main until then), runs the full suite and the nix build, and releases. Owns the appservice change, brings the
  confirmation to the operator, applies the change after it, and runs the deployed probe. It is the only writer
  to the appservice branch and the only one who applies anything.
- **Operator:** the confirmation, the Cloudflare steps that need the dashboard, and adding the two connectors in
  claude.ai and ChatGPT.

## Escalate when

- Authentik cannot serve the connectors: its metadata lacks `code_challenge_methods_supported` with `S256`, it
  rejects the `resource` parameter, or a connector cannot find its metadata under a per-provider issuer. The
  programme's fallback is the service's own authorization server, modelled on vuoro-cloud's. That is a new
  interface: criterion 4 and "Discovery endpoints" would change, by a recorded revision with new oracles.
- Authentik's introspection answer lacks `iss`, `aud`, `exp` or `sub`, or stays active after the token is revoked.
  The check is not relaxed silently; the binding is redesigned in a revision.
- A connector cannot use a pre-registered client at all.
- The service does not see the real client address behind the tunnel, so the right-most untrusted hop is not the
  address Cloudflare saw.
- A connector insists on a protocol revision the service does not speak, or sends an `Origin` header.
- A criterion conflicts with an O18M guarantee.

## Known gaps

- **Lockout from a shared address.** claude.ai and ChatGPT each arrive from a few addresses that all their
  customers share. Another customer who sends ten bad tokens a minute can keep the failed budget full and make
  the route answer `429` to the operator too. It costs availability of the public route only. The LAN is not
  affected, and no data or authority is exposed. Since 2026-12-26 a token accepted within the last hour is not
  refused this way. A token not seen before (the first one, or the one a refresh returns) still can be, by a shared
  address over its budget or by the budget of all addresses.
- **No grant on the consent screen.** Authentik's consent shows scopes, not grants. What a connector may do is
  visible in `identity list` and in the resource's ceiling.
- **Audience by dedicated provider.** With Authentik, the audience is the provider's client id, not the resource
  URL. It binds only as long as each provider serves one resource, which Git review of the blueprint must keep.
- **Authentik is on the request path.** Every public request costs one introspection call. An Authentik outage
  closes the public route.
- **Budgets live in memory.** A restart resets them, and they assume the one replica the service runs with.
- **The tunnel's rows are outside Git.** The guard sees the route and the allowlist, not the dashboard. The probe
  and the two listeners' mutual refusals are the check on a wrong row.
- **No dynamic registration and no client metadata documents.** Claude Code's own OAuth client and a directory
  listing are not served. Claude Code and Claude Desktop keep using the LAN.
- **The oracles stop at loopback.** TLS, the tunnel's headers, the edge rules, real Authentik answers and the real
  connectors are only in the deployed probe.
- **A `station:` target** stays unavailable until O18S, as in O18M.
- **Timing tells a LAN token from an unknown one** (added 2026-12-07; narrowed 2026-12-07b: with `bearer_shape`
  `jwt`, every bearer that is not JWT-shaped is refused without a call, a LAN token among them, so the difference
  remains only on a resource set to `any`). A LAN token is refused without a network
  call, while an unknown token waits for introspection. Someone who already holds a string can therefore learn
  from the public route whether it is a live LAN token. It still opens nothing there, and the alternative, sending
  LAN tokens to the authorization server, is worse.
- **Sixty seconds of `429` without an attacker** (added 2026-12-07). An Authentik outage, or a user's own expired
  tokens being retried, can fill the failed budget of a connector's shared egress address. Every user of that
  connector then gets `429` for up to 60 s. The "No amplification" bound makes this more likely, because
  unenrolled and over-budget refusals now draw on the same budget. It is the price of bounding the calls to
  Authentik.

## Unverified

Each is a step of the deployed probe or an escalation condition above.

1. That the deployed Authentik's discovery document lists `S256` in `code_challenge_methods_supported`.
2. That claude.ai and ChatGPT find Authentik's metadata at `<issuer>.well-known/openid-configuration`, the third
   form in the specification's order for an issuer with a path.
3. That Authentik ignores, rather than rejects, the `resource` parameter, and that its access tokens carry the
   client id as `aud`. A third-party compatibility table says Authentik supports neither RFC 8707 nor dynamic
   registration. Authentik's own documentation was silent on both when read.
4. Which fields Authentik's introspection answer carries, and that it reports a revoked token inactive at once.
   The GPT Action's service shows that the endpoint works and is used for an audience check; the fields were not read.
5. Which of ChatGPT's two redirect URIs applies with Authentik (the stable one needs RFC 9207 `iss`), and whether
   the ChatGPT plan in use offers a predefined client for a custom connector. OpenAI's page names the option
   without detail.
6. That claude.ai's custom connector dialog accepts and keeps a client id and secret. Anthropic's page documents
   it; public issue reports describe the fields not saving. Whether `https://claude.com/api/mcp/auth_callback` is
   also needed: vuoro-cloud registers both, Anthropic's page names only the claude.ai one.
7. The connector egress ranges: `160.79.104.0/21` is from Anthropic's page as read; OpenAI's connector ranges may
   differ from the Actions list the WAF holds today, and were not read.
8. The header chain: that Cloudflare appends the address it saw to `X-Forwarded-For`, the Gateway appends the
   tunnel pod, and the trusted-proxy range covers both hops and nothing a client can occupy.
9. Whether either connector sends an `Origin` header.
10. That both connectors work with a server that speaks protocol revisions 2025-06-18 and 2025-03-26 only. The
    2026-07-28 revision exists; what the connectors send was not observed.
11. The state of the Cloudflare dashboard (rules, Access applications, lists). It is not in Git, and it was not
    opened.
12. vuoro-cloud's own claude.ai and ChatGPT routes are marked `actual_current_client_lab: pending`, so the design
    this plan copies has no recorded real-client proof either.
13. Whether Authentik decodes HTTP Basic client credentials as RFC 6749 section 2.3.1 says. If it does not, an
    encoded secret with `+`, `%` or `:` fails there, and the form body or a secret without those characters is the
    way out. The probe records which form the service used and that it authenticated.
14. Whether Authentik's introspection answers `active: true` for a refresh token, and what `token_type` it gives.
    The probe's step 12a decides it against the real server. (2026-12-07b: the coordinator's reading of upstream
    Authentik's introspection view says it does introspect refresh tokens and never sets `token_type`. The
    deployed version was not checked.)
15. That the deployed Authentik's access tokens are JWT-shaped and its refresh tokens are not. The default
    `bearer_shape` rests on it; step 12a checks both.

## Decisions taken in this plan

- Pre-registered confidential clients, one Authentik provider and one resource path per connector.
- Authentik first, by introspection on every request; the service's own authorization server only by revision.
- Authority in the service's identity store, not in OAuth scopes; an unenrolled subject gets nothing.
- A second listener, not a header or a path on the first one.
- Public tools: read by default, compose and perform by opt-in per resource, configure never.
- Client secrets from the environment; the configuration file holds none.
- A static bearer header, which claude.ai's custom connectors also accept, was rejected: it would put a
  long-lived, LAN-style token in a cloud account and leave no sign-in to revoke.

## Revisions

### 2026-12-06, acceptance author: first version

Plan, oracles and the probe description, written before any implementation. On main the product checks fail as
stated above. No criterion has been revised.

### 2026-12-07, acceptance author: strengthening (source: independent security review of `feat/o19o` at `caaff78`)

The review found gaps the suite did not cover. No criterion is weakened. Criteria 5 and 14 are extended, and the
contract sections above carry the new rules, each marked with this date. The original text is otherwise unchanged.

1. **Introspection amplification (criterion 14).**
   - Original failure: at `caaff78`, 30 requests of an identity over its requests budget made 30 introspection
     calls, and so did 30 requests of an unenrolled subject. The `403` gave the failed budget back, so nothing
     bounded them.
   - Bound chosen: for one client address in one minute, at most `failed_auth_per_minute` introspection calls end
     in a refusal, whatever the reason. It reuses the number the operator already tunes. It allows both obvious
     repairs: counting every refused introspection against the address, or recognising a token already seen.
   - Check: `Forwarded.test_introspection_is_not_amplified`, with budgets of 5 failed and 20 requests and floods
     of 30. It covers an identity over its budget, an unenrolled subject, and a mix of five kinds of refusal from
     one address. It also checks that another identity is still served and that the unenrolled subject, once
     enrolled, is served on its next request from another address.
2. **Client secrets with reserved characters (criterion 5).**
   - Original failure: `caaff78` joins the raw id and secret into HTTP Basic. A server that follows RFC 6749
     section 2.3.1 decodes `plus+plus` as `plus plus`, and the service then refuses every request.
   - Check: `Audience.test_client_secret_with_reserved_characters`, six secrets with `+`, `%`, `:`, a space, `&`,
     `=`, `/`, `?` and `#`. The fake authorization server now decodes Basic as the RFC says and still accepts the
     form body. Its self-test has a negative control: the raw secret is another secret.
3. **Non-access tokens (criterion 5).** An answer whose `token_type` is `refresh_token` (also capitalised, or as
   the URN), `id_token`, `N_A`, empty or not text is refused. Absent and `Bearer` in any case are accepted.
4. **Answers a JSON library would wave through (criterion 5).** `exp` of `1e999`, `Infinity` or `NaN`; `active`,
   `aud`, `iss` or `sub` appearing twice, in either order; `nbf` in the future or not a number. Items 3 and 4 are
   `Nothing.test_answers_that_are_not_a_live_access_token`, with positive controls for no `token_type`, lower-case
   `bearer`, a past `nbf`, a fractional `exp` and the raw answer itself.
5. **Deployed probe.** Step 12a: a real Authentik refresh token presented as a bearer gets `401`.
6. **Known gaps.** Two added: timing tells a LAN token from an unknown one, and up to 60 s of `429` on a shared
   egress address without an attacker.

**Results.** 29 tests now: 7 self-tests and 22 product checks.
- On main (`5c8d036`): the 7 self-tests pass. The 22 product checks fail, none errors, each with
  `unrecognized arguments: --public-listen …`.
- On `caaff78`: 26 pass and 3 fail, the three new checks. Each stops at its first finding: `plus+plus` reached the
  server as another secret; 30 requests over the budget made 30 introspection calls (at most 5); a refresh token
  was served `initialize` with `200`. By reading the code, the unenrolled flood, `1e999`, the doubled keys and
  `nbf` fail there too; the run does not show them, because each test stops at its first failure.
- Control: the throwaway reference stub, extended and still not committed, passes all 29. Eight more violations,
  one at a time, each failed a new check: Basic sent raw, refresh tokens accepted, an infinite `exp` accepted,
  doubled keys accepted, `nbf` ignored, no bound for an over-budget identity, no bound for an unenrolled subject,
  and an unenrolled subject remembered for 60 s after enrolment.

### 2026-12-07b, acceptance author: strengthening (source: the follow-up security review; `feat/o19o` at `d33be48`)

No criterion is weakened. Criteria 5, 14 and 15 are extended; the contract sections carry the rules, marked 07b.

1. **Refresh tokens: `bearer_shape` (criterion 5).**
   - Finding: upstream Authentik introspects refresh tokens and never sets `token_type`, so the rule of the earlier
     revision cannot refuse one. The coordinator directed a per-resource `bearer_shape`, `jwt` by default.
   - Check: `Nothing.test_bearer_shape_is_checked_before_introspection`. On two resources, one on the default and
     one that states `jwt`, eleven bearers that are not three base64url segments get `401` and cause no
     introspection call, although the fake server would call each active. A JWT-shaped bearer is introspected,
     also when nobody issued it. On a resource set to `any`, the same opaque bearers are served, and an inactive
     one is still refused. An unknown `bearer_shape` does not start (criterion 15).
   - The fixture changed with it: like Authentik, the fake server now issues JWT-shaped tokens and sets no
     `token_type`. Every other product check therefore runs on the default shape.
   - Whether a shape refusal draws on a budget is left open; the check uses a fresh address for each bearer.
2. **Cap pressure (criterion 14).**
   - Finding: at `d33be48` the refusal from the local introspection cap carried no `Retry-After`.
   - Check: `Forwarded.test_a_refusal_without_an_introspection_call_draws_on_no_budget`. Sixty requests at once
     against a hanging server fill whatever cap there is. Then 150 one at a time, with a failed budget of 100:
     each refused without a call must be `503` with `Retry-After`, and afterwards a fresh token from the same
     address is served. A service with no cap passes on the first part alone.
   - The first draft of this check sent everything at once and required `503`. Against `36bedac` it failed about
     half the time with `429`, because that implementation holds the address's budget for calls in flight. That
     is a fair way to keep the "No amplification" bound, so the check was changed before commit: at once, `429`
     or `503`, each with `Retry-After`; one at a time, `503` only.
3. **`token_type` settled.** Only `Bearer`, in any case, or no `token_type`. The oracle now refuses `access_token`
   explicitly and has `Bearer` as a positive control. A JSON `null` is not tested either way.
4. **Basic encoding matched to Authentik.** The fake server now percent-decodes Basic credentials and leaves `+`
   alone, as Authentik does. A secret with a space authenticates only when the space is sent as `%20`. The
   self-test has two negative controls: the raw secret, and the secret with the space sent as `+`.
5. **Deployed probe.** Step 12a also confirms that Authentik's access tokens are JWT-shaped and its refresh tokens
   are not.

**Results.** 31 tests now: 7 self-tests and 24 product checks.
- On main (`5c8d036`): the 7 self-tests pass. The 24 product checks fail, none errors, each with
  `unrecognized arguments: --public-listen …`.
- On `d33be48`: 27 pass and 4 fail: `unknown key bearer_shape`; no `Retry-After` on the cap's `503`; `token_type`
  `access_token` served with `200`; a secret with a space sent as `+` in Basic.
- On `36bedac`: all 31 pass.
- Control: the reference stub, extended and not committed, passes all 31. Six more violations each failed a
  check: no shape check, the shape checked only after introspection, cap refusals counted against the failed
  budget, no `Retry-After` on the cap's refusal, `access_token` accepted, and a space sent as `+`.

### 2026-12-26, hardening (source: a security review of `cafe266`)

Criteria 9, 10 and 14 change; the contract sections carry the rules.

1. `list_history` and `list_taste` are withheld from the public listener (criteria 9 and 10). The oracle excludes
   exactly these two from "every tool within the ceiling is offered" and from "the refusal names the grant".
2. A token accepted recently is introspected although its address is over the failed budget (criterion 14). The
   oracle's line now uses a token the service has not seen.
3. IPv6 budgets count per /64, and `failed_auth_total_per_minute` bounds all addresses together.
4. The rollback no longer claims that removing a binding or an application stops access.
