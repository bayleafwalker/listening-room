# O19O: the deployed probe

Owned by the O19O acceptance author. It belongs to [the public MCP plan](listening-room-public-mcp.md) and covers
its criteria 1, 19 and 20, plus every fact the loopback oracles cannot show. **It is run only after the operator
has confirmed the exposure** with the sentence that plan gives, and after the appservice change is merged. Until
then this is a description: no script exists, because the names, paths and providers are the confirmation's
choices. The acceptance author writes `tests/probes/listening-o19o-deployed.py` from this description once they
are fixed. Like the O18M probe, it prints PASS and FAIL lines, writes `o19o-deployed-acceptance.json`, starts no
sound, and is not part of the GUI acceptance manifest.

The integration owner runs it and records the result in the plan's revision log. Any `2xx` to a check marked
**negative** is a rollback trigger: stop, do step 1 of the plan's rollback, then report.

## What it needs

- **Three places to run from:** a LAN host, a host outside the LAN whose public address is on no list (a phone on
  mobile data is enough for the manual checks), and the same or another outside host whose address the operator
  adds to a temporary WAF list, `o19o_probe`, for the duration.
- **A temporary third resource, `probe`.** No one can hold a token that Authentik issued to claude.ai or ChatGPT,
  so the probe needs a real Authentik token of its own. The appservice change carries a provider
  `listening-mcp-probe` with a loopback redirect URI, and a resource at `/probe/mcp` with the read ceiling. Both
  are named in the confirmation and removed in the last step. If the operator declines them, checks 9–12 are done
  by observation through a connector and recorded as weaker.
- **Throwaway credentials,** all revoked at the end: a LAN client token with the read grant, an identity `probe`
  with read on the `probe` resource, and a second Authentik account that is in no group.
- **Read access to the service's log** (`kubectl logs`) and to `listening-mcp identity list`.

## Before the tunnel rows exist

1. From the LAN, the O18M deployed probe passes again, unchanged.
2. From the LAN, each public resource path and metadata path on the LAN name answers `404`. **Negative.**
3. From outside, the public name does not resolve.
4. On the merged appservice main, `mise run validate` is green, and the guard's `--inventory` shows the new
   entries and no other difference.

## After the edge rules and the tunnel rows, before any identity

5. From the outside host on no list: every request to the public name is refused at the edge, the metadata
   documents included. **Negative.** Authentik's token endpoint and the new providers' discovery documents are
   refused from there too. **Negative.**
6. From the host on `o19o_probe`, through the tunnel:
   - each metadata document answers `200` with exactly the configured `resource` and issuer, also when the
     request carries another `X-Forwarded-Host`;
   - a request to each resource without a token answers `401` with a `resource_metadata` pointer on the public
     name;
   - `/`, `/mcp`, `/healthz`, `/desktop/link`, `/desktop/play`, `/.well-known/oauth-authorization-server` and
     `/token` give no `2xx` and no upgrade. **Negative.**
7. The throwaway LAN token is refused with `401` on every public resource through the tunnel, with and without a
   forged `X-Forwarded-For` naming a LAN address. **Negative.** The same token still reads on the LAN name.
8. **The header chain.** From the probe host, twelve requests with wrong bearer tokens, one a second (below the
   edge rule), each with a different forged `X-Forwarded-For` on the left. The first ten answer `401`, the rest
   `429`. The service's log shows the probe host's public address for all twelve: not a forged value, not the
   tunnel pod and not the Gateway. A request from the LAN during that minute is not limited.

## With the probe resource and a real Authentik token

9. **Authentik's documents.** Each provider's `…/.well-known/openid-configuration` lists `S256` in
   `code_challenge_methods_supported`, names the authorization and token endpoints on the public name, and offers
   no `registration_endpoint`. Record whether it lists `authorization_response_iss_parameter_supported`.
10. **A real sign-in.** The probe runs the authorization-code flow with PKCE against `listening-mcp-probe`,
    sending the `resource` parameter as the connectors do. The operator signs in in the browser. Record that
    Authentik accepted the `resource` parameter, and the fields of the introspection answer (names only, no
    values): `active`, `iss`, `aud`, `exp` and `sub` must be there.
11. **The audience, with real tokens.** The probe's token reads on `/probe/mcp`. The same token on the claude.ai
    and ChatGPT resources answers `401`. **Negative.** A token obtained by the second, unenrolled account answers
    `403` on `/probe/mcp`. **Negative.**
12. **Revocation, for real.** After `identity revoke probe`, the next request answers `403`. After enrolling
    again and revoking the token at Authentik's revocation endpoint, the next request answers `401`. Record the
    delay if it is not the very next request.
12a. **A refresh token is no access token** (added 2026-12-07). The sign-in of check 10 asks for `offline_access`.
    The refresh token it returns, presented as a bearer on `/probe/mcp`, answers `401`. **Negative.** Record the
    names of the fields Authentik's introspection gives for it, and its `token_type` if there is one. Record also
    whether the service's own introspection call authenticated in HTTP Basic or in the form body.
    Extended 2026-12-07b: confirm that the access token of check 10 is three dot-separated base64url segments and
    that the refresh token is not. If the refresh token is JWT-shaped too, the default `bearer_shape` does not
    refuse it: stop and escalate. Confirm also that the refusal here caused no introspection call (Authentik's
    log shows none for it).

## The connectors

For each confirmed connector, by hand, with the date and the surface used (web, desktop, mobile):

13. Add the custom connector with the resource URL and the pre-registered client id and secret. Record the redirect
    URI Authentik saw, and whether the dialog kept the credentials.
14. Sign in. `tools/list` shows exactly the tools within the resource's ceiling. A read call returns the library
    or the saved stations.
15. With compose in the ceiling: a station created from the chat appears in `list_stations` on the LAN, and its
    Play here link, opened on the desktop, plays only after the listener chooses to. Without compose: the tool is
    not offered.
16. With perform confirmed for this connector: `transport` reaches the named desktop and no other. Otherwise
    `play` and `transport` are not offered.
17. `identity revoke` for the connector's identity: the next call from the chat fails. Enrol again: it works
    without a new sign-in.
18. In the service's log for these sessions: no token, no secret, and the client address is inside the connector's
    published range. Record whether an `Origin` header had to be allowed, and the protocol revision the connector
    asked for.

## Rollback rehearsal and clean-up

19. Delete the tunnel's rows for the public name. From outside, the name stops answering within a minute. From
    the LAN, check 1 still passes. Restore the rows and repeat check 6's first item.
20. Remove the probe host from `o19o_probe` and delete the list, remove the `probe` resource and provider, revoke
    the `probe` identity and the throwaway LAN token, and delete the second account. From the probe host, the
    public name is refused at the edge again. **Negative.**
21. Cloudflare's security events for the run show no allowed request from outside the connector ranges and the
    probe host, and no burst that the run does not explain.

## What it records

`o19o-deployed-acceptance.json` with one entry per check (pass or fail, and a detail without any credential), the
appservice commit, the service version, the confirmed name, connectors and ceilings, and an answer to each item
of the plan's "Unverified" list: confirmed, refuted, or still open with the reason.
