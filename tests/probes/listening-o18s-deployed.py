#!/usr/bin/env python3
"""O18S deployed check: station streams on appservice, run from a LAN host and again from a WireGuard peer.

Owned by the O18S acceptance author (docs/plans/listening-room-stations.md, criterion 19). It reuses the oracle
suites' readers, starts one saved library station headless on the service, listens to it and stops it again. It
starts no sound on any desktop. Tokens come from 0600 files that the deployer issued with `kubectl exec ...
listening-mcp token add`:

  --client-token-file    a client token with read and perform and the target station:<--station>
  --listener-token-file  a listener token (`token add NAME --listener`)
  --revoked-token-file   a listener token revoked before the run

--station is the id of a saved station with at least one library source (create_station, or list_stations).

Prints PASS/FAIL/INFO lines and writes o18s-deployed-acceptance.json into --output. Not a unittest suite and not part
of the GUI acceptance manifest; the integration owner runs it and records the result in the closeout. With real music
the probe cannot tell speech from song or a quiet passage from a gap, so those are INFO lines, not checks.

By hand, recorded in the closeout (criterion 19):
  * On the desktop, press "Continue on phone", scan the QR code with a phone on the LAN or WireGuard, and hear the
    same track at the place the desktop had reached, in a player app and in the browser, in both variants.
  * While a phone plays, `token revoke` its token: the phone's stream ends within 5 s.
  * `curl` the stream from outside the LAN through the public tunnel name, if one exists for another service: refused.
"""
import argparse
import http.client
import ipaddress
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_listening_o18m_oracles as o18m   # noqa: E402  (helpers only; the suites do not run)
import test_listening_o18s_oracles as o18s   # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'check': name, 'pass': bool(ok), 'detail': str(detail)[:500]})
    print('%s %s%s' % ('PASS' if ok else 'FAIL', name, (' (%s)' % detail) if detail and not ok else ''), flush=True)


def info(text):
    print('INFO ' + text, flush=True)


def read_token(path):
    path = Path(path)
    if path.stat().st_mode & 0o077:
        raise SystemExit('%s must be mode 0600' % path)
    return path.read_text().strip()


class Remote:
    def __init__(self, base):
        parts = urllib.parse.urlsplit(base)
        if parts.scheme != 'https':
            raise SystemExit('--service must be https://')
        self.host, self.port = parts.hostname, parts.port or 443
        self.context = ssl.create_default_context()

    def connection(self, timeout=20):
        return http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=timeout)

    def mcp(self, token):
        counter = [0]

        def call(name, arguments):
            counter[0] += 1
            connection = self.connection()
            try:
                connection.request('POST', '/mcp', json.dumps({'jsonrpc': '2.0', 'id': counter[0], 'method': 'tools/call',
                                                               'params': {'name': name, 'arguments': arguments}}).encode(),
                                   {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                                    'MCP-Protocol-Version': '2025-06-18', 'Authorization': 'Bearer ' + token})
                response = connection.getresponse()
                headers = {k.lower(): v for k, v in response.getheaders()}
                return response.status, o18m.parse_body(headers, response.read())
            finally:
                connection.close()
        return call


class Listener:
    """A player over TLS: one GET, then it reads and notes when bytes arrive."""

    def __init__(self, remote, path, token=None, headers=None):
        send = {'User-Agent': 'VLC/3.0.20 LibVLC/3.0.20', 'Accept': '*/*'}
        if token:
            send['Authorization'] = 'Bearer ' + token
        send.update(headers or {})
        self.chunks, self.ended, self.stopped = [], None, False
        self.connection = remote.connection(timeout=15)
        self.connection.request('GET', path, headers=send)
        self.response = self.connection.getresponse()
        self.status = self.response.status
        self.headers = {k.lower(): v for k, v in self.response.getheaders()}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while not self.stopped:
                data = self.response.read1(8192)
                if not data:
                    break
                self.chunks.append((time.monotonic(), data))
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            pass
        if not self.stopped:
            self.ended = time.monotonic()

    def data(self):
        return b''.join(chunk for _, chunk in list(self.chunks))

    def longest_wait(self):
        times = [at for at, _ in list(self.chunks)] + [self.ended or time.monotonic()]
        return max((b - a for a, b in zip(times, times[1:])), default=999)

    def stop(self):
        self.stopped = True
        for closing in (self.response.close, self.connection.close):
            try:
                closing()
            except (OSError, AttributeError):
                pass


def refused(remote, path, token=None, headers=None, seconds=2):
    listener = Listener(remote, path, token, headers)
    o18m.wait_until(lambda: listener.ended is not None, seconds)
    listener.stop()
    return listener.status, o18s.no_audio(listener.status, listener.headers, listener.data())


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--service', required=True, help='https://<LAN name>')
    parser.add_argument('--station', required=True, help='the id of a saved station with a library source')
    parser.add_argument('--client-token-file', required=True)
    parser.add_argument('--listener-token-file', required=True)
    parser.add_argument('--revoked-token-file', required=True)
    parser.add_argument('--listen', type=int, default=90, help='seconds of both variants to capture and read')
    parser.add_argument('--hold', type=int, default=1800, help='seconds to hold one stream through the Gateway (plan: 30 minutes)')
    parser.add_argument('--leave-running', action='store_true', help='do not stop the station at the end')
    parser.add_argument('--output', default='.')
    args = parser.parse_args()
    remote = Remote(args.service)
    client, listener_token = read_token(args.client_token_file), read_token(args.listener_token_file)
    revoked = read_token(args.revoked_token_file)
    call = remote.mcp(client)
    target = 'station:' + args.station
    paths = {name: '/stream/%s/%s.mp3' % (args.station, name) for name in ('full', 'music')}

    status, body = call('play', {'target': target, 'station_id': args.station})
    value = o18m.tool_value(body) if o18m.succeeded(status, body) else None
    check('S0 play on the station target starts it headless and names both stream paths',
          isinstance(value, dict) and value.get('streams') == paths, o18m.refusal_text(status, body) or body)
    if isinstance(value, dict) and value.get('skipped'):
        info('skipped sources: %s' % json.dumps(value['skipped'])[:400])

    for label, token, query in (('no credential', None, ''), ('an unknown token', 'A' * 43, ''), ('a revoked listener token', revoked, ''),
                                ('a revoked listener token in the URL', None, '?token=' + revoked),
                                ('the client token', client, ''), ('the client token in the URL', None, '?token=' + client)):
        status, silent = refused(remote, paths['full'] + query, token)
        check('S1 %s is refused with 401 and no audio' % label, status == 401 and silent, 'HTTP %s, no audio: %s' % (status, silent))
    status, silent = refused(remote, paths['full'], listener_token, {'Cf-Connecting-Ip': '203.0.113.9'})
    check('S2 a stream request with a Cloudflare header is refused', status == 403 and silent, 'HTTP %s' % status)

    full = Listener(remote, paths['full'], listener_token)
    music = Listener(remote, paths['music'] + '?token=' + listener_token)
    check('S3 a listener token plays both variants, from the header and from the URL',
          (full.status, music.status) == (200, 200) and full.headers.get('content-type', '').startswith('audio/mpeg'),
          'HTTP %s and %s, %s' % (full.status, music.status, full.headers.get('content-type')))
    began = time.monotonic()
    time.sleep(args.listen)
    full.stop(), music.stop()
    for name, listener in (('full', full), ('music', music)):
        frames = o18s.parse_mp3(listener.data())
        one = len(frames['formats']) == 1 and len(frames['bitrates']) == 1
        version, rate, channels = next(iter(frames['formats'])) if frames['formats'] else (None, None, None)
        bitrate = next(iter(frames['bitrates']), 0)
        check('S4 %s: MPEG-1 Layer III, 44.1 or 48 kHz, two channels, one bit rate from 128 to 320 kbit/s, frames contiguous' % name,
              one and version == 3 and rate in (44100, 48000) and channels == 2 and 128 <= bitrate <= 320
              and frames['breaks'] == 0 and frames['first'] is not None and frames['first'] <= o18s.FIRST_FRAME,
              'formats %s, bit rates %s, %d breaks, first frame at %s' % (sorted(frames['formats']), sorted(frames['bitrates']),
                                                                           frames['breaks'], frames['first']))
        first = listener.chunks[0][0] if listener.chunks else began
        got = sum(len(c) for at, c in listener.chunks if at <= first + 20) * 8 / (bitrate * 1000) if bitrate else 0
        check('S5 %s: audio arrives in real time (16 to 26 s in the first 20 s) and never stalls for 3 s' % name,
              16 <= got <= 26 and listener.ended is None and listener.longest_wait() <= o18s.STALL_S,
              '%.1f s in 20 s, longest wait %.1f s, ended: %s' % (got, listener.longest_wait(), listener.ended is not None))
        if shutil.which('ffmpeg'):
            pcm, code = o18s.decode(listener.data())
            check('S6 %s: the capture decodes' % name, code == 0 and len(pcm) / o18s.AR >= .95 * frames['seconds'] > 0, 'ffmpeg exit %s' % code)
            info('%s: longest passage below -50 dBFS %.1f s (real music: not judged)' % (name, o18s.longest_silence(pcm)))
        else:
            info('ffmpeg is not on PATH: the %s capture was not decoded' % name)

    held = Listener(remote, paths['music'], listener_token)
    time.sleep(args.hold)
    frames = o18s.parse_mp3(held.data())
    check('S7 the Gateway carries one stream for %d s without a break or a 3 s stall' % args.hold,
          held.status == 200 and held.ended is None and held.longest_wait() <= o18s.STALL_S and frames['breaks'] == 0
          and frames['seconds'] >= args.hold - 10,
          'ended: %s, longest wait %.1f s, %d breaks, %.0f s of audio' % (held.ended is not None, held.longest_wait(),
                                                                          frames['breaks'], frames['seconds']))
    status, body = call('session_status', {'target': target})
    info('session_status: %s' % json.dumps(o18m.tool_value(body))[:400])

    if not args.leave_running:
        status, body = call('transport', {'target': target, 'action': 'stop'})
        ended = o18m.wait_until(lambda: held.ended is not None, o18s.END_S + 1)
        check('S8 stop ends the open stream within 5 s, and the stream then answers 404',
              o18m.succeeded(status, body) and bool(ended) and refused(remote, paths['full'], listener_token)[0] == 404, body)
    held.stop()

    try:
        answer = subprocess.run(['dig', '+short', '@1.1.1.1', remote.host], capture_output=True, text=True, timeout=15)
        public = [line for line in answer.stdout.split() if line and line[0].isdigit()]
        check('S9 the name has no public address in public DNS', not [ip for ip in public if not ipaddress.ip_address(ip).is_private], public)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        check('S9 the name has no public address in public DNS', False, 'dig unavailable: %r' % error)

    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'o18s-deployed-acceptance.json').write_text(json.dumps(RESULTS, indent=1))
    failed = [r['check'] for r in RESULTS if not r['pass']]
    print('o18s deployed: %d passed, %d failed' % (len(RESULTS) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
