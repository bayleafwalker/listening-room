"""What the MCP service, its stdio bridge and the desktop link share.

* RFC 6455 framing for the desktop link (text, ping/pong and close frames; fragments are joined).
* The client-side rules for reaching the service: TLS unless the host is loopback, and a token file that only
  its owner can read. Both fail at once with a message that says why, and never print the token.
* The link's closed vocabulary: the only ops a desktop answers, and the transport actions it accepts.
"""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import stat
import urllib.parse

PROTOCOL = 1
WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
MAX_FRAME = 1024 * 1024
LINK_OPS = ('play', 'transport', 'status', 'history', 'taste', 'history.correct', 'taste.correct')
TRANSPORT_ACTIONS = ('pause', 'resume', 'next', 'stop')
PING_SECONDS = 20       # each side pings at least every 25 s
SILENCE_SECONDS = 60    # no frame (a pong included) for this long: the link is gone
TEXT, CLOSE, PING, PONG = 1, 8, 9, 10


class ConfigError(SystemExit):
    """A client configuration the bridge or the link refuses before it connects (exit status 2)."""

    def __init__(self, message):
        super().__init__(2)
        self.message = message

    def __str__(self):
        return self.message


class ProtocolError(ValueError):
    pass


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def frame(opcode, payload, mask):
    """One final frame. Clients mask (RFC 6455 section 5.3), servers do not."""
    if isinstance(payload, str):
        payload = payload.encode()
    length = len(payload)
    bit = 0x80 if mask else 0
    head = bytes([0x80 | opcode])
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


def text(message, mask):
    return frame(TEXT, json.dumps(message, ensure_ascii=False, allow_nan=False), mask)


def _exact(stream, count):
    data = stream.read(count)
    if data is None or len(data) < count:
        raise EOFError('the connection closed')
    return data


def read_frame(stream, expect_masked, assembled=0):
    """(opcode, final, payload) of one frame. `assembled` is the size of the message fragments read so far."""
    b0, b1 = _exact(stream, 2)
    opcode, final, masked, length = b0 & 0x0F, bool(b0 & 0x80), bool(b1 & 0x80), b1 & 0x7F
    if masked != expect_masked or b0 & 0x70:
        raise ProtocolError('a frame with the wrong mask or reserved bits')
    if length == 126:
        length = int.from_bytes(_exact(stream, 2), 'big')
    elif length == 127:
        length = int.from_bytes(_exact(stream, 8), 'big')
    control = opcode >= 8
    if (control and (length > 125 or not final)) or (not control and length + assembled > MAX_FRAME):
        raise ProtocolError('a frame that is too large')
    key = _exact(stream, 4) if masked else None
    data = _exact(stream, length)
    if key:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return opcode, final, data


class Assembler:
    """Joins continuation fragments into messages. A control frame between fragments (RFC 6455 section 5.4) does
    not disturb the message being assembled."""

    def __init__(self):
        self.payload, self.first = b'', None

    def add(self, opcode, final, data):
        """The finished (opcode, payload) of a data frame, or None while fragments are still expected."""
        if (self.first is None) == (opcode == 0):
            raise ProtocolError('a continuation frame out of order')
        self.first = opcode if self.first is None else self.first
        self.payload += data
        if not final:
            return None
        message, self.payload, self.first = (self.first, self.payload), b'', None
        return message


def read_message(stream, expect_masked, on_ping):
    """(opcode, payload) of the next text or binary message, or (CLOSE, payload). Continuation fragments are joined;
    a ping between them is answered with `on_ping(payload)` and a pong is skipped, without losing the fragments read
    so far. `expect_masked` is True on the server (clients must mask) and False on the client."""
    assembler = Assembler()
    while True:
        opcode, final, data = read_frame(stream, expect_masked, len(assembler.payload))
        if opcode == CLOSE:
            return CLOSE, data
        if opcode == PING:
            on_ping(data)
        elif opcode < 8 and (message := assembler.add(opcode, final, data)):
            return message


def read_head(stream, limit=64):
    """The start line and lower-cased headers of an HTTP head (the upgrade answer)."""
    lines = []
    while True:
        line = stream.readline(8193)
        if not line:
            raise EOFError('the connection closed before the HTTP head ended')
        if line in (b'\r\n', b'\n'):
            break
        lines.append(line.decode('latin-1').rstrip('\r\n'))
        if len(lines) > limit:
            raise ProtocolError('an HTTP head that is too long')
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(':')
        headers[name.strip().lower()] = value.strip()
    return (lines[0] if lines else ''), headers


# ---------------------------------------------------------------------------------------------- client configuration

def loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address((host or '').strip('[]')).is_loopback
    except ValueError:
        return False


def service_url(value):
    """The service base URL as urlsplit parts. https (or wss) is required; http only for a loopback host."""
    try:
        parts = urllib.parse.urlsplit(value or '')
        parts.port
    except ValueError:
        raise ConfigError('--service %r is not a valid URL' % value) from None
    if parts.scheme not in ('https', 'wss', 'http', 'ws') or not parts.hostname or parts.username or parts.password:
        raise ConfigError('--service must be an https:// URL without credentials')
    if parts.scheme in ('http', 'ws') and not loopback(parts.hostname):
        raise ConfigError('refusing %s://%s: the token only travels over TLS (https or wss) unless the host is '
                          'loopback' % (parts.scheme, parts.hostname))
    return parts


def read_token(path):
    """The token in a file that only its owner can read (mode 0600 or stricter)."""
    path = Path(path)
    try:
        mode = path.stat().st_mode
    except OSError as error:
        raise ConfigError('cannot read the token file %s: %s' % (path, error.strerror)) from None
    if not stat.S_ISREG(mode):
        raise ConfigError('the token file %s is not a regular file' % path)
    if mode & 0o077:
        raise ConfigError('refusing the token file %s: its mode %04o lets group or others read it; '
                          'run chmod 0600 on it' % (path, stat.S_IMODE(mode)))
    token = path.read_text().strip()
    if not token or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in token):
        raise ConfigError('the token file %s does not hold one token' % path)
    return token
