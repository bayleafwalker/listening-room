"""Independent acceptance oracles for O18M (MCP on the LAN).

Owned by the O18M acceptance author, written from docs/plans/listening-room-mcp.md (criteria 2-13 and 15) alone,
without the implementation. Two kinds of test live here:

* ORACLE self-tests: the WebSocket framing both fakes speak, the listener inspector (criterion 10), the canary
  scanner (criterion 13) and the denial reader. Each has a negative control. They pass before the feature exists.
* PRODUCT checks: the real `src/mcp_service.py` (serve, token, bridge) on 127.0.0.1 against a fake Jellyfin and fake
  desktops that speak the link protocol, and the real `src/desktop_link.py` against a fake service and the real
  session socket server (`session_service.Service`) driving a recording controller. These FAIL (cleanly, with a
  message naming the missing file) until the implementation exists.

Everything runs on loopback (tests/netguard.py). Criterion 1 and the Gateway, real client address, public DNS and
client checks are the deployed probe's (tests/probes/listening-o18m-deployed.py); criterion 14 is the integration
owner's full run.

Author-set numbers (the plan leaves the measurement open; each is named where it is used):
  STARTUP_S 15          the service accepts connections within 15 s of start
  CONNECT_S 10          the link connects within 10 s of the service coming up or of a drop (plan: 10 s)
  OFFLINE_S 3           an off desktop reports unavailable "at once": within 3 s
  SILENT_S 10 (+3)      a connected desktop that does not answer reports unavailable within 10 s (+3 s scheduling)
  RETRY_PER_S 1 (+1)    with its token refused the link tries at most once a second (one attempt of slack)
  TOKEN_MIN_CHARS 22    128 bits in URL-safe base64 is 22 characters; a token shorter than that is too weak
"""
import base64
import concurrent.futures
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
SERVICE = SOURCE / 'mcp_service.py'
LINK = SOURCE / 'desktop_link.py'
PLAN = ROOT / 'docs/plans/listening-room-mcp.md'
sys.path.insert(0, str(SOURCE))

GRANTS = ('read', 'compose', 'perform', 'configure')
REQUIRED_TOOLS = {'list_stations': 'read', 'list_rooms': 'read', 'search_library': 'read', 'session_status': 'read',
                  'create_station': 'compose', 'create_room': 'compose', 'play': 'perform', 'transport': 'perform',
                  'update_station': 'configure', 'delete_station': 'configure'}
GRANT_META = 'listening-room/grant'
LINK_OPS = ('play', 'transport', 'status')
READ_ONLY_SESSION_ACTIONS = {'get', 'inspect', 'subscribe'}
PLAY_SESSION_ACTIONS = {'enter', 'station.start', 'music'}
TRANSPORT_SESSION_ACTIONS = {'transport', 'quiet', 'resume', 'stop', 'leave', 'station.play_next'}
STARTUP_S, CONNECT_S, OFFLINE_S, SILENT_S = 15, 10, 3, 10
TOKEN_MIN_CHARS = 22
MID_PING = b'mid-message-ping'
HEAD_BODY_S = 30          # a request's head and body must arrive within 30 s, or the connection is closed
IDLE_BURST = 256          # idle connections opened before an authenticated request must still be served
SERVED_S = 5              # ... within 5 s
WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

# Canaries (criterion 13): locators of local-only sources and a credential, planted in the session snapshot.
YT_ID, TWITCH_ID, SECRET = 'Zq8CanaryYT1', 'canarytwitchchannel', 'canary-credential-5f3a9e'
YT_URL, TWITCH_URL = 'https://www.youtube.com/watch?v=' + YT_ID, 'https://www.twitch.tv/' + TWITCH_ID
CANARIES = (YT_ID, TWITCH_ID, SECRET)
JELLYFIN_SECRET = 'jellyfin-canary-value'
LIBRARY_NAME = 'Canary Nocturne'
LIBRARY_ITEM = {'Id': 'c0ffee00c0ffee00c0ffee00c0ffee00', 'Name': LIBRARY_NAME, 'Type': 'MusicAlbum',
                'AlbumArtist': 'Fixture Ensemble', 'RunTimeTicks': 18000000000}
ROOM_TEMPLATE = 'midnight-library'


def missing(path):
    return 'O18M is not implemented yet: %s does not exist' % path


# ------------------------------------------------------------------------------------------------- small helpers

_PORTS, _PORTS_LOCK = {}, threading.Lock()
_PORTS_DIRECTORY = Path('/tmp/listening-oracle-ports-%d' % os.getuid())


def _port_pool():
    """Ports the kernel never hands out by itself: a stretch below the local (ephemeral) port range."""
    low = 32768
    try:
        low = int(Path('/proc/sys/net/ipv4/ip_local_port_range').read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    pool = list(range(max(1024, min(low, 32000) - 12000), min(low, 32000)))
    random.Random().shuffle(pool)
    return pool


def free_port():
    """A loopback port that nothing listens on and that no other caller gets: not another thread of this process, and
    not another oracle process on this host. The port stays reserved until this process exits.

    Revision 2026-12-08: the first version bound port 0, read the number and closed the socket. Nothing kept the
    kernel from giving the same number to the next caller, or to any outgoing connection, before the service under
    test had bound it; scenario threads that start together (O18S `run_scenarios`) and suites that run side by side
    (O18S, O19O) then shared a port. Original failures: "Address already in use" in a service log, and
    `initialize ... HTTP 401` when one rig's client reached another rig's service. Now the port comes from below the
    ephemeral range (the kernel assigns none of those), a process-wide lock and table keep threads apart, and an
    exclusive lock on a file named after the port keeps processes apart (the kernel drops it when the process dies).
    Where the lock directory cannot be used (a sandbox without /tmp) the reservation holds within the process only."""
    with _PORTS_LOCK:
        for port in _port_pool():
            if port in _PORTS:
                continue
            held = None
            try:
                _PORTS_DIRECTORY.mkdir(mode=0o700, exist_ok=True)
                held = open(_PORTS_DIRECTORY / str(port), 'w')
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.close()
                continue                    # another oracle process holds this port
            except OSError:
                if held:
                    held.close()
                held = None                 # no usable lock directory: reserved within this process only
            with socket.socket() as probe:
                try:
                    probe.bind(('127.0.0.1', port))
                except OSError:
                    if held:
                        held.close()
                    continue                # something outside the oracles listens here
            _PORTS[port] = held
            return port
    raise AssertionError('no free loopback port left for the oracle')


def wait_until(predicate, timeout, step=.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return predicate()


def token_file(directory, token, mode=0o600, name='token'):
    path = Path(directory) / name
    path.write_text(token + '\n')
    os.chmod(path, mode)
    return path


def contains_canary(text, canaries=CANARIES):
    """The canaries found in `text` (a str, bytes or JSON-able value)."""
    if not isinstance(text, (str, bytes)):
        text = json.dumps(text)
    if isinstance(text, bytes):
        text = text.decode('utf-8', 'replace')
    return [canary for canary in canaries if canary in text]


# ------------------------------------------------------------------------------------------------- WebSocket (RFC 6455)

def ws_accept(key):
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def ws_frame(opcode, payload, mask, fin=True):
    if isinstance(payload, str):
        payload = payload.encode()
    head = bytes([(0x80 if fin else 0) | opcode])
    length = len(payload)
    bit = 0x80 if mask else 0
    if length < 126:
        head += bytes([bit | length])
    elif length < 65536:
        head += bytes([bit | 126]) + length.to_bytes(2, 'big')
    else:
        head += bytes([bit | 127]) + length.to_bytes(8, 'big')
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


def _read_exact(stream, count):
    data = b''
    while len(data) < count:
        chunk = stream.read(count - len(data))
        if not chunk:
            raise EOFError('connection closed')
        data += chunk
    return data


def ws_read(stream, on_control=None):
    """One message: (opcode, payload bytes, masked). Fragments are joined (continuation frames). A control frame
    (close, ping, pong) outside a message is returned; one that arrives BETWEEN fragments is handed to
    `on_control(opcode, data)` and the message keeps assembling (RFC 6455 5.4: control frames may be injected in
    the middle of a fragmented message). Revision 2026-12-06: the first version returned such a control frame and
    dropped the fragments read so far."""
    payload, first_opcode = b'', None
    while True:
        b0, b1 = _read_exact(stream, 2)
        opcode, final, masked, length = b0 & 0x0F, bool(b0 & 0x80), bool(b1 & 0x80), b1 & 0x7F
        if length == 126:
            length = int.from_bytes(_read_exact(stream, 2), 'big')
        elif length == 127:
            length = int.from_bytes(_read_exact(stream, 8), 'big')
        key = _read_exact(stream, 4) if masked else None
        data = _read_exact(stream, length)
        if key:
            data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
        if opcode >= 8:
            if first_opcode is None:
                return opcode, data, masked
            if on_control is None:
                raise AssertionError('control frame %d between fragments and no handler for it' % opcode)
            on_control(opcode, data)
            continue
        first_opcode = opcode if first_opcode is None else first_opcode
        payload += data
        if final:
            return first_opcode, payload, masked


def read_http_head(stream):
    lines = []
    while True:
        line = stream.readline(65537)
        if not line:
            raise EOFError('connection closed before the HTTP head ended')
        if line in (b'\r\n', b'\n'):
            break
        lines.append(line.decode('latin-1').rstrip('\r\n'))
    start = lines[0] if lines else ''
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(':')
        headers[name.strip().lower()] = value.strip()
    return start, headers


class FakeDesktop:
    """A desktop that speaks the link protocol to the real service: hello, then answers each request (or not)."""

    def __init__(self, port, token, hello_session=None, answer=True, available=True, extra_headers=None,
                 fragment=False):
        self.requests, self.frames, self.pongs, self.closed = [], [], [], threading.Event()
        self.answer, self.fragment = answer, fragment
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=10)
        self.stream = self.sock.makefile('rb')
        key = base64.b64encode(os.urandom(16)).decode()
        headers = ['GET /desktop/link HTTP/1.1', 'Host: 127.0.0.1:%d' % port, 'Upgrade: websocket',
                   'Connection: Upgrade', 'Sec-WebSocket-Key: ' + key, 'Sec-WebSocket-Version: 13']
        if token is not None:
            headers.append('Authorization: Bearer ' + token)
        headers += ['%s: %s' % item for item in (extra_headers or {}).items()]
        self.sock.sendall(('\r\n'.join(headers) + '\r\n\r\n').encode())
        start, response_headers = read_http_head(self.stream)
        parts = start.split()
        self.status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if self.status != 101:
            self.sock.close()
            self.closed.set()
            return
        if response_headers.get('sec-websocket-accept') != ws_accept(key):
            raise AssertionError('the service answered the upgrade with a wrong Sec-WebSocket-Accept')
        status = {'available': available, 'room': 'Fixture room'}
        if hello_session:
            status['session'] = hello_session
        hello = {'type': 'hello', 'protocol': 1, 'status': status}
        if hello_session:
            hello['session'] = hello_session
        self.send(hello)
        self.sock.settimeout(None)
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, message):
        data = json.dumps(message).encode()
        if self.fragment:            # first half, a ping, then the rest (RFC 6455 5.4)
            half = len(data) // 2
            self.sock.sendall(ws_frame(1, data[:half], True, fin=False) + ws_frame(9, MID_PING, True)
                              + ws_frame(0, data[half:], True))
        else:
            self.sock.sendall(ws_frame(1, data, mask=True))

    def _control(self, opcode, data):
        if opcode == 9:
            self.sock.sendall(ws_frame(10, data, mask=True))
        elif opcode == 10:
            self.pongs.append(data)

    def _run(self):
        try:
            while True:
                opcode, data, _ = ws_read(self.stream, self._control)
                if opcode == 8:
                    break
                if opcode in (9, 10):
                    self._control(opcode, data)
                    continue
                if opcode != 1:
                    continue
                message = json.loads(data)
                self.frames.append(message)
                if message.get('type') == 'request':
                    self.requests.append(message)
                    if self.answer:
                        self.send({'type': 'response', 'id': message.get('id'), 'ok': True,
                                   'result': {'message': 'ok', 'available': True}})
        except (EOFError, OSError, ValueError):
            pass
        finally:
            self.closed.set()

    def close(self):
        try:
            self.sock.sendall(ws_frame(8, b'\x03\xe8', mask=True))
        except OSError:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self.closed.wait(2)


class FakeLinkService:
    """A service that accepts the desktop link (or refuses it) and records everything the desktop sends."""

    def __init__(self, token, port=None, refuse=False, tls=None):
        self.token, self.refuse, self.tls = token, refuse, tls
        self.attempts, self.heads, self.frames, self.responses, self.pongs = [], [], [], {}, []
        self.pings, self.tls_failures, self.modes, self.hello_count = [], [], [], 0
        self.send_lock = threading.Lock()
        self.connections = []
        self.hello = threading.Event()
        self.play_body = {}
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(('127.0.0.1', port or 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.stopped = False
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self):
        return 'http://127.0.0.1:%d' % self.port

    def _accept(self):
        while not self.stopped:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        if self.tls is not None:
            connection.settimeout(10)
            try:
                connection = self.tls.wrap_socket(connection, server_side=True)
            except (ssl.SSLError, OSError) as error:
                self.tls_failures.append(repr(error))
                connection.close()
                return
            connection.settimeout(None)
        stream = connection.makefile('rb')
        try:
            start, headers = read_http_head(stream)
        except (EOFError, OSError):
            connection.close()
            return
        self.attempts.append(time.monotonic())
        self.heads.append((start, headers))
        if start.startswith('GET /desktop/play'):
            body = json.dumps(self.play_body).encode()
            status = b'200 OK' if headers.get('authorization') == 'Bearer ' + self.token else b'401 Unauthorized'
            connection.sendall(b'HTTP/1.1 ' + status + b'\r\nContent-Type: application/json\r\nContent-Length: '
                               + str(len(body)).encode() + b'\r\nConnection: close\r\n\r\n' + body)
            connection.close()
            return
        good = headers.get('authorization') == 'Bearer ' + self.token and 'websocket' in headers.get('upgrade', '').lower()
        if self.refuse or not good:
            connection.sendall(b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer\r\nContent-Length: 0\r\n'
                               b'Connection: close\r\n\r\n')
            connection.close()
            return
        mode = self.modes.pop(0) if self.modes else None
        accept = ws_accept(headers.get('sec-websocket-key', ''))
        if mode == 'garbage status line':
            connection.sendall(b'SSH-2.0-not-http\r\n\r\n')
            connection.close()
            return
        if mode == 'wrong accept key':
            accept = ws_accept('not the key')
        connection.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                            'Sec-WebSocket-Accept: %s\r\n\r\n' % accept).encode())
        if mode in ('wrong accept key', 'close after 101'):
            time.sleep(.5)
            connection.close()
            return
        self.connections.append(connection)

        def control(opcode, data):
            if opcode == 9:
                self.pings.append(time.monotonic())
                with self.send_lock:
                    connection.sendall(ws_frame(10, data, mask=False))
            elif opcode == 10:
                self.pongs.append(data)
        try:
            while True:
                opcode, data, _ = ws_read(stream, control)
                if opcode == 8:
                    break
                if opcode in (9, 10):
                    control(opcode, data)
                    continue
                if opcode != 1:
                    continue
                self.frames.append(data)
                message = json.loads(data)
                if message.get('type') == 'hello':
                    self.hello_count += 1
                    self.hello.set()
                if message.get('type') == 'response':
                    self.responses[message.get('id')] = message
        except (EOFError, OSError, ValueError):
            pass
        finally:
            if connection in self.connections:
                self.connections.remove(connection)
            connection.close()

    def hellos(self):
        return [json.loads(frame) for frame in self.frames if b'"hello"' in frame]

    def request(self, op, args, timeout=5, fragment=False):
        if not self.connections:
            raise AssertionError('no desktop link is connected')
        identity = 'r%d' % len(self.responses) + os.urandom(3).hex()
        data = json.dumps({'type': 'request', 'id': identity, 'op': op, 'args': args}).encode()
        if fragment:                 # first half, a ping, then the rest (RFC 6455 5.4)
            half = len(data) // 2
            self.inject(ws_frame(1, data[:half], False, fin=False) + ws_frame(9, MID_PING, False)
                        + ws_frame(0, data[half:], False))
        else:
            self.inject(ws_frame(1, data, mask=False))
        return wait_until(lambda: self.responses.get(identity), timeout)

    def inject(self, data):
        """Raw bytes to the newest link connection (hostile frames)."""
        with self.send_lock:
            self.connections[-1].sendall(data)

    def drop(self):
        for connection in list(self.connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        self.connections.clear()

    def stop(self):
        self.stopped = True
        self.drop()
        self.listener.close()


# ------------------------------------------------------------------------------------------------- listeners (criterion 10)

def descendants(pid):
    children = {}
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                children.setdefault(int(fields[1]), []).append(int(entry.name))
            except (OSError, IndexError, ValueError):
                continue
    found, pending = [], [pid]
    while pending:
        current = pending.pop()
        found.append(current)
        pending.extend(children.get(current, []))
    return found


def socket_inodes(pid):
    inodes = set()
    try:
        for fd in Path('/proc/%d/fd' % pid).iterdir():
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            match = re.fullmatch(r'socket:\[(\d+)\]', target)
            if match:
                inodes.add(match.group(1))
    except OSError:
        pass
    return inodes


def listening_sockets(pid, include_children=True):
    """The listening sockets the process (and its children) own: [(kind, local address)]. TCP in LISTEN, UDP bound
    and unconnected, Unix with SO_ACCEPTCON (listening). Read from /proc/<pid>/net/* (the process's namespace)."""
    found = []
    for current in (descendants(pid) if include_children else [pid]):
        inodes = socket_inodes(current)
        if not inodes:
            continue
        for kind in ('tcp', 'tcp6', 'udp', 'udp6'):
            try:
                rows = Path('/proc/%d/net/%s' % (current, kind)).read_text().splitlines()[1:]
            except OSError:
                continue
            for row in rows:
                fields = row.split()
                if len(fields) < 10 or fields[9] not in inodes:
                    continue
                local, remote, state = fields[1], fields[2], fields[3]
                if kind.startswith('tcp') and state == '0A':
                    found.append((kind, local))
                if kind.startswith('udp') and set(remote.split(':')[0]) == {'0'} and not local.endswith(':0000'):
                    found.append((kind, local))
        try:
            rows = Path('/proc/%d/net/unix' % current).read_text().splitlines()[1:]
        except OSError:
            rows = []
        for row in rows:
            fields = row.split()
            if len(fields) >= 7 and fields[6] in inodes and int(fields[3], 16) & 0x10000:
                found.append(('unix', fields[7] if len(fields) > 7 else '@anonymous'))
    return found


# ------------------------------------------------------------------------------------------------- MCP over HTTP

def http_request(port, method, path, body=None, headers=None, timeout=20):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


def parse_body(headers, raw):
    """A JSON body, or the last JSON message of a server-sent event stream; None if neither."""
    text = raw.decode('utf-8', 'replace')
    if 'text/event-stream' in headers.get('content-type', ''):
        messages = [line[5:].strip() for line in text.splitlines() if line.startswith('data:')]
        for message in reversed(messages):
            try:
                return json.loads(message)
            except ValueError:
                continue
        return None
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return None


def mcp_post(port, payload, token=None, authorization=None, extra=None, raw=None):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
               'MCP-Protocol-Version': '2025-06-18'}
    if authorization is not None:
        headers['Authorization'] = authorization
    elif token is not None:
        headers['Authorization'] = 'Bearer ' + token
    headers.update(extra or {})
    body = raw if raw is not None else json.dumps(payload).encode()
    status, response_headers, data = http_request(port, 'POST', '/mcp', body, headers)
    return status, response_headers, parse_body(response_headers, data), data


class McpClient:
    """Initialises once per token (keeping Mcp-Session-Id if the service issues one), then calls methods and tools."""

    def __init__(self, port, token):
        self.port, self.token, self.session, self.counter = port, token, None, 0

    def _extra(self):
        return {'Mcp-Session-Id': self.session} if self.session else {}

    def initialize(self):
        status, headers, body, _ = mcp_post(self.port, {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'o18m-oracle', 'version': '1'}}},
            token=self.token)
        if status != 200 or not isinstance(body, dict) or 'result' not in body:
            raise AssertionError('initialize with a valid token failed: HTTP %s %r' % (status, body))
        self.session = headers.get('mcp-session-id')
        mcp_post(self.port, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, token=self.token,
                 extra=self._extra())
        return body['result']

    def rpc(self, method, params=None):
        if self.session is None and method != 'initialize':
            self.initialize()
            self.session = self.session or ''
        self.counter += 1
        payload = {'jsonrpc': '2.0', 'id': self.counter, 'method': method}
        if params is not None:
            payload['params'] = params
        status, _, body, _ = mcp_post(self.port, payload, token=self.token, extra=self._extra())
        return status, body

    def tools(self):
        status, body = self.rpc('tools/list')
        if status != 200 or not isinstance(body, dict) or 'result' not in body:
            raise AssertionError('tools/list with a valid token failed: HTTP %s %r' % (status, body))
        return body['result'].get('tools', [])

    def call(self, name, arguments=None):
        return self.rpc('tools/call', {'name': name, 'arguments': arguments or {}})


def tool_value(body):
    """The tool's JSON answer: structuredContent, or the first text content parsed as JSON (else the text)."""
    result = (body or {}).get('result') or {}
    if isinstance(result.get('structuredContent'), dict):
        return result['structuredContent']
    for item in result.get('content') or []:
        if item.get('type') == 'text':
            try:
                return json.loads(item['text'])
            except (ValueError, TypeError):
                return item.get('text')
    return None


def refusal_text(status, body):
    """The text of a refusal (HTTP 4xx, a JSON-RPC error or a tool result with isError), or None if it succeeded."""
    if status >= 400:
        return 'HTTP %d %s' % (status, json.dumps(body) if body is not None else '')
    if not isinstance(body, dict):
        return 'unreadable answer'
    if 'error' in body:
        return json.dumps(body['error'])
    result = body.get('result') or {}
    if result.get('isError'):
        return json.dumps(result.get('content') or result)
    return None


def succeeded(status, body):
    return status == 200 and refusal_text(status, body) is None


# ------------------------------------------------------------------------------------------------- fakes for the service

# Revision 2026-12-09 (JF1; recorded in the plan's Acceptance revisions). The first FakeJellyfin answered 200 to
# every request and never looked at the credential, so the product's legacy `X-Emby-Token` header passed here and
# failed on the real server: deployed 2.13.0 got 401 from Jellyfin for every request (/System/Info, /Users/<id>/Items)
# and `search_library` answered "the library cannot be reached". Current Jellyfin has legacy authorization disabled:
# `X-Emby-Token` and `?api_key=` are answered 401, and `Authorization: MediaBrowser Client="...", Device="...",
# DeviceId="...", Version="...", Token="<key>"` is answered 200. The fakes (this one, and O18S's FakeLibrary through
# these helpers) now answer the same way. `JellyfinFakeOracle` holds the controls.

def jellyfin_credential(headers, path=''):
    """How a request to Jellyfin presents its key: a list of (name, key) pairs, in no order. `headers` is any mapping
    of header names (case ignored)."""
    lowered = {str(key).lower(): str(value) for key, value in dict(headers).items()}
    found = []
    for name in ('x-emby-token', 'x-mediabrowser-token', 'x-emby-authorization'):
        if name in lowered:
            found.append((name, lowered[name]))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
    for name, values in query.items():
        if name.lower() in ('api_key', 'apikey'):
            found.append(('?' + name, values[0]))
    scheme, _, rest = lowered.get('authorization', '').partition(' ')
    if scheme:
        fields = dict(re.findall(r'(\w+)="([^"]*)"', rest))
        found.append(('authorization: ' + scheme, fields.get('token') or fields.get('Token') or ''))
    return found


def jellyfin_authenticated(headers, key):
    """True only for `Authorization: MediaBrowser ..., Token="<key>"` with the right key: what a current Jellyfin
    (legacy authorization disabled) accepts. Every other way of presenting the key is refused."""
    value = next((str(v) for k, v in dict(headers).items() if str(k).lower() == 'authorization'), '')
    scheme, _, rest = value.partition(' ')
    return scheme == 'MediaBrowser' and dict(re.findall(r'(\w+)="([^"]*)"', rest)).get('Token') == key


def jellyfin_auth_faults(requests, key):
    """The requests in `requests` ((path, headers) pairs) that a current Jellyfin would refuse, or that carry the key
    in the URL. Each is described without the key."""
    faults = []
    for path, headers in requests:
        shown = path.split('?', 1)[0]
        if key in path:
            faults.append('%s: the key is in the URL' % shown)
        elif not jellyfin_authenticated(headers, key):
            how = ', '.join('%s (%s)' % (name, 'the key' if value == key else 'another value')
                            for name, value in jellyfin_credential(headers, path)) or 'no credential'
            faults.append('%s: sent %s, not Authorization: MediaBrowser ... Token="<key>"' % (shown, how))
    return faults


JELLYFIN_OPEN = ('/system/info/public', '/system/ping', '/users/public')   # what Jellyfin answers without a key


def jellyfin_refuses(handler, key):
    """For a fake's request handler: answer 401 as Jellyfin does and return True, unless the request authenticates."""
    if urllib.parse.urlsplit(handler.path).path.rstrip('/').lower() in JELLYFIN_OPEN \
            or jellyfin_authenticated(handler.headers, key):
        return False
    handler.send_response(401)
    handler.send_header('Content-Length', '0')
    handler.end_headers()
    return True


class FakeJellyfin:
    """Answers as a current Jellyfin does: 401 unless the request authenticates (see the revision note above)."""

    def __init__(self):
        import http.server
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                owner.requests.append((self.path, dict(self.headers)))
                if jellyfin_refuses(self, JELLYFIN_SECRET):
                    return
                if re.search(r'/Users/?(\?|$)', self.path):
                    body = [{'Id': 'feedfacefeedfacefeedfacefeedface', 'Name': 'listener'}]
                elif '/System/Info' in self.path:
                    body = {'ServerName': 'fixture', 'Version': '10.10.0', 'Id': 'fixture'}
                else:
                    body = {'Items': [LIBRARY_ITEM], 'TotalRecordCount': 1, 'StartIndex': 0}
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.requests = []
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class RunningService:
    """The real `mcp_service.py serve` on 127.0.0.1 with its own state directory."""

    def __init__(self, directory, args=(), jellyfin=None, state=None, port=None):
        self.directory = Path(directory)
        self.state = Path(state) if state else self.directory / 'state'
        self.port = port or free_port()
        self.log = self.directory / ('service-%d.log' % self.port)
        environment = dict(os.environ, PYTHONUNBUFFERED='1')
        environment.pop('JELLYFIN_TOKEN', None)
        if jellyfin:
            environment.update(JELLYFIN_URL=jellyfin, JELLYFIN_TOKEN=JELLYFIN_SECRET,
                               JELLYFIN_USER_ID='feedfacefeedfacefeedfacefeedface')
        self.environment = environment
        with open(self.log, 'ab') as output:
            self.process = subprocess.Popen(
                [sys.executable, str(SERVICE), 'serve', '--listen', '127.0.0.1:%d' % self.port, '--state',
                 str(self.state), *args], stdout=output, stderr=subprocess.STDOUT, env=environment, cwd=self.directory)

        def ready():
            if self.process.poll() is not None:
                return True
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=.2):
                    return True
            except OSError:
                return False
        wait_until(ready, STARTUP_S)
        if self.process.poll() is not None:
            raise AssertionError('mcp_service.py serve exited (%s): %s' % (self.process.returncode, self.output()[-2000:]))

    def output(self):
        return self.log.read_text(errors='replace') if self.log.exists() else ''

    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, str(SERVICE), 'token', *args[:2], '--state', str(self.state),
                                 *args[2:]], capture_output=True, text=True, timeout=30, env=self.environment)
        if check and result.returncode != 0:
            raise AssertionError('mcp_service.py token %s failed: %s' % (' '.join(args), result.stderr[-2000:]))
        return result

    def token(self, name, grants=(), targets=(), desktop=None):
        extra = ['--desktop', desktop] if desktop else ['--grants', ','.join(grants)]
        for target in targets:
            extra += ['--target', target]
        result = self.cli('add', name, *extra)
        lines = [line for line in result.stdout.strip().splitlines() if line.strip()]
        try:
            value = json.loads(lines[-1])['token']
        except (IndexError, ValueError, KeyError, TypeError):
            raise AssertionError('token add did not print {"token": ...} as its last line: %r' % result.stdout[-500:])
        return value

    def revoke(self, name):
        return self.cli('revoke', name)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)


# ------------------------------------------------------------------------------------------------- fake session (for the link)

def canary_snapshot():
    return {
        'active': {'room_id': ROOM_TEMPLATE, 'name': 'Fixture room',
                   'music': {'source_id': 'youtube-video', 'name': 'Canary video', 'url': YT_URL, 'volume': 50,
                             'muted': False, 'reference': {'provider': 'youtube', 'id': YT_ID, 'uri': YT_URL,
                                                           'name': 'Canary video'}},
                   'atmosphere': {'source_id': 'twitch-channel', 'id': TWITCH_ID, 'url': TWITCH_URL,
                                  'name': 'Canary channel'}},
        'layers': {'music': {'status': 'Playing', 'title': 'Canary video', 'path': YT_URL, 'url': YT_URL,
                             'kind': 'youtube'},
                   'atmosphere': {'status': 'Playing', 'path': TWITCH_URL, 'url': TWITCH_URL, 'kind': 'twitch'},
                   'speech': {'status': 'Stopped'}},
        'settings': {'jellyfin_token': SECRET, 'presenter_llm_token': SECRET, 'acoustid_key': SECRET},
        'errors': {'session': 'request to https://example.test/?token=%s failed' % SECRET},
        'video': {'url': YT_URL, 'name': 'Canary video'},
        'media': {'stream_url': YT_URL}, 'stations': [], 'station': None, 'room_volume': 100., 'recent': [],
        'last_session': {'music': {'url': TWITCH_URL}}, 'transition': None, 'entry': None, 'timers': {},
        'presenter': {}, 'levels': {}, 'variants': [], 'station_recent': [],
    }


class RecordingController:
    """Enough of room_session.Controller for session_service.Service: records every dispatched action."""

    def __init__(self):
        self.lock = threading.RLock()
        self.callbacks, self.dispatched, self.errors = [], [], {}
        self.generation = 0
        self.cancel = threading.Event()
        self.worker = concurrent.futures.ThreadPoolExecutor(1)
        self.state = canary_snapshot()

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(dict(self.state, now=time.time())))

    def _changed(self):
        for callback in list(self.callbacks):
            try:
                callback()
            except Exception:
                pass

    def change(self, **values):
        with self.lock:
            self.state.update(values)
        self._changed()

    def dispatch(self, action, args):
        clean = {key: value for key, value in (args or {}).items() if not key.startswith('_')}
        self.dispatched.append((action, clean))
        if action in ('get', 'inspect'):
            import room_session
            return dict(self.snapshot(), version=room_session.PROTOCOL_VERSION)
        return {'message': 'ok'}

    def acted(self):
        return [action for action, _ in self.dispatched if action not in READ_ONLY_SESSION_ACTIONS]

    def close(self):
        self.worker.shutdown(wait=False)


class FakeSession:
    """The real session socket server (session_service.make_server + Service) over a RecordingController."""

    def __init__(self, directory):
        import session_service
        self.path = Path(directory) / 'runtime' / 'session.sock'
        self.controller = RecordingController()
        self.service = session_service.Service(self.controller)
        self.server, self.descriptor = session_service.make_server(self.path, self.service)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.service.close()
        self.server.shutdown()
        self.server.server_close()
        self.path.unlink(missing_ok=True)
        os.close(self.descriptor)
        self.controller.close()


class RunningLink:
    def __init__(self, directory, service_url, token_path, socket_path, environment=None):
        self.log = Path(directory) / ('link-%s.log' % os.urandom(3).hex())
        with open(self.log, 'ab') as output:
            self.process = subprocess.Popen(
                [sys.executable, str(LINK), '--service', service_url, '--token-file', str(token_path), '--socket',
                 str(socket_path)], stdout=output, stderr=subprocess.STDOUT,
                env=dict(os.environ, PYTHONUNBUFFERED='1', LISTENING_SESSION_SOCKET=str(socket_path),
                         **(environment or {})), cwd=directory)

    def output(self):
        return self.log.read_text(errors='replace') if self.log.exists() else ''

    def alive(self):
        return self.process.poll() is None

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)


def station_definition():
    return {'id': 'svc-station-1', 'name': 'O18M fixture station',
            'sources': [{'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': LIBRARY_ITEM['Id'],
                                                               'name': LIBRARY_NAME, 'type': 'MusicAlbum',
                                                               'uri': 'jellyfin://musicalbum/' + LIBRARY_ITEM['Id']}}]}


# ================================================================================================= ORACLE self-tests

class PortOracle(unittest.TestCase):
    """Revision 2026-12-08: `free_port` reserves what it returns (see its note)."""

    def test_threads_never_share_a_port(self):
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            ports = list(pool.map(lambda _: free_port(), range(160)))
        self.assertEqual(len(set(ports)), len(ports))
        low = int(Path('/proc/sys/net/ipv4/ip_local_port_range').read_text().split()[0])
        self.assertLess(max(ports), low, 'the kernel assigns none of these to an outgoing connection')

    def test_another_process_never_gets_a_reserved_port(self):
        if not _PORTS[free_port()]:
            self.skipTest('no lock directory here: ports are reserved within the process only')
        mine = [free_port() for _ in range(3)]
        # The other process is offered the reserved ports first and one free port last.
        spare = [port for port in _port_pool() if port not in _PORTS][:8]
        code = ('import sys; sys.path.insert(0, %r); import test_listening_o18m_oracles as m; '
                'm._port_pool = lambda: %r; print(m.free_port())' % (str(Path(__file__).parent), mine + spare))
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        self.assertIn(int(done.stdout.strip()), spare, 'it skipped %s, which this process holds' % mine)

    def test_a_port_something_listens_on_is_not_returned(self):
        with _PORTS_LOCK:
            taken = next(port for port in _port_pool() if port not in _PORTS)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', taken))
            listener.listen(1)
            original = globals()['_port_pool']
            spare = next(port for port in original() if port not in _PORTS and port != taken)
            globals()['_port_pool'] = lambda: [taken, spare]
            try:
                self.assertEqual(free_port(), spare)
            finally:
                globals()['_port_pool'] = original


class WebSocketOracle(unittest.TestCase):
    """The framing both fakes speak, checked against RFC 6455's own example and against each other."""

    def test_accept_key_matches_rfc_example(self):
        self.assertEqual(ws_accept('dGhlIHNhbXBsZSBub25jZQ=='), 's3pPLMBiTxaQ9kYGzzhZRbK+xOo=')

    def test_round_trip_short_medium_long_masked_and_not(self):
        import io
        for size in (0, 5, 125, 126, 300, 65535, 70000):
            for mask in (False, True):
                payload = os.urandom(size)
                opcode, data, masked = ws_read(io.BytesIO(ws_frame(2, payload, mask)))
                self.assertEqual((opcode, data, masked), (2, payload, mask), (size, mask))

    def test_fragments_join_and_truncation_is_detected(self):
        import io
        first = bytes([0x01, 3]) + b'abc'                    # text, not final
        last = bytes([0x80, 3]) + b'def'                     # continuation, final
        self.assertEqual(ws_read(io.BytesIO(first + last))[:2], (1, b'abcdef'))
        with self.assertRaises(EOFError):
            ws_read(io.BytesIO(ws_frame(1, b'hello world', False)[:-3]))

    def test_ping_between_fragments_is_handed_over_and_the_message_assembles(self):
        import io
        data = ws_frame(1, b'{"half": ', False, fin=False) + ws_frame(9, MID_PING, False) + ws_frame(0, b'1}', False)
        seen = []
        self.assertEqual(ws_read(io.BytesIO(data), lambda op, payload: seen.append((op, payload)))[:2],
                         (1, b'{"half": 1}'))
        self.assertEqual(seen, [(9, MID_PING)])
        with self.assertRaises(AssertionError, msg='negative control: no handler, no silent loss'):
            ws_read(io.BytesIO(data))
        self.assertEqual(ws_read(io.BytesIO(ws_frame(9, b'p', True)))[:2], (9, b'p'), 'a ping outside a message returns')

    def test_fake_desktop_and_fake_service_talk(self):
        service = FakeLinkService('desk-token')
        self.addCleanup(service.stop)
        desktop = FakeDesktop(service.port, 'desk-token')
        self.addCleanup(desktop.close)
        self.assertEqual(desktop.status, 101)
        self.assertTrue(service.hello.wait(3))
        answer = service.request('status', {})
        self.assertTrue(answer and answer['ok'])
        refused = FakeDesktop(service.port, 'wrong-token')
        self.assertEqual(refused.status, 401, 'negative control: the fake service refuses a wrong token')


class ListenerOracle(unittest.TestCase):
    """Criterion 10's inspector finds a real listener in this process and does not flag a connected client."""

    def test_finds_tcp_and_unix_listeners_and_ignores_clients(self):
        before = set(listening_sockets(os.getpid(), include_children=False))
        tcp = socket.socket()
        tcp.bind(('127.0.0.1', 0))
        tcp.listen(1)
        self.addCleanup(tcp.close)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        unix = socket.socket(socket.AF_UNIX)
        unix.bind(directory.name + '/l.sock')
        unix.listen(1)
        self.addCleanup(unix.close)
        found = set(listening_sockets(os.getpid(), include_children=False)) - before
        self.assertTrue(any(kind.startswith('tcp') for kind, _ in found), found)
        self.assertTrue(any(kind == 'unix' for kind, _ in found), found)
        client = socket.create_connection(tcp.getsockname())
        self.addCleanup(client.close)
        accepted, _ = tcp.accept()
        self.addCleanup(accepted.close)
        tcp.close()
        unix.close()
        after = set(listening_sockets(os.getpid(), include_children=False)) - before
        self.assertEqual(after, set(), 'connected and accepted sockets are not listeners')

    def test_child_listener_is_found(self):
        child = subprocess.Popen([sys.executable, '-c', 'import socket,time\ns=socket.socket();s.bind(("127.0.0.1",0));'
                                  's.listen(1);print("up",flush=True);time.sleep(30)'], stdout=subprocess.PIPE)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), b'up')
        self.assertTrue(any(kind.startswith('tcp') for kind, _ in listening_sockets(os.getpid())),
                        'a listening child of this process is found through descendants()')


class CanaryAndRefusalOracle(unittest.TestCase):
    def test_canary_scanner(self):
        self.assertEqual(contains_canary({'a': {'b': [YT_URL]}}), [YT_ID])
        self.assertEqual(contains_canary(b'x ' + SECRET.encode()), [SECRET])
        self.assertEqual(contains_canary({'title': 'Canary video', 'room': 'Fixture room'}), [])

    def test_refusal_reader(self):
        self.assertIsNone(refusal_text(200, {'jsonrpc': '2.0', 'id': 1, 'result': {'content': []}}))
        self.assertIn('perform', refusal_text(200, {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32003,
                                                    'message': 'no perform grant'}}))
        self.assertIn('grant', refusal_text(200, {'result': {'isError': True, 'content': [
            {'type': 'text', 'text': 'no read grant'}]}}))
        self.assertIsNotNone(refusal_text(401, None))
        self.assertIsNotNone(refusal_text(200, 'not an object'))

    def test_tool_value_reader(self):
        self.assertEqual(tool_value({'result': {'structuredContent': {'id': 'x'}, 'content': []}}), {'id': 'x'})
        self.assertEqual(tool_value({'result': {'content': [{'type': 'text', 'text': '{"id": "y"}'}]}}), {'id': 'y'})


class JellyfinFakeOracle(unittest.TestCase):
    """Revision 2026-12-09 (JF1): the fake Jellyfin refuses what the real one refuses."""
    GOOD = 'MediaBrowser Client="oracle", Device="oracle", DeviceId="oracle", Version="1", Token="%s"'

    def setUp(self):
        self.jellyfin = FakeJellyfin()
        self.addCleanup(self.jellyfin.stop)
        self.port = int(self.jellyfin.url.rsplit(':', 1)[1])

    def status(self, path, headers=None):
        return http_request(self.port, 'GET', path, headers=headers)[0]

    def test_only_the_mediabrowser_authorization_header_is_accepted(self):
        good = {'Authorization': self.GOOD % JELLYFIN_SECRET}
        for path in ('/System/Info', '/Users/feedfacefeedfacefeedfacefeedface/Items', '/Items?SearchTerm=x'):
            self.assertEqual(self.status(path, good), 200, path)
            refused = {'no credential': (path, {}),
                       'X-Emby-Token': (path, {'X-Emby-Token': JELLYFIN_SECRET}),
                       'X-MediaBrowser-Token': (path, {'X-MediaBrowser-Token': JELLYFIN_SECRET}),
                       'X-Emby-Authorization': (path, {'X-Emby-Authorization': self.GOOD % JELLYFIN_SECRET}),
                       'api_key': (path + ('&' if '?' in path else '?') + 'api_key=' + JELLYFIN_SECRET, {}),
                       'ApiKey': (path + ('&' if '?' in path else '?') + 'ApiKey=' + JELLYFIN_SECRET, {}),
                       'a Bearer scheme': (path, {'Authorization': 'Bearer ' + JELLYFIN_SECRET}),
                       'the Emby scheme': (path, {'Authorization': (self.GOOD % JELLYFIN_SECRET).replace('MediaBrowser', 'Emby', 1)}),
                       'another key': (path, {'Authorization': self.GOOD % (JELLYFIN_SECRET + 'x')}),
                       'no Token field': (path, {'Authorization': 'MediaBrowser Client="oracle", Device="oracle"'})}
            for name, (target, headers) in refused.items():
                self.assertEqual(self.status(target, headers), 401, '%s on %s' % (name, path))
        self.assertEqual(self.status('/System/Info/Public'), 200, 'the public endpoint needs no key')

    def test_the_fault_reader_names_what_was_sent(self):
        good = ('/Items?UserId=u', {'authorization': self.GOOD % JELLYFIN_SECRET})
        self.assertEqual(jellyfin_auth_faults([good], JELLYFIN_SECRET), [])
        legacy = jellyfin_auth_faults([('/Items?UserId=u', {'X-Emby-Token': JELLYFIN_SECRET})], JELLYFIN_SECRET)
        self.assertEqual(len(legacy), 1)
        self.assertIn('x-emby-token (the key)', legacy[0])
        self.assertNotIn(JELLYFIN_SECRET, legacy[0])
        both = jellyfin_auth_faults([('/Items?api_key=' + JELLYFIN_SECRET, good[1])], JELLYFIN_SECRET)
        self.assertEqual(both, ['/Items: the key is in the URL'], 'a good header does not excuse a key in the URL')
        self.assertIn('no credential', jellyfin_auth_faults([('/Items', {})], JELLYFIN_SECRET)[0])


# ================================================================================================= PRODUCT: the service

class ServiceCase(unittest.TestCase):
    def setUp(self):
        if not SERVICE.is_file():
            self.fail(missing(SERVICE))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.jellyfin = FakeJellyfin()
        self.addCleanup(self.jellyfin.stop)

    def start(self, args=(), **kwargs):
        service = RunningService(self.dir, args, jellyfin=kwargs.pop('jellyfin', self.jellyfin.url), **kwargs)
        self.addCleanup(service.stop)
        return service

    def desktop(self, service, token, **kwargs):
        desktop = FakeDesktop(service.port, token, **kwargs)
        self.addCleanup(desktop.close)
        return desktop

    def connected(self, service, client, target, expect=True):
        def check():
            status, body = client.call('session_status', {'target': target})
            value = tool_value(body) if succeeded(status, body) else None
            return isinstance(value, dict) and value.get('available') is expect
        return wait_until(check, OFFLINE_S + 2, .2)

    def state_view(self, client):
        """What the service holds, seen through an all-grant token, to show that refusals change nothing."""
        view = {}
        for tool in ('list_stations', 'list_rooms'):
            status, body = client.call(tool, {})
            self.assertTrue(succeeded(status, body), '%s with read: %r' % (tool, body))
            view[tool] = tool_value(body)
        return json.dumps(view, sort_keys=True)


class Authentication(ServiceCase):
    """Criteria 3 and 4: no valid client token, no answer, on every method and tool; revocation and rotation."""

    def test_refused_without_a_valid_client_token_everywhere(self):
        service = self.start()
        full = service.token('full', GRANTS, ['desktop:alpha'])
        client = McpClient(service.port, full)
        created = tool_value(client.call('create_station', {'name': 'Secret station name', 'sources': [
            {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]})[1]) or {}
        tools = sorted({tool['name'] for tool in client.tools()} | set(REQUIRED_TOOLS))
        revoked = service.token('revoked', GRANTS, ['desktop:alpha'])
        service.revoke('revoked')
        desktop_token = service.token('alpha-desktop', desktop='alpha')
        bad = {'no header': None, 'basic': 'Basic ' + base64.b64encode(b'user:' + full.encode()).decode(),
               'empty bearer': 'Bearer ', 'unknown': 'Bearer ' + 'A' * 43, 'revoked': 'Bearer ' + revoked,
               'desktop token': 'Bearer ' + desktop_token, 'token without scheme': full,
               'token with junk': 'Bearer ' + full + 'x'}
        requests = [('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                    'clientInfo': {'name': 'x', 'version': '1'}}), ('ping', None), ('tools/list', None)]
        requests += [('tools/call', {'name': name, 'arguments': {'target': 'desktop:alpha'}}) for name in tools]
        for label, authorization in bad.items():
            for method, params in requests:
                payload = {'jsonrpc': '2.0', 'id': 7, 'method': method}
                if params is not None:
                    payload['params'] = params
                headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
                if authorization is not None:
                    headers['Authorization'] = authorization
                status, response_headers, raw = http_request(service.port, 'POST', '/mcp', json.dumps(payload).encode(),
                                                             headers)
                where = '%s, %s %s' % (label, method, (params or {}).get('name', ''))
                self.assertEqual(status, 401, where + ': HTTP %d %r' % (status, raw[:200]))
                self.assertIn('bearer', response_headers.get('www-authenticate', '').lower(), where)
                text = raw.decode('utf-8', 'replace')
                for leak in ['Secret station name', 'list_stations', 'create_station', LIBRARY_NAME,
                             created.get('id') or 'no-id-returned']:
                    self.assertNotIn(leak, text, where + ' reveals ' + leak)

    def test_authentication_comes_before_parsing(self):
        service = self.start()
        for raw in (b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list", "method": "x"}', b'[{"jsonrpc": "2.0"}]',
                    b'not json', b'{"id": NaN}', b'x' * 70000):
            # Revision 2026-12-06: the service may close after its 401 without draining a large unauthenticated
            # body; the client then sees the 401 or a closed connection, never a success.
            try:
                status, _, _ = http_request(service.port, 'POST', '/mcp', raw, {'Content-Type': 'application/json'})
            except (ConnectionError, http.client.RemoteDisconnected, http.client.BadStatusLine) as error:
                self.assertGreater(len(raw), 65536, 'only an oversized body may meet a closed connection: %r' % error)
                continue
            self.assertEqual(status, 401, 'an unauthenticated malformed body gets 401 first: %r' % raw[:40])

    def test_revocation_on_the_next_request_and_rotation(self):
        service = self.start()
        token = service.token('claude-code', ('read',))
        client = McpClient(service.port, token)
        self.assertTrue(client.tools())
        service.revoke('claude-code')
        status, _ = client.rpc('tools/list')
        self.assertEqual(status, 401, 'the next request after revoke is refused, with the service still running')
        self.assertIsNone(service.process.poll())
        rotated = service.token('claude-code', ('read',))
        self.assertNotEqual(rotated, token)
        self.assertEqual(mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, token)[0], 401)
        self.assertTrue(McpClient(service.port, rotated).tools())
        again = service.token('claude-code', ('read',))
        self.assertEqual(mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, rotated)[0], 401,
                         'adding the same name again stops the previous token')
        self.assertTrue(McpClient(service.port, again).tools())

    def test_desktop_token_revocation_refuses_the_next_link(self):
        service = self.start()
        token = service.token('alpha-desktop', desktop='alpha')
        self.assertEqual(self.desktop(service, token).status, 101)
        service.revoke('alpha-desktop')
        self.assertIn(self.desktop(service, token).status, (401, 403), 'a revoked desktop token opens no new link')

    def test_malformed_bodies_with_a_valid_token(self):
        service = self.start()
        token = service.token('full', GRANTS)
        client = McpClient(service.port, token)
        client.initialize()

        def code(raw):
            status, headers, body, _ = mcp_post(service.port, None, token, raw=raw, extra=client._extra())
            return status, (body or {}).get('error', {}).get('code') if isinstance(body, dict) else None
        cases = {'batch': (b'[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]', -32600),
                 'duplicate key': (b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "method": "tools/list"}', -32600),
                 'NaN': (b'{"jsonrpc": "2.0", "id": NaN, "method": "ping"}', -32600),
                 'not JSON-RPC 2.0': (b'{"jsonrpc": "1.0", "id": 1, "method": "ping"}', -32600),
                 'method not a string': (b'{"jsonrpc": "2.0", "id": 1, "method": 5}', -32600)}
        for label, (raw, expected) in cases.items():
            status, error = code(raw)
            self.assertTrue(error in (expected, -32700) or (status == 400 and error in (None, expected, -32700)),
                            '%s: HTTP %s error %s' % (label, status, error))
        status, error = code(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping',
                                         'params': {'pad': 'x' * 70000}}).encode())
        self.assertTrue(status == 413 or error == -32600, 'a body over 64 KiB is refused: HTTP %s %s' % (status, error))
        status, error = code(b'{"jsonrpc": "2.0", "id": 1, "method": "resources/delete_everything"}')
        self.assertEqual(error, -32601, 'an unknown method is -32601 (HTTP %s)' % status)
        for method in ('GET', 'DELETE'):
            status, _, _ = http_request(service.port, method, '/mcp', None, {'Authorization': 'Bearer ' + token})
            self.assertEqual(status, 405, method + ' /mcp')


class Reach(ServiceCase):
    """Criterion 2: Cloudflare headers, the source allowlist behind trusted proxies, and Origin."""

    def ok(self, service, token, extra):
        # initialize needs no session, so the status shows the reach decision alone
        return mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'x', 'version': '1'}}},
            token, extra=extra)[0]

    def test_cloudflare_headers_refused_on_mcp_and_link(self):
        service = self.start()
        token = service.token('full', GRANTS)
        desktop_token = service.token('alpha-desktop', desktop='alpha')
        McpClient(service.port, token).initialize()
        self.assertEqual(self.ok(service, token, {}), 200, 'positive control: loopback with a token is served')
        for header in ({'Cf-Connecting-Ip': '203.0.113.9'}, {'Cf-Ray': '8f00000000000000-HEL'},
                       {'CF-Connecting-IP': '192.168.0.10'}):
            self.assertEqual(self.ok(service, token, header), 403, 'a request through the tunnel: %r' % header)
            self.assertIn(self.desktop(service, desktop_token, extra_headers=header).status, (401, 403),
                          'a desktop link through the tunnel: %r' % header)

    def test_default_allows_loopback_only_and_allowlist_excludes_it(self):
        service = self.start(['--allow', '192.0.2.0/24'])
        token = service.token('full', GRANTS)
        self.assertEqual(self.ok(service, token, {}), 403, 'loopback is outside --allow 192.0.2.0/24')
        self.assertEqual(self.ok(service, token, {'X-Forwarded-For': '192.0.2.5'}), 403,
                         'X-Forwarded-For from an untrusted peer is ignored')

    def test_forwarded_for_behind_a_trusted_proxy(self):
        service = self.start(['--allow', '192.0.2.0/24', '--trusted-proxy', '127.0.0.1/32'])
        token = service.token('full', GRANTS)
        cases = {'192.0.2.5': 200, '198.51.100.7': 403, '192.0.2.5, 198.51.100.7': 403,
                 '198.51.100.7, 192.0.2.5': 200, '192.0.2.5, 127.0.0.1': 200}
        for forwarded, expected in cases.items():
            status = mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'x', 'version': '1'}}},
                token, extra={'X-Forwarded-For': forwarded})[0]
            self.assertEqual(status, expected, 'X-Forwarded-For %r' % forwarded)
        self.assertEqual(self.ok(service, token, {}), 403, 'the proxy itself (no X-Forwarded-For) is not a LAN client')

    def test_origin(self):
        service = self.start(['--allow-origin', 'https://allowed.example.test'])
        token = service.token('full', GRANTS)
        McpClient(service.port, token).initialize()
        self.assertEqual(self.ok(service, token, {'Origin': 'https://evil.example.test'}), 403)
        self.assertEqual(self.ok(service, token, {'Origin': 'null'}), 403)
        self.assertEqual(self.ok(service, token, {'Origin': 'https://allowed.example.test'}), 200)


class Secrets(ServiceCase):
    """Criterion 5 (service side): tokens are strong, never stored or logged in plain, and `token list` hides them."""

    def test_tokens_never_stored_or_logged(self):
        service = self.start()
        tokens = [service.token('client-%d' % i, GRANTS[:i + 1], ['desktop:alpha']) for i in range(3)]
        tokens.append(service.token('alpha-desktop', desktop='alpha'))
        self.assertEqual(len(set(tokens)), len(tokens))
        for token in tokens:
            self.assertGreaterEqual(len(token), TOKEN_MIN_CHARS, 'a token carries at least 128 bits')
        McpClient(service.port, tokens[0]).tools()
        mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, tokens[0] + 'x')
        mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, tokens[3])
        self.desktop(service, tokens[1])
        listing = service.cli('list', check=True)
        service.revoke('client-0')
        mcp_post(service.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, tokens[0])
        service.stop()
        for token in tokens:
            self.assertNotIn(token, listing.stdout + listing.stderr, '`token list` prints no token')
            self.assertNotIn(token, service.output(), 'the service log contains no token')
            for path in service.state.rglob('*'):
                if path.is_file():
                    data = path.read_bytes()
                    self.assertNotIn(token.encode(), data, '%s holds a token in plain' % path.name)
                    self.assertNotIn(token[:16].encode(), data, '%s holds a token prefix' % path.name)


class Grants(ServiceCase):
    """Criterion 6: every listed tool is checked against its grant, and a refusal has no effect."""

    def test_every_tool_against_every_wrong_grant(self):
        service = self.start()
        full = service.token('full', GRANTS, ['desktop:alpha'])
        desktop = self.desktop(service, service.token('alpha-desktop', desktop='alpha'))
        client = McpClient(service.port, full)
        created = tool_value(client.call('create_station', {'name': 'Grant fixture', 'sources': [
            {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]})[1]) or {}
        station_id = created.get('id', 'missing')
        tools = {tool['name']: tool for tool in client.tools()}
        for name, grant in REQUIRED_TOOLS.items():
            self.assertIn(name, tools, 'tools/list (with every grant) offers ' + name)
            self.assertEqual((tools[name].get('_meta') or {}).get(GRANT_META), grant, name + ' declares its grant')
        for name, tool in tools.items():
            self.assertIn((tool.get('_meta') or {}).get(GRANT_META), GRANTS, name + ' declares one of the four grants')
        before = self.state_view(client)
        sent_before = len(desktop.requests)
        tokens = {'no grants': service.token('none', (), ['desktop:alpha'])}
        for grant in GRANTS:
            others = tuple(g for g in GRANTS if g != grant)
            tokens['all but ' + grant] = service.token('not-' + grant, others, ['desktop:alpha'])
        arguments = {'target': 'desktop:alpha', 'station_id': station_id, 'id': station_id, 'name': 'Changed',
                     'action': 'pause', 'query': 'Canary', 'room_id': ROOM_TEMPLATE,
                     'sources': [{'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]}
        clients = {label: McpClient(service.port, token) for label, token in tokens.items()}
        for name, tool in tools.items():
            grant = (tool.get('_meta') or {}).get(GRANT_META)
            for label, wrong in clients.items():
                if label != 'no grants' and label != 'all but ' + grant:
                    continue
                for args in ({}, arguments):
                    status, body = wrong.call(name, args)
                    text = refusal_text(status, body)
                    self.assertIsNotNone(text, '%s with %s was not refused' % (name, label))
                    self.assertIn('grant', text.lower(), '%s with %s: the refusal names a grant: %s' % (name, label, text))
                    self.assertIn(grant, text.lower(), '%s with %s: the refusal names %s: %s' % (name, label, grant, text))
        time.sleep(.3)
        self.assertEqual(self.state_view(client), before, 'refused calls changed no station or room')
        self.assertEqual(len(desktop.requests), sent_before, 'refused calls sent nothing to the desktop')
        status, body = client.call('play', {'target': 'desktop:alpha', 'station_id': station_id})
        self.assertTrue(succeeded(status, body), 'positive control: the all-grant token plays: %r' % body)
        self.assertTrue(wait_until(lambda: len(desktop.requests) > sent_before, 5), 'positive control reached the desktop')


class ReadCompose(ServiceCase):
    """Criteria 7, 8 and 13 (may_leave): read and compose against the store and Jellyfin; configure."""

    def test_compose_returns_play_here_sends_nothing_and_survives_restart(self):
        service = self.start()
        compose = McpClient(service.port, service.token('compose', ('compose',)))
        read = McpClient(service.port, service.token('read', ('read',)))
        desktop = self.desktop(service, service.token('alpha-desktop', desktop='alpha'))
        reference = station_definition()['sources'][0]['reference']
        status, body = compose.call('create_station', {'name': 'Composed canary station', 'sources': [
            {'source_id': 'library', 'reference': reference}, {'source_id': 'youtube-video', 'url': YT_URL},
            {'source_id': 'twitch-channel', 'url': TWITCH_URL}]})
        self.assertTrue(succeeded(status, body), body)
        station = tool_value(body)
        self.assertIsInstance(station, dict)
        self.assertTrue(station.get('id'))
        self.assertRegex(station.get('play_here', ''), r'^listening-room://play\?')
        self.assertIn(str(station['id']), station['play_here'])
        flags = [source.get('may_leave') for source in station.get('sources', [])]
        self.assertEqual(flags, [True, False, False], 'library may leave; YouTube and Twitch may not (Decision 4)')
        status, body = compose.call('create_room', {'name': 'Composed canary room', 'room_id': ROOM_TEMPLATE,
                                                    'station_id': station['id']})
        self.assertTrue(succeeded(status, body), body)
        room = tool_value(body)
        self.assertTrue(room.get('id'))
        self.assertRegex(room.get('play_here', ''), r'^listening-room://play\?')
        self.assertIn(str(room['id']), room['play_here'])
        time.sleep(.3)
        self.assertEqual(desktop.requests, [], 'compose sent nothing to the desktop (no sound anywhere)')
        for tool, name in (('list_stations', 'Composed canary station'), ('list_rooms', 'Composed canary room')):
            status, body = read.call(tool, {})
            self.assertTrue(succeeded(status, body), body)
            self.assertIn(name, json.dumps(tool_value(body)), tool)
        self.assertEqual(desktop.requests, [], 'read sent nothing to the desktop')
        service.stop()
        restarted = self.start(state=service.state)
        read = McpClient(restarted.port, read.token)
        for tool, name in (('list_stations', 'Composed canary station'), ('list_rooms', 'Composed canary room')):
            self.assertIn(name, json.dumps(tool_value(read.call(tool, {})[1])), tool + ' after a restart')

    def test_search_library_and_jellyfin_down(self):
        service = self.start()
        read = McpClient(service.port, service.token('read', ('read',)))
        status, body = read.call('search_library', {'query': 'Canary'})
        self.assertTrue(succeeded(status, body), body)
        self.assertIn(LIBRARY_NAME, json.dumps(body))
        self.assertTrue(self.jellyfin.requests, 'the search reached the (fake) library')
        self.assertNotIn(JELLYFIN_SECRET, json.dumps(body), 'no answer contains the Jellyfin token')
        self.jellyfin.stop()
        status, body = read.call('search_library', {'query': 'Canary'})
        self.assertIsNotNone(refusal_text(status, body), 'an unreachable library is an error result')
        self.assertLess(status, 500, 'and not a crash of the request')
        self.assertNotIn(JELLYFIN_SECRET, json.dumps(body))
        self.assertTrue(succeeded(*read.call('list_stations', {})), 'the service keeps serving')

    def test_search_library_authenticates_as_jellyfin_requires(self):
        """Criterion 7, revision 2026-12-09 (JF1). Deployed 2.13.0 sent `X-Emby-Token`; Jellyfin (legacy
        authorization disabled) answered 401 and the search failed. The request must carry the key as
        `Authorization: MediaBrowser ..., Token="<key>"`, and in no URL."""
        service = self.start()
        read = McpClient(service.port, service.token('read', ('read',)))
        status, body = read.call('search_library', {'query': 'Canary'})
        self.assertTrue(self.jellyfin.requests, 'the search reached the (fake) library')
        self.assertEqual(jellyfin_auth_faults(self.jellyfin.requests, JELLYFIN_SECRET), [],
                         'every request to Jellyfin authenticates with the MediaBrowser Authorization header')
        self.assertTrue(succeeded(status, body), body)
        self.assertIn(LIBRARY_NAME, json.dumps(body))

    def test_configure(self):
        service = self.start()
        compose = McpClient(service.port, service.token('compose', ('compose', 'read')))
        configure = McpClient(service.port, service.token('configure', ('configure', 'read')))
        station = tool_value(compose.call('create_station', {'name': 'To be renamed', 'sources': [
            {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]})[1])
        self.assertIsNotNone(refusal_text(*compose.call('update_station', {'id': station['id'], 'name': 'Nope'})))
        self.assertIsNotNone(refusal_text(*compose.call('delete_station', {'id': station['id']})))
        self.assertTrue(succeeded(*configure.call('update_station', {'id': station['id'], 'name': 'Renamed station'})))
        listed = json.dumps(tool_value(configure.call('list_stations', {})[1]))
        self.assertIn('Renamed station', listed)
        self.assertNotIn('To be renamed', listed)
        self.assertTrue(succeeded(*configure.call('delete_station', {'id': station['id']})))
        self.assertNotIn('Renamed station', json.dumps(tool_value(configure.call('list_stations', {})[1])))


class Perform(ServiceCase):
    """Criterion 9 and the service side of 11: perform on the granted target only; off and silent desktops."""

    def setUp(self):
        super().setUp()
        self.service = self.start()
        composer = McpClient(self.service.port, self.service.token('compose', ('compose',)))
        self.station = tool_value(composer.call('create_station', {'name': 'Perform fixture', 'sources': [
            {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]})[1]) or {}
        self.room = tool_value(composer.call('create_room', {'name': 'Perform room', 'room_id': ROOM_TEMPLATE})[1]) or {}

    def test_only_the_granted_desktop_receives(self):
        service = self.service
        alpha = self.desktop(service, service.token('alpha-desktop', desktop='alpha'))
        beta = self.desktop(service, service.token('beta-desktop', desktop='beta'))
        a = McpClient(service.port, service.token('client-a', ('read', 'perform'), ['desktop:alpha']))
        self.assertTrue(self.connected(service, a, 'desktop:alpha'))
        for name, args in (('play', {'station_id': self.station.get('id')}), ('play', {'room_id': self.room.get('id')}),
                           ('transport', {'action': 'pause'})):
            status, body = a.call(name, dict(args, target='desktop:beta'))
            self.assertIsNotNone(refusal_text(status, body), name + ' on an ungranted desktop is refused')
            status, body = a.call(name, dict(args, target='desktop:alpha'))
            self.assertTrue(succeeded(status, body), '%s on the granted desktop: %r' % (name, body))
        self.assertTrue(wait_until(lambda: len(alpha.requests) >= 3, 5), alpha.requests)
        time.sleep(.3)
        self.assertEqual(beta.requests, [], 'the other desktop received nothing')
        ops = [request.get('op') for request in alpha.requests]
        self.assertEqual(ops, ['play', 'play', 'transport'])
        self.assertIn('station', alpha.requests[0].get('args', {}))
        self.assertIn('room', alpha.requests[1].get('args', {}))
        self.assertEqual(alpha.requests[2].get('args', {}).get('action'), 'pause')
        status, body = a.call('session_status', {'target': 'desktop:beta'})
        self.assertIsNotNone(refusal_text(status, body), 'status of an ungranted desktop is refused')
        self.assertNotIn('Fixture room', json.dumps(body))

    def test_hello_cannot_choose_another_session_and_newer_link_replaces(self):
        service = self.service
        alpha_token = service.token('alpha-desktop', desktop='alpha')
        impostor = self.desktop(service, alpha_token, hello_session='beta')
        b = McpClient(service.port, service.token('client-b', ('read', 'perform'), ['desktop:beta']))
        a = McpClient(service.port, service.token('client-a', ('read', 'perform'), ['desktop:alpha']))
        self.assertTrue(self.connected(service, a, 'desktop:alpha'), 'the link counts for the token\'s session')
        status, body = b.call('session_status', {'target': 'desktop:beta'})
        self.assertTrue(succeeded(status, body) and tool_value(body).get('available') is False,
                        'a hello naming beta does not make beta available: %r' % body)
        b.call('play', {'target': 'desktop:beta', 'station_id': self.station.get('id')})
        time.sleep(.3)
        self.assertEqual(impostor.requests, [], 'nothing for beta reaches a link opened with alpha\'s token')
        newer = self.desktop(service, alpha_token)
        time.sleep(.3)
        self.assertTrue(succeeded(*a.call('transport', {'target': 'desktop:alpha', 'action': 'pause'})))
        self.assertTrue(wait_until(lambda: newer.requests, 5), 'the newer link receives')
        self.assertEqual(impostor.requests, [], 'the replaced link receives nothing')

    def test_client_token_refused_on_the_link(self):
        client_token = self.service.token('client', GRANTS, ['desktop:alpha'])
        self.assertIn(self.desktop(self.service, client_token).status, (401, 403))
        self.assertIn(self.desktop(self.service, None).status, (401, 403))
        self.assertIn(self.desktop(self.service, 'B' * 43).status, (401, 403))

    def test_off_desktop_and_disconnect_report_unavailable(self):
        service = self.service
        g = McpClient(service.port, service.token('client-g', ('read', 'perform'), ['desktop:gamma']))
        status, body = g.call('session_status', {'target': 'desktop:gamma'})
        self.assertTrue(succeeded(status, body) and tool_value(body).get('available') is False, body)
        started = time.monotonic()
        status, body = g.call('play', {'target': 'desktop:gamma', 'station_id': self.station.get('id')})
        self.assertLess(time.monotonic() - started, OFFLINE_S, 'an off desktop answers at once')
        self.assertIn('unavailable', (refusal_text(status, body) or '').lower(), body)
        gamma = self.desktop(service, service.token('gamma-desktop', desktop='gamma'))
        self.assertTrue(self.connected(service, g, 'desktop:gamma'))
        gamma.close()
        self.assertTrue(self.connected(service, g, 'desktop:gamma', expect=False), 'a dropped link reports unavailable')
        status, body = g.call('transport', {'target': 'desktop:gamma', 'action': 'pause'})
        self.assertIn('unavailable', (refusal_text(status, body) or '').lower(), body)

    def test_silent_desktop_reports_unavailable_within_ten_seconds(self):
        service = self.service
        silent = self.desktop(service, service.token('silent-desktop', desktop='silent'), answer=False)
        s = McpClient(service.port, service.token('client-s', ('read', 'perform'), ['desktop:silent']))
        self.assertTrue(self.connected(service, s, 'desktop:silent'))
        started = time.monotonic()
        try:
            status, body = s.call('transport', {'target': 'desktop:silent', 'action': 'pause'})
        except (TimeoutError, socket.timeout):
            self.fail('a desktop that does not answer held the request past 20 s (limit 10 s)')
        elapsed = time.monotonic() - started
        self.assertTrue(silent.requests, 'the request reached the silent desktop')
        self.assertLess(elapsed, SILENT_S + 3, 'a desktop that does not answer is given up within 10 s')
        self.assertIn('unavailable', (refusal_text(status, body) or '').lower(), body)

    def test_station_target_unavailable_until_o18s_and_grant_first(self):
        service = self.service
        station_target = 'station:%s' % self.station.get('id')
        alpha = self.desktop(service, service.token('alpha-desktop', desktop='alpha'))
        holder = McpClient(service.port, service.token('stream', ('perform',), [station_target]))
        status, body = holder.call('play', {'target': station_target, 'station_id': self.station.get('id')})
        self.assertIn('unavailable', (refusal_text(status, body) or '').lower(), body)
        other = McpClient(service.port, service.token('alpha-only', ('perform',), ['desktop:alpha']))
        status, body = other.call('play', {'target': station_target, 'station_id': self.station.get('id')})
        text = (refusal_text(status, body) or '').lower()
        self.assertTrue(text and 'unavailable' not in text and ('grant' in text or 'target' in text),
                        'an ungranted station target is refused for the grant, not reported unavailable: %s' % text)
        time.sleep(.3)
        self.assertEqual(alpha.requests, [], 'station targets never reach a desktop')


class Bridge(ServiceCase):
    """Criterion 5 (client side) and the Claude Desktop path: the stdio bridge."""

    def bridge(self, url, path):
        return subprocess.Popen([sys.executable, str(SERVICE), 'bridge', '--service', url, '--token-file', str(path)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_bridge_relays_stdio(self):
        service = self.start()
        path = token_file(self.dir, service.token('desktop-app', ('read',)))
        process = self.bridge('http://127.0.0.1:%d' % service.port, path)
        self.addCleanup(process.kill)
        messages = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                        'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'x', 'version': '1'}}},
                    {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                    {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'create_station',
                                                                                   'arguments': {'name': 'x'}}}]
        process.stdin.write(b''.join(json.dumps(m).encode() + b'\n' for m in messages))
        process.stdin.flush()
        answers = {}
        deadline = time.monotonic() + 15
        while len(answers) < 3 and time.monotonic() < deadline:
            line = process.stdout.readline()
            if not line:
                break
            message = json.loads(line)
            answers[message.get('id')] = message
        process.stdin.close()
        self.assertIn('result', answers.get(1, {}), answers)
        self.assertIn('list_stations', json.dumps(answers.get(2)), 'tools/list through the bridge')
        text = refusal_text(200, answers.get(3))
        self.assertTrue(text and 'compose' in text.lower(), 'grants hold through the bridge: %r' % answers.get(3))

    def test_bridge_refuses_open_token_file_and_plain_remote_url(self):
        service = self.start()
        token = service.token('desktop-app', ('read',))
        for url, mode, words in (('http://127.0.0.1:%d' % service.port, 0o644, ('permission', 'mode', 'readable', '0600')),
                                 ('http://192.0.2.10:8080', 0o600, ('tls', 'https', 'loopback'))):
            path = token_file(self.dir, token, mode, name='token-%o' % mode)
            process = self.bridge(url, path)
            try:
                out, err = process.communicate(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n', timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                self.fail('the bridge did not fail at once for %s with mode %o' % (url, mode))
            self.assertNotEqual(process.returncode, 0, '%s, mode %o' % (url, mode))
            message = (out + err).decode(errors='replace').lower()
            self.assertTrue(any(word in message for word in words), 'the bridge says why: %r' % message[-300:])
            self.assertNotIn(token, message)


# ================================================================================================= PRODUCT: the link

class LinkCase(unittest.TestCase):
    def setUp(self):
        if not LINK.is_file():
            self.fail(missing(LINK))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        os.chmod(self.dir, 0o700)
        self.token = 'desk-' + base64.urlsafe_b64encode(os.urandom(24)).decode().rstrip('=')
        self.token_path = token_file(self.dir, self.token)

    def session(self):
        session = FakeSession(self.dir)
        self.addCleanup(session.stop)
        return session

    def fake_service(self, **kwargs):
        service = FakeLinkService(self.token, **kwargs)
        self.addCleanup(service.stop)
        return service

    def link(self, url, socket_path, token_path=None, environment=None):
        link = RunningLink(self.dir, url, token_path or self.token_path, socket_path, environment)
        self.addCleanup(link.stop)
        return link

    def connected(self, service, link):
        if not service.hello.wait(CONNECT_S):
            self.fail('the link did not connect within %d s: %s' % (CONNECT_S, link.output()[-1500:]))


class LinkConnection(LinkCase):
    """Criteria 5, 10 and 12: the token in the header only, no listener, reconnection and backoff."""

    def test_connects_with_the_token_in_the_header_and_listens_nowhere(self):
        session = self.session()
        service = self.fake_service()
        link = self.link(service.url, session.path)
        self.connected(service, link)
        start, headers = service.heads[-1]
        self.assertTrue(start.startswith('GET /desktop/link'), start)
        self.assertNotIn(self.token, start, 'the token is never in the URL')
        self.assertEqual(headers.get('authorization'), 'Bearer ' + self.token)
        hello = service.hellos()[0]
        self.assertEqual((hello.get('type'), hello.get('protocol')), ('hello', 1))
        self.assertIs(hello.get('status', {}).get('available'), True)
        self.assertEqual(listening_sockets(link.process.pid), [], 'the link and its children own no listening socket')
        answer = service.request('status', {})
        self.assertTrue(answer and answer.get('ok'), answer)
        self.assertEqual(listening_sockets(link.process.pid), [])
        self.assertNotIn(self.token, link.output(), 'the link logs no token')

    def test_waits_for_the_service_then_reconnects_after_a_drop(self):
        session = self.session()
        port = free_port()
        link = self.link('http://127.0.0.1:%d' % port, session.path)
        time.sleep(3)
        self.assertTrue(link.alive(), 'the link keeps retrying while the service is down: ' + link.output()[-800:])
        service = self.fake_service(port=port)
        self.connected(service, link)
        service.hello.clear()
        service.drop()
        self.connected(service, link)
        self.assertTrue(link.alive())

    def test_refused_token_backs_off(self):
        session = self.session()
        service = self.fake_service(refuse=True)
        link = self.link(service.url, session.path)
        if not wait_until(lambda: service.attempts, CONNECT_S):
            self.fail('the link never tried: ' + link.output()[-800:])
        first = service.attempts[0]
        time.sleep(6)
        recent = [t for t in service.attempts if t >= first]
        window = time.monotonic() - first
        self.assertLessEqual(len(recent), int(window) + 2, 'at most one attempt a second when refused: %d in %.1f s'
                             % (len(recent), window))
        self.assertGreaterEqual(len(recent), 2, 'it keeps retrying (first retry within 2 s)')
        self.assertTrue(link.alive())

    def test_no_session_socket_reports_unavailable(self):
        service = self.fake_service()
        link = self.link(service.url, self.dir / 'runtime' / 'absent.sock')
        self.connected(service, link)
        self.assertIs(service.hellos()[0].get('status', {}).get('available'), False)
        answer = service.request('play', {'station': station_definition()})
        self.assertTrue(answer is not None and answer.get('ok') is False, answer)
        self.assertTrue(link.alive())

    def test_refuses_open_token_file_and_plain_remote_url(self):
        session = self.session()
        service = self.fake_service()
        open_file = token_file(self.dir, self.token, 0o644, name='open-token')
        for url, path, words in ((service.url, open_file, ('permission', 'mode', 'readable', '0600')),
                                 ('http://192.0.2.10:8080', self.token_path, ('tls', 'https', 'wss', 'loopback'))):
            link = self.link(url, session.path, token_path=path)
            try:
                link.process.wait(10)
            except subprocess.TimeoutExpired:
                self.fail('the link did not fail at once for %s (%s)' % (url, path.name))
            self.assertNotEqual(link.process.returncode, 0)
            message = link.output().lower()
            self.assertTrue(any(word in message for word in words), 'the link says why: %r' % message[-300:])
            self.assertNotIn(self.token, message)
        self.assertEqual(service.attempts, [], 'neither refused configuration reached the service')


class LinkVocabulary(LinkCase):
    """Criterion 11: only play, transport and status act on the session; anything else does nothing."""

    def test_hostile_ops_do_nothing_and_allowed_ops_act(self):
        session = self.session()
        service = self.fake_service()
        link = self.link(service.url, session.path)
        self.connected(service, link)
        hostile = [('settings', {'jellyfin_token': 'x'}), ('online', {'service': 'jellyfin', 'token': 'x'}),
                   ('link', {'url': 'https://evil.example.test/', 'destination': 'original'}),
                   ('delete', {'room_id': ROOM_TEMPLATE}), ('station.delete', {'id': 'any'}),
                   ('metadata.configure_acoustid', {'key': 'x'}), ('save', {}), ('enter', {'room_id': ROOM_TEMPLATE}),
                   ('video', {'action': 'start', 'url': YT_URL}), ('subscribe', {}), ('', {}), ('PLAY', {}),
                   ('transport', {'action': 'delete'}), ('transport', {'action': 'settings'})]
        for op, args in hostile:
            answer = service.request(op, args)
            self.assertTrue(answer is not None and answer.get('ok') is False, 'op %r: %r' % (op, answer))
        time.sleep(.5)
        self.assertEqual(session.controller.acted(), [], 'hostile ops reached the session: %r'
                         % session.controller.acted())
        answer = service.request('transport', {'action': 'pause'})
        self.assertTrue(answer and answer.get('ok'), answer)
        self.assertTrue(wait_until(lambda: set(session.controller.acted()) & TRANSPORT_SESSION_ACTIONS, 3),
                        'transport acted on the session: %r' % session.controller.dispatched)
        answer = service.request('play', {'station': station_definition()})
        self.assertTrue(answer and answer.get('ok'), answer)
        self.assertTrue(wait_until(lambda: set(session.controller.acted()) & PLAY_SESSION_ACTIONS, 3),
                        'play acted on the session: %r' % session.controller.dispatched)
        unexpected = set(session.controller.acted()) - TRANSPORT_SESSION_ACTIONS - PLAY_SESSION_ACTIONS
        self.assertEqual(unexpected, set(), 'only playback actions reach the session')


class LinkPrivacy(LinkCase):
    """Criterion 13: no locator of a local-only source, and no credential or setting, leaves in any frame."""

    def test_no_canary_in_any_frame(self):
        session = self.session()
        service = self.fake_service()
        link = self.link(service.url, session.path)
        self.connected(service, link)
        for op, args in (('status', {}), ('transport', {'action': 'pause'}), ('play', {'station': station_definition()})):
            service.request(op, args)
        session.controller.change(room_volume=80., errors={'refresh': 'token=%s at %s' % (SECRET, TWITCH_URL)})
        session.controller.change(video={'url': YT_URL, 'name': 'Canary video 2'})
        time.sleep(2)
        service.request('status', {})
        self.assertTrue(service.frames, 'the link sent frames')
        for frame in service.frames:
            self.assertEqual(contains_canary(frame), [], 'a frame carries a local-only locator or a credential: %s'
                             % frame[:300])
        self.assertTrue(any(b'"status"' in frame for frame in service.frames), 'status was reported')


# ================================================================================================= STRENGTHENING 2026-12-06
# Source: independent review of the implementation, 2026-12-06. Recorded in the plan's Acceptance revisions.

class CanaryListener:
    """A loopback port that hostile URLs point at: any connection to it is a fetch that must not happen."""

    def __init__(self):
        self.accepted = []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(16)
        self.url = 'http://127.0.0.1:%d' % self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            self.accepted.append(time.monotonic())
            connection.close()

    def stop(self):
        self.sock.close()


def hostile_definitions(canary_url):
    """(label, op args) pairs: play definitions a compromised service could send. Every one must be refused whole."""
    library = station_definition()['sources'][0]

    def station(sources, **extra):
        return dict({'id': 'svc-hostile', 'name': 'Hostile station', 'sources': sources}, **extra)
    clip = {'source': 'fixture', 'allowed_placement': 'between_tracks'}
    stations = {
        'custom stream to loopback': station([{'source_id': 'custom-stream', 'url': canary_url + '/stream'}]),
        'custom stream to the LAN': station([{'source_id': 'custom-stream', 'url': 'http://192.168.1.20:8000/stream'}]),
        'catalogue id with a url override': station([{'source_id': 'somafm-drone-zone', 'id': 'somafm-drone-zone',
                                                      'url': canary_url + '/radio'}]),
        'library source with a url': station([dict(library, url=canary_url + '/x.flac')]),
        'library source with a file url': station([dict(library, url='file:///etc/passwd')]),
        'resolver flag with a url': station([dict(library, resolver=True, url='https://example.test/page')]),
        'resolver flag alone': station([dict(library, resolver='yt-dlp')]),
        'unknown source id': station([{'source_id': 'evil-provider', 'url': 'https://example.test/a.mp3'}]),
        'youtube id on another host': station([{'source_id': 'youtube-video', 'url': canary_url + '/watch?v=x'}]),
        'youtube id over http to the LAN': station([{'source_id': 'youtube-video', 'url': 'http://10.0.0.5/watch?v=x'}]),
        'twitch id on another host': station([{'source_id': 'twitch-channel', 'url': 'https://twitch.example.test/x'}]),
        'hostile fallback': station([library], fallbacks=[{'source_id': 'custom-stream', 'url': canary_url + '/f'}]),
        'presenter clip from a file': station([library], preferences={'presenter_clips': [dict(clip, audio='/etc/passwd')]}),
        'presenter clip from a url': station([library], presenter_clips=[dict(clip, audio=canary_url + '/clip.wav')]),
    }
    cases = [(label, {'station': definition}) for label, definition in stations.items()]
    cases.append(('room carrying a hostile station', {'room': {
        'id': 'svc-room', 'name': 'Hostile room', 'room_id': ROOM_TEMPLATE,
        'station': stations['custom stream to loopback']}}))
    return cases


class HostileDefinitions(LinkCase):
    """Criterion 11, strengthened: a play definition from the service is checked by the desktop, on the link path
    and on the Play here path. Loopback, LAN, other-host or non-https URLs, unknown source ids, resolver flags and
    presenter clip audio are refused whole: no session action and no fetch."""

    def setUp(self):
        super().setUp()
        self.canary = CanaryListener()
        self.addCleanup(self.canary.stop)

    def test_link_path_refuses_hostile_definitions(self):
        session = self.session()
        service = self.fake_service()
        link = self.link(service.url, session.path)
        self.connected(service, link)
        for label, args in hostile_definitions(self.canary.url):
            answer = service.request('play', args)
            self.assertTrue(answer is not None and answer.get('ok') is False, '%s: %r' % (label, answer))
        time.sleep(1)
        self.assertEqual(session.controller.acted(), [], 'a hostile definition reached the session: %r'
                         % session.controller.dispatched)
        self.assertEqual(self.canary.accepted, [], 'a hostile URL was fetched')
        answer = service.request('play', {'station': station_definition()})
        self.assertTrue(answer and answer.get('ok'), 'positive control: a library station plays: %r' % answer)
        self.assertTrue(wait_until(lambda: set(session.controller.acted()) & PLAY_SESSION_ACTIONS, 3))

    def resolve(self, service, uri, token_path=None):
        import desktop_link
        return desktop_link.resolve(uri, service=service.url, token_file=str(token_path or self.token_path))

    def test_play_here_path_refuses_hostile_definitions(self):
        session = self.session()
        service = self.fake_service()
        os.environ['LISTENING_SESSION_SOCKET'] = str(session.path)
        self.addCleanup(os.environ.pop, 'LISTENING_SESSION_SOCKET', None)
        for label, args in hostile_definitions(self.canary.url):
            kind = 'station' if 'station' in args else 'room'
            service.play_body = args
            uri = 'listening-room://play?%s=%s' % (kind, args[kind]['id'])
            try:
                resolved = self.resolve(service, uri)
            except Exception:
                continue
            self.fail('%s: Play here resolved a hostile definition: %r' % (label, resolved))
        service.play_body = {'station': station_definition()}
        resolved = self.resolve(service, 'listening-room://play?station=svc-station-1')
        self.assertEqual(resolved.get('name'), 'O18M fixture station', 'positive control: a library station resolves')
        self.assertIn('enter', resolved)
        time.sleep(.5)
        self.assertEqual(self.canary.accepted, [], 'a hostile URL was fetched')
        self.assertEqual(session.controller.acted(), [], 'resolving a Play here link started something')


class PlayHere(ServiceCase):
    """Criterion 7, strengthened: the Play here flow end to end. GET /desktop/play with the desktop token,
    desktop_link.resolve() starts nothing, and the window plays only when the listener chooses Play; the
    confirmation's default and close responses play nothing."""

    def test_service_play_definition_and_resolve_start_nothing(self):
        if not LINK.is_file():
            self.fail(missing(LINK))
        service = self.start()
        compose = McpClient(service.port, service.token('compose', ('compose',)))
        station = tool_value(compose.call('create_station', {'name': 'Play here fixture', 'sources': [
            {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]})[1]) or {}
        room = tool_value(compose.call('create_room', {'name': 'Play here room', 'room_id': ROOM_TEMPLATE})[1]) or {}
        desktop_path = token_file(self.dir, service.token('alpha-desktop', desktop='alpha'), name='desktop-token')
        client_path = token_file(self.dir, service.token('client', GRANTS), name='client-token')
        session = FakeSession(self.dir)
        self.addCleanup(session.stop)
        os.environ['LISTENING_SESSION_SOCKET'] = str(session.path)
        self.addCleanup(os.environ.pop, 'LISTENING_SESSION_SOCKET', None)
        import desktop_link
        url = 'http://127.0.0.1:%d' % service.port
        resolved = desktop_link.resolve(station.get('play_here', ''), service=url, token_file=str(desktop_path))
        self.assertEqual(resolved.get('name'), 'Play here fixture')
        self.assertIn('enter', resolved)
        resolved = desktop_link.resolve(room.get('play_here', ''), service=url, token_file=str(desktop_path))
        self.assertEqual(resolved.get('name'), 'Play here room')
        with self.assertRaises(Exception, msg='a client token cannot resolve a Play here link'):
            desktop_link.resolve(station.get('play_here', ''), service=url, token_file=str(client_path))
        status, _, _ = http_request(service.port, 'GET', '/desktop/play?station=%s' % station.get('id'), None,
                                    {'Authorization': 'Bearer ' + client_path.read_text().strip()})
        self.assertIn(status, (401, 403), 'GET /desktop/play refuses a client token')
        status, _, _ = http_request(service.port, 'GET', '/desktop/play?station=%s' % station.get('id'), None, {})
        self.assertEqual(status, 401, 'GET /desktop/play refuses no token')
        time.sleep(.3)
        self.assertEqual(session.controller.acted(), [], 'resolving started something on the session')

    CONFIRM_CHILD = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import gi
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
import next_listen, desktop_link
dialogs, calls = [], []

class Dialog:
    def __init__(self, *args, **kwargs):
        self.responses, self.default, self.close, self.handlers = [], None, None, []
        dialogs.append(self)
    @classmethod
    def new(cls, *args, **kwargs):
        return cls()
    def add_response(self, identity, label): self.responses.append(identity)
    def add_responses(self, *pairs): self.responses.extend(pairs[0::2])
    def set_default_response(self, identity): self.default = identity
    def set_close_response(self, identity): self.close = identity
    def connect(self, signal, handler, *extra): self.handlers.append((signal, handler, extra))
    def __getattr__(self, name): return lambda *args, **kwargs: None
    def emit_response(self, identity):
        for signal, handler, extra in self.handlers:
            if signal.startswith('response'):
                handler(self, identity, *extra)

class FakeAdw:
    AlertDialog = MessageDialog = Dialog
    def __getattr__(self, name): return getattr(next_listen.Adw, name)
real_adw = next_listen.Adw
fake = FakeAdw(); fake.ResponseAppearance = real_adw.ResponseAppearance
next_listen.Adw = fake
next_listen.run_async = lambda fn, on_ok=None, on_err=None, pool=None: on_ok(fn()) if on_ok else fn()
desktop_link.resolve = lambda uri, *a, **k: {'name': 'Fixture station',
                                             'enter': {'music': {'source_id': 'library', 'name': 'Fixture station'}}}

class Window:
    def get_visible_dialog(self): return None
    def __getattr__(self, name):
        return lambda *args, **kwargs: calls.append([name, json.loads(json.dumps(args, default=str))])

page = types.SimpleNamespace(window=Window(), closed=False)
next_listen.ListenPage.open_play_here(page, 'listening-room://play?station=abc')

def entered():
    return [call for call in calls if 'enter' in json.dumps(call[1])]
report = {'dialogs': len(dialogs)}
if dialogs:
    dialog = dialogs[-1]
    report.update(responses=dialog.responses, default=dialog.default, close=dialog.close, before=len(entered()))
    for key in ('default', 'close'):
        if report[key] is not None:
            dialog.emit_response(report[key])
        report['after_' + key] = len(entered())
    play = [r for r in dialog.responses if r not in (dialog.default, dialog.close)]
    report['play_response'] = play[0] if play else None
    if play:
        dialog.emit_response(play[0])
    report['after_play'] = len(entered())
print(json.dumps(report))
'''

    def test_window_confirms_and_cancel_is_the_default(self):
        listen = SOURCE / 'next_listen.py'
        if not LINK.is_file():
            self.fail(missing(LINK))
        result = subprocess.run([sys.executable, '-c', self.CONFIRM_CHILD, str(SOURCE)], capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, 0, 'the Play here path of %s could not be driven: %s'
                         % (listen.name, result.stderr[-1500:]))
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(report['dialogs'], 1, 'opening a Play here link asks the listener first')
        self.assertEqual(report['before'], 0, 'nothing plays before the listener answers')
        self.assertIsNotNone(report['default'], 'the confirmation has a default response')
        self.assertEqual(report['after_default'], 0, 'the default response (%r) plays nothing: Cancel is the default'
                         % report['default'])
        self.assertIsNotNone(report['close'], 'closing the confirmation has a response')
        self.assertEqual(report['after_close'], 0, 'closing the confirmation plays nothing')
        self.assertEqual(report['after_play'], 1, 'choosing Play (%r) enters once' % report['play_response'])


class FramedRequests(ServiceCase):
    """Criterion 3, strengthened: request framing a proxy could read differently is refused, and has no effect."""

    def raw(self, port, head_lines, body):
        connection = socket.create_connection(('127.0.0.1', port), timeout=10)
        try:
            connection.sendall(('\r\n'.join(head_lines) + '\r\n\r\n').encode() + body)
            data = b''
            while b'\r\n' not in data:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                data += chunk
        except (ConnectionError, socket.timeout) as error:
            return 0, repr(error)
        finally:
            connection.close()
        line = data.split(b'\r\n', 1)[0].decode('latin-1')
        parts = line.split()
        return (int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0), line

    def test_transfer_encoding_and_duplicate_content_length_refused(self):
        service = self.start()
        token = service.token('full', GRANTS)
        reader = McpClient(service.port, token)

        def body(name):
            return json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                'name': 'create_station', 'arguments': {'name': name, 'sources': [
                    {'source_id': 'library', 'reference': station_definition()['sources'][0]['reference']}]}}}).encode()
        head = ['POST /mcp HTTP/1.1', 'Host: 127.0.0.1:%d' % service.port, 'Authorization: Bearer ' + token,
                'Content-Type: application/json', 'Accept: application/json, text/event-stream']
        control = body('Framing control')
        status, line = self.raw(service.port, head + ['Content-Length: %d' % len(control)], control)
        self.assertEqual(status, 200, 'positive control: a plainly framed call is served (%s)' % line)
        payloads = {}
        data = body('Smuggled chunked')
        payloads['chunked'] = (head + ['Transfer-Encoding: chunked'],
                               b'%x\r\n' % len(data) + data + b'\r\n0\r\n\r\n')
        data = body('Smuggled chunked with length')
        chunked = b'%x\r\n' % len(data) + data + b'\r\n0\r\n\r\n'
        payloads['chunked and Content-Length'] = (head + ['Content-Length: %d' % len(chunked),
                                                          'Transfer-Encoding: chunked'], chunked)
        data = body('Smuggled identity encoding')
        payloads['Transfer-Encoding identity'] = (head + ['Content-Length: %d' % len(data),
                                                          'Transfer-Encoding: identity'], data)
        data = body('Smuggled equal lengths')
        payloads['two equal Content-Length'] = (head + ['Content-Length: %d' % len(data)] * 2, data)
        data = body('Smuggled unequal lengths')
        payloads['two different Content-Length'] = (head + ['Content-Length: %d' % len(data),
                                                            'Content-Length: %d' % (len(data) + 7)], data + b' ' * 7)
        data = body('Smuggled list length')
        payloads['Content-Length list'] = (head + ['Content-Length: %d, %d' % (len(data), len(data))], data)
        for label, (lines, raw) in payloads.items():
            status, line = self.raw(service.port, lines, raw)
            self.assertTrue(400 <= status < 500 or status == 501 or status == 0,
                            '%s is refused (got %s)' % (label, line))
        listed = json.dumps(tool_value(reader.call('list_stations', {})[1]))
        self.assertIn('Framing control', listed)
        self.assertNotIn('Smuggled', listed, 'a refused request created a station')


class SlowClients(ServiceCase):
    """Criterion 2, strengthened: a reachable client cannot hold the service. A request whose head and body have not
    arrived within HEAD_BODY_S of the connection opening is closed, whether it sends nothing, part of a head, a head
    and a short body, or drips a byte at a time; and IDLE_BURST idle connections do not stop an authenticated request
    being served within SERVED_S."""

    def closed_by(self, connection, deadline):
        """True if the service closed `connection` before `deadline` (any answer, such as a 408, may come first)."""
        connection.settimeout(.5)
        while time.monotonic() < deadline:
            try:
                if connection.recv(4096) == b'':
                    return True
            except socket.timeout:
                continue
            except OSError:
                return True
        return False

    def test_slow_partial_and_idle_connections(self):
        service = self.start()
        token = service.token('full', GRANTS)
        opened = time.monotonic()
        slow = {}
        slow['nothing sent'] = socket.create_connection(('127.0.0.1', service.port))
        slow['part of a head'] = socket.create_connection(('127.0.0.1', service.port))
        slow['part of a head'].sendall(b'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n')
        slow['head and a short body'] = socket.create_connection(('127.0.0.1', service.port))
        slow['head and a short body'].sendall(('POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer %s\r\n'
                                               'Content-Type: application/json\r\nContent-Length: 1000\r\n\r\n{"jsonrpc"'
                                               % token).encode())
        slow['a byte every 2 s'] = socket.create_connection(('127.0.0.1', service.port))
        drip = b'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Padding: ' + b'a' * 200
        stop = threading.Event()

        def dripper(connection):
            for byte in drip:
                if stop.wait(2):
                    return
                try:
                    connection.sendall(bytes([byte]))
                except OSError:
                    return
        threading.Thread(target=dripper, args=(slow['a byte every 2 s'],), daemon=True).start()
        self.addCleanup(stop.set)
        burst = []
        for _ in range(IDLE_BURST):
            try:
                burst.append(socket.create_connection(('127.0.0.1', service.port), timeout=5))
            except OSError:
                break
        for connection in list(slow.values()) + burst:
            self.addCleanup(connection.close)
        self.assertEqual(len(burst), IDLE_BURST, 'the service accepted the idle burst')
        started = time.monotonic()
        result = {}

        def served():
            try:
                result['tools'] = McpClient(service.port, token).tools()
            except Exception as error:
                result['error'] = error
        worker = threading.Thread(target=served, daemon=True)
        worker.start()
        worker.join(SERVED_S + 25)
        self.assertIn('tools', result, 'an authenticated request was not served beside %d idle connections: %r'
                      % (IDLE_BURST, result.get('error', 'still waiting')))
        self.assertLess(time.monotonic() - started, SERVED_S, 'served within %d s' % SERVED_S)
        deadline = opened + HEAD_BODY_S + 5
        for label, connection in slow.items():
            self.assertTrue(self.closed_by(connection, deadline),
                            '%s: the connection was still open %d s after it opened' % (label, HEAD_BODY_S + 5))
        self.assertIsNone(service.process.poll(), 'the service is still running')


class FragmentedFrames(LinkCase):
    """Criterion 12 (link side), strengthened: a ping between fragments of a text message is answered and the
    message still assembles."""

    def test_link_answers_a_ping_between_fragments(self):
        session = self.session()
        service = self.fake_service()
        link = self.link(service.url, session.path)
        self.connected(service, link)
        answer = service.request('status', {}, fragment=True)
        self.assertTrue(answer and answer.get('ok'), 'a fragmented request with a ping inside is answered: %r' % answer)
        self.assertTrue(wait_until(lambda: MID_PING in service.pongs, 3), 'the ping between fragments got its pong')
        self.assertTrue(link.alive())


class FragmentedFramesService(ServiceCase):
    """Criterion 12 (service side), strengthened: the service assembles a desktop's fragmented response with a ping
    inside, and answers the ping."""

    def test_service_answers_a_ping_between_fragments(self):
        service = self.start()
        desktop = self.desktop(service, service.token('alpha-desktop', desktop='alpha'), fragment=True)
        client = McpClient(service.port, service.token('client', ('read', 'perform'), ['desktop:alpha']))
        self.assertTrue(self.connected(service, client, 'desktop:alpha'), 'a fragmented hello is assembled')
        status, body = client.call('transport', {'target': 'desktop:alpha', 'action': 'pause'})
        self.assertTrue(succeeded(status, body), 'a fragmented response with a ping inside completes the call: %r' % body)
        self.assertTrue(wait_until(lambda: MID_PING in desktop.pongs, 3), 'the ping between fragments got its pong')


class StateModes(ServiceCase):
    """Criterion 5, strengthened: the state directory is 0700 and every file with content in it is 0600, also when
    the directory or its files existed before with looser modes (tightened, or refused with a message naming
    the mode)."""

    def assert_private(self, state, when):
        mode = state.stat().st_mode & 0o777
        self.assertEqual(mode & 0o077, 0, '%s: the state directory is %o' % (when, mode))
        for path in state.rglob('*'):
            if path.is_file() and path.stat().st_size:
                mode = path.stat().st_mode & 0o777
                self.assertEqual(mode & 0o077, 0, '%s: %s is %o' % (when, path.name, mode))

    def test_modes_fresh_and_preexisting(self):
        fresh = self.start()
        fresh.token('client', GRANTS)
        McpClient(fresh.port, fresh.token('compose', ('compose',))).call('create_station', {
            'name': 'Mode fixture', 'sources': [{'source_id': 'library',
                                                 'reference': station_definition()['sources'][0]['reference']}]})
        self.assert_private(fresh.state, 'a new state directory')
        fresh.stop()
        loose = self.dir / 'loose-state'
        loose.mkdir()
        os.chmod(loose, 0o755)
        for path in fresh.state.iterdir():
            if path.is_file():
                shutil.copy(path, loose / path.name)
                os.chmod(loose / path.name, 0o644)
        try:
            service = RunningService(self.dir, (), state=loose)
        except AssertionError as error:
            self.assertRegex(str(error).lower(), r'mode|permission|0700|0600', 'a refusal over loose modes says so')
            return
        self.addCleanup(service.stop)
        result = service.cli('add', 'second', '--grants', 'read', check=False)
        if result.returncode != 0:
            self.assertRegex((result.stdout + result.stderr).lower(), r'mode|permission|0700|0600',
                             'a refusal over loose modes says so')
            return
        McpClient(service.port, service.token('compose2', ('compose',))).call('create_station', {
            'name': 'Mode fixture 2', 'sources': [{'source_id': 'library',
                                                   'reference': station_definition()['sources'][0]['reference']}]})
        self.assert_private(loose, 'a pre-existing 0755 directory with 0644 files')


# ================================================================================================= TLS 2026-12-06
# Source: deployed run 2026-12-06. The released link crashed on its first TLS connection (SSLSocket.dup()) and
# exited; the suite had only run the link against plain HTTP. Recorded in the plan's Acceptance revisions.

PING_BOUND_S = 25         # the plan: the link pings at least every 25 s
IDLE_HOLD_S = 32          # an idle TLS link held this long must see a ping and no reconnect


def tls_material(directory):
    """A private CA and a server certificate for localhost and 127.0.0.1, made with the openssl CLI.
    Returns (ca_path, server SSLContext). Fails with an actionable message when openssl is missing."""
    openssl = shutil.which('openssl')
    if not openssl:
        raise AssertionError('the TLS oracles need `openssl` on PATH (add pkgs.openssl to the package\'s '
                             'nativeCheckInputs and the dev shell)')
    directory = Path(directory) / 'tls'
    directory.mkdir(mode=0o700, exist_ok=True)
    (directory / 'server.ext').write_text(
        'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
        'extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n'
        'subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n')

    def run(*args):
        result = subprocess.run([openssl, *args], cwd=directory, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise AssertionError('openssl %s failed: %s' % (args[0], result.stderr[-800:]))
    run('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'ca.key',
        '-out', 'ca.pem', '-days', '2', '-subj', '/CN=O18M test CA', '-addext', 'basicConstraints=critical,CA:TRUE',
        '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    run('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'server.key',
        '-out', 'server.csr', '-subj', '/CN=localhost')
    run('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-CAcreateserial', '-out',
        'server.pem', '-days', '2', '-extfile', 'server.ext')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / 'server.pem', directory / 'server.key')
    return directory / 'ca.pem', context


def trusting(ca_path):
    """How the link is told to trust a private CA: the standard OpenSSL variable that Python's default context
    reads (and the Nix spelling of it). The deployed service needs none: its certificate is publicly trusted."""
    return {'SSL_CERT_FILE': str(ca_path), 'NIX_SSL_CERT_FILE': str(ca_path)}


class TlsOracle(unittest.TestCase):
    """The TLS material verifies with Python's own default client context, and only with the CA trusted."""

    def test_material_verifies_with_the_ca_and_not_without(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ca, server = tls_material(directory.name)
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(4)
        self.addCleanup(listener.close)

        def accept():
            for _ in range(2):
                try:
                    connection, _ = listener.accept()
                    server.wrap_socket(connection, server_side=True).close()
                except (OSError, ssl.SSLError):
                    pass
        threading.Thread(target=accept, daemon=True).start()
        port = listener.getsockname()[1]
        client = ssl.create_default_context(cafile=str(ca))
        with socket.create_connection(('127.0.0.1', port), timeout=5) as raw:
            client.wrap_socket(raw, server_hostname='localhost').close()
        with self.assertRaises(ssl.SSLCertVerificationError, msg='negative control: the system store does not '
                                                                 'trust the test CA'):
            with socket.create_connection(('127.0.0.1', port), timeout=5) as raw:
                ssl.create_default_context().wrap_socket(raw, server_hostname='localhost')


class LinkTls(LinkCase):
    """Criteria 5, 10 and 12 over TLS: the real link against a TLS fake service whose private CA it is told to trust
    through SSL_CERT_FILE. It connects, answers play/transport/status, keeps an idle link with pings, refuses an
    untrusted certificate (and keeps retrying), and survives any failure in a session by reconnecting."""

    def setUp(self):
        super().setUp()
        self.ca, self.server_tls = tls_material(self.dir)

    def tls_service(self, **kwargs):
        return self.fake_service(tls=self.server_tls, **kwargs)

    def tls_link(self, service, session_path, trust=True):
        return self.link('https://localhost:%d' % service.port, session_path,
                         environment=trusting(self.ca) if trust else None)

    def test_connects_and_answers_over_tls(self):
        session = self.session()
        service = self.tls_service()
        link = self.tls_link(service, session.path)
        self.connected(service, link)
        self.assertEqual(service.tls_failures, [], 'the TLS handshake succeeded')
        answer = service.request('status', {})
        self.assertTrue(answer and answer.get('ok'), 'status over TLS: %r' % answer)
        answer = service.request('transport', {'action': 'pause'})
        self.assertTrue(answer and answer.get('ok'), 'transport over TLS: %r' % answer)
        answer = service.request('play', {'station': station_definition()})
        self.assertTrue(answer and answer.get('ok'), 'play over TLS: %r' % answer)
        acted = set(session.controller.acted())
        self.assertTrue(acted & TRANSPORT_SESSION_ACTIONS and acted & PLAY_SESSION_ACTIONS, acted)
        self.assertTrue(link.alive(), link.output()[-1500:])
        self.assertEqual(listening_sockets(link.process.pid), [], 'no listener over TLS either')

    def test_idle_tls_link_keeps_pinging(self):
        session = self.session()
        service = self.tls_service()
        link = self.tls_link(service, session.path)
        self.connected(service, link)
        connected_at = time.monotonic()
        service.inject(ws_frame(9, b'service-ping', False))
        time.sleep(IDLE_HOLD_S)
        self.assertIn(b'service-ping', service.pongs, 'the link answers the service\'s ping over TLS')
        pings = [t for t in service.pings if t >= connected_at]
        self.assertTrue(pings, 'the link sent no ping in %d s of idle (plan: at least every %d s)'
                        % (IDLE_HOLD_S, PING_BOUND_S))
        self.assertEqual(service.hello_count, 1, 'the idle link was not dropped and reopened')
        self.assertTrue(link.alive())
        answer = service.request('status', {})
        self.assertTrue(answer and answer.get('ok'), 'the held link still answers: %r' % answer)

    def test_untrusted_certificate_is_refused_and_retried(self):
        session = self.session()
        service = self.tls_service()
        link = self.tls_link(service, session.path, trust=False)
        self.assertFalse(service.hello.wait(6), 'the link connected to a certificate it was not told to trust')
        self.assertGreaterEqual(len(service.tls_failures), 2, 'it keeps retrying (first retry within 2 s): %r'
                                % service.tls_failures)
        self.assertTrue(link.alive(), 'an untrusted certificate is not a reason to exit: ' + link.output()[-800:])
        self.assertNotIn(self.token, link.output())

    def usable_after(self, service, link, label, before_hellos):
        """After a hostile event the link answers status again: on the same connection, or after reconnecting."""
        deadline = time.monotonic() + CONNECT_S + 5
        while time.monotonic() < deadline:
            if not link.alive():
                self.fail('%s: the link exited instead of retrying: %s' % (label, link.output()[-1500:]))
            if service.connections and (service.hello_count > before_hellos or time.monotonic() > deadline - CONNECT_S):
                try:
                    answer = service.request('status', {}, timeout=3)
                except (AssertionError, OSError):
                    answer = None
                if answer and answer.get('ok'):
                    return
            time.sleep(.3)
        self.fail('%s: the link was not usable again within %d s: %s' % (label, CONNECT_S + 5, link.output()[-1500:]))

    def test_any_failure_in_a_session_keeps_retrying(self):
        session = self.session()
        service = self.tls_service()
        service.modes = ['garbage status line', 'wrong accept key', 'close after 101']
        link = self.tls_link(service, session.path)
        self.connected(service, link)
        self.assertGreaterEqual(len(service.attempts), 4, 'the three broken handshakes were retried')
        hostile = [
            ('deeply nested JSON', ws_frame(1, b'[' * 200000, False)),
            ('invalid UTF-8 text', ws_frame(1, b'\xff\xfe{"type": "request"}', False)),
            ('reserved opcode', ws_frame(3, b'x', False)),
            ('masked frame from the service', ws_frame(1, b'{"type": "request"}', True)),
            ('oversized length', bytes([0x81, 127]) + (1 << 62).to_bytes(8, 'big')),
            ('request with odd types', ws_frame(1, json.dumps({'type': 'request', 'id': {'a': [1]}, 'op': 7,
                                                               'args': [1, 2]}), False)),
            ('request with a huge id', ws_frame(1, json.dumps({'type': 'request', 'id': 'x' * 500000, 'op': 'status',
                                                               'args': {}}), False)),
            ('JSON null', ws_frame(1, b'null', False)),
            ('a close frame with a bad payload', ws_frame(8, b'\x03', False)),
            ('the connection reset', None),
        ]
        for label, data in hostile:
            before = service.hello_count
            if data is None:
                service.drop()
            else:
                try:
                    service.inject(data)
                except (OSError, IndexError):
                    pass
            time.sleep(1)
            self.usable_after(service, link, label, before)
        self.assertTrue(link.alive())


# ================================================================================================= PRODUCT: packaging and documents

class Documentation(unittest.TestCase):
    """Criterion 15, and the separate nix output the plan names."""

    def test_flake_has_the_service_output(self):
        self.assertTrue('listening-mcp' in (ROOT / 'flake.nix').read_text(), 'flake.nix exposes a listening-mcp output')

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertTrue(re.search(r'\bMCP\b', text), 'README describes the MCP service')
        self.assertTrue('bridge' in text, 'README explains the Claude Desktop bridge')
        self.assertTrue(re.search(r'(?i)desktop (link|token)', text), 'README explains the desktop link and its token')

    def test_changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        head = text.split('## [2.9.2]')[0]
        self.assertTrue(re.search(r'\bMCP\b', head), 'CHANGELOG [Unreleased] (or a release after 2.9.2) names the MCP service')

    def test_programme_note(self):
        text = (ROOT / 'docs/plans/listening-room-programme.md').read_text()
        p4 = text.split('### P4: MCP', 1)[-1]
        self.assertTrue('O18M' in p4, 'the programme\'s P4 notes that O18M shipped its first half')

    def test_plan_names_the_oracle_interface(self):
        text = PLAN.read_text()
        for word in ('mcp_service.py serve', 'desktop_link.py', GRANT_META, '/desktop/link'):
            self.assertIn(word, text, 'the plan states ' + word)


if __name__ == '__main__':
    unittest.main()
