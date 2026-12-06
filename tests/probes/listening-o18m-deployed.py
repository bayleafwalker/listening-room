#!/usr/bin/env python3
"""O18M deployed check: the MCP service on appservice, run from a LAN host and again from a WireGuard peer.

Owned by the O18M acceptance author (docs/plans/listening-room-mcp.md, "In this repository, and on appservice").
It reuses the oracle suite's helpers and starts no sound. Tokens come from 0600 files that the deployer issued with
`kubectl exec ... listening-mcp token add`:

  --full-token-file      a client token with all four grants and the targets desktop:<--desktop> and desktop:probe
  --none-token-file      a client token with no grants
  --revoked-token-file   a client token revoked before the run
  --probe-desktop-token-file  a desktop token for session "probe" (a fake desktop this probe opens; never the real one)

Prints PASS/FAIL lines and writes o18m-deployed-acceptance.json into --output. Not a unittest suite and not part
of the GUI acceptance manifest; the integration owner runs it and records the result in the closeout.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_listening_o18m_oracles as oracles   # noqa: E402  (helpers only; the suite does not run)

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'check': name, 'pass': bool(ok), 'detail': str(detail)[:500]})
    print('%s %s%s' % ('PASS' if ok else 'FAIL', name, (' (%s)' % detail) if detail and not ok else ''), flush=True)


def read_token(path):
    path = Path(path)
    if path.stat().st_mode & 0o077:
        raise SystemExit('%s must be mode 0600' % path)
    return path.read_text().strip()


class Remote:
    """POST /mcp over TLS to the deployed name."""

    def __init__(self, base):
        parts = urllib.parse.urlsplit(base)
        if parts.scheme != 'https':
            raise SystemExit('--service must be https://')
        self.host, self.port = parts.hostname, parts.port or 443
        self.context = ssl.create_default_context()

    def post(self, payload, token=None, extra=None, session=None):
        import http.client
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                   'MCP-Protocol-Version': '2025-06-18'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if session:
            headers['Mcp-Session-Id'] = session
        headers.update(extra or {})
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=20)
        try:
            connection.request('POST', '/mcp', json.dumps(payload).encode(), headers)
            response = connection.getresponse()
            response_headers = {k.lower(): v for k, v in response.getheaders()}
            return response.status, response_headers, oracles.parse_body(response_headers, response.read())
        finally:
            connection.close()

    def client(self, token):
        status, headers, body = self.post({'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'o18m-probe', 'version': '1'}}},
            token)
        session = headers.get('mcp-session-id')
        counter = [0]

        def call(method, params=None):
            counter[0] += 1
            payload = {'jsonrpc': '2.0', 'id': counter[0], 'method': method}
            if params is not None:
                payload['params'] = params
            result = self.post(payload, token, session=session)
            return result[0], result[2]
        return status, call


def hold_link(remote, token, seconds):
    """Open the desktop link over TLS as session "probe", answer pings and requests, and report whether it stayed up."""
    raw = socket.create_connection((remote.host, remote.port), timeout=20)
    sock = remote.context.wrap_socket(raw, server_hostname=remote.host)
    stream = sock.makefile('rb')
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(('GET /desktop/link HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                  'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer %s\r\n\r\n'
                  % (remote.host, key, token)).encode())
    start, headers = oracles.read_http_head(stream)
    if ' 101 ' not in start + ' ':
        return False, 'upgrade refused: ' + start, 0
    sock.sendall(oracles.ws_frame(1, json.dumps({'type': 'hello', 'protocol': 1, 'status': {'available': True}}), True))
    sock.settimeout(None)
    state = {'closed': None, 'pings': 0}

    def run():
        try:
            while True:
                opcode, data, _ = oracles.ws_read(stream, lambda op, payload: op == 9 and (
                    state.__setitem__('pings', state['pings'] + 1) or sock.sendall(oracles.ws_frame(10, payload, True))))
                if opcode == 8:
                    state['closed'] = 'close frame'
                    return
                if opcode == 9:
                    state['pings'] += 1
                    sock.sendall(oracles.ws_frame(10, data, True))
                elif opcode == 1:
                    message = json.loads(data)
                    if message.get('type') == 'request':
                        sock.sendall(oracles.ws_frame(1, json.dumps({'type': 'response', 'id': message.get('id'),
                                                                     'ok': True, 'result': {}}), True))
        except Exception as error:
            state['closed'] = repr(error)
    threading.Thread(target=run, daemon=True).start()
    time.sleep(seconds)
    alive = state['closed'] is None
    sock.close()
    return alive, state['closed'] or 'open', state['pings']


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--service', required=True, help='https://<LAN name>')
    parser.add_argument('--desktop', default='workstation', help='the real desktop session name (status only)')
    parser.add_argument('--full-token-file', required=True)
    parser.add_argument('--none-token-file', required=True)
    parser.add_argument('--revoked-token-file', required=True)
    parser.add_argument('--probe-desktop-token-file', required=True)
    parser.add_argument('--hold', type=int, default=600, help='seconds to hold the idle link (plan: 10 minutes)')
    parser.add_argument('--output', default='.')
    args = parser.parse_args()
    remote = Remote(args.service)
    full, none = read_token(args.full_token_file), read_token(args.none_token_file)
    revoked, probe_desktop = read_token(args.revoked_token_file), read_token(args.probe_desktop_token_file)

    status, call = remote.client(full)
    check('D0 a full client token is served from this host (the deployed --allow admits it)', status == 200, status)
    status, body = call('tools/list')
    tools = {tool['name']: tool for tool in ((body or {}).get('result') or {}).get('tools', [])}
    check('D0 tools/list offers the plan\'s tools', set(oracles.REQUIRED_TOOLS) <= set(tools), sorted(tools))

    for label, token in (('no header', None), ('unknown token', 'A' * 43), ('revoked token', revoked),
                         ('desktop token', probe_desktop)):
        refused = []
        for method, params in [('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                               'clientInfo': {'name': 'x', 'version': '1'}}), ('tools/list', None)] + \
                [('tools/call', {'name': name, 'arguments': {}}) for name in sorted(tools)]:
            payload = {'jsonrpc': '2.0', 'id': 1, 'method': method}
            if params is not None:
                payload['params'] = params
            refused.append(remote.post(payload, token)[0] == 401)
        check('D1 %s is refused with 401 on every method and tool' % label, all(refused), refused)

    status, call_none = remote.client(none)
    denied = {}
    for name, tool in tools.items():
        grant = (tool.get('_meta') or {}).get(oracles.GRANT_META, '?')
        text = oracles.refusal_text(*call_none('tools/call', {'name': name, 'arguments': {}}))
        denied[name] = bool(text and 'grant' in text.lower() and grant in text.lower())
    check('D2 a token with no grants is refused on every tool, naming the grant', all(denied.values()), denied)

    status, body = call('tools/call', {'name': 'session_status', 'arguments': {'target': 'desktop:' + args.desktop}})
    value = oracles.tool_value(body) if oracles.succeeded(status, body) else None
    check('D3 the real desktop session reports available through its link (start nothing)',
          isinstance(value, dict) and value.get('available') is True, body)

    status = remote.post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'x', 'version': '1'}}},
        full, extra={'Cf-Connecting-Ip': '203.0.113.9'})[0]
    check('D4 a request with a Cloudflare header is refused', status == 403, status)

    alive, detail, pings = hold_link(remote, probe_desktop, args.hold)
    check('D5 the Gateway carries an idle desktop link for %d s with pings' % args.hold, alive and pings > 0,
          '%s, %d pings' % (detail, pings))

    try:
        answer = subprocess.run(['dig', '+short', '@1.1.1.1', remote.host], capture_output=True, text=True, timeout=15)
        public = [line for line in answer.stdout.split() if line and line[0].isdigit()]
        import ipaddress
        exposed = [ip for ip in public if not ipaddress.ip_address(ip).is_private]
        check('D6 the name has no public address in public DNS', not exposed, public)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        check('D6 the name has no public address in public DNS', False, 'dig unavailable: %r' % error)

    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'o18m-deployed-acceptance.json').write_text(json.dumps(RESULTS, indent=1))
    failed = [r['check'] for r in RESULTS if not r['pass']]
    print('o18m deployed: %d passed, %d failed' % (len(RESULTS) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
