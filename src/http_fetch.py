"""HTTP for the provider clients: never follows a redirect, bounded size.

Requests carry credentials (Authorization headers, tokens, passwords), so a
redirect is refused rather than followed: with `NoRedirect` urllib raises
HTTPError with the 3xx status. A client that words the refusal itself passes
its own handler as `refuse`.
"""
import json
import urllib.request


def jellyfin_authorization(token='', client='Listening Room', device='Desktop', device_id='listening-room',
                           version='2.0'):
    """The Authorization header value Jellyfin reads, naming the client that asks (the desktop app by default;
    the MCP service names itself). Servers no longer accept the legacy X-Emby-Token header or `?api_key=`, and
    the key never goes into a URL. Without a token it only introduces the client, as sign-in needs."""
    fields = [('Client', client), ('Device', device), ('DeviceId', device_id), ('Version', version)]
    if token:
        fields.append(('Token', token))
    return 'MediaBrowser ' + ', '.join('%s="%s"' % field for field in fields)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


class TooLarge(ValueError):
    pass


def open_url(request, timeout, direct=False, refuse=NoRedirect):
    """Open `request` without following redirects; `direct` also ignores proxy settings."""
    handlers = [urllib.request.ProxyHandler({})] if direct else []
    return urllib.request.build_opener(*handlers, refuse()).open(request, timeout=timeout)


def read(response, limit):
    """The whole body, or TooLarge when it exceeds `limit` bytes."""
    body = response.read(limit + 1)
    if len(body) > limit:
        raise TooLarge('The server returned an oversized response')
    return body


def fetch_json(request, timeout, limit, direct=False, refuse=NoRedirect):
    """Decoded JSON from `request`; raises HTTPError, OSError or ValueError (TooLarge included)."""
    with open_url(request, timeout, direct, refuse) as response:
        return json.loads(read(response, limit))
