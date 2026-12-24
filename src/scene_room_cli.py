"""Private shared visual history commands for pixel-scene.py."""
import argparse
import json
import os
from pathlib import Path
import sqlite3

from PIL import Image

from pixel_catalogue import _unique
from scene_room import Room, Client


def _grant(path):
    if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
            or path.stat().st_uid != os.getuid()):
        raise ValueError('Choose a private grant file')
    with path.open('rb') as stream:
        raw = stream.read(65)
    if len(raw) != 64 or not all(c in b'0123456789abcdef' for c in raw):
        raise ValueError('Malformed grant file')
    return raw.decode('ascii')


def _run(args):
    if args.action == 'sample':
        client = Client.load(args.cache, args.pack)
        data, pixels = client.sample(args.utc_ms)
        if args.png:
            with args.png.open('xb') as stream:
                Image.frombytes('RGBA', client.size, pixels).save(stream, 'PNG')
        return data
    if args.action == 'init':
        room = Room.create(args.db, args.pack, args.origin_ms)
        return room.identity
    room = Room(args.db, args.pack)
    if args.action == 'grant':
        with open(args.grant, 'xb', opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(room.issue(args.branch, args.ttl_ms).encode())
        return dict(branch=args.branch, ttl_ms=args.ttl_ms)
    if args.action == 'revoke':
        room.revoke(args.branch, _grant(args.grant))
        return dict(branch=args.branch, revoked=True)
    if args.action == 'sync':
        revision = room.sync(args.branch, args.cache).revision
    else:
        with args.change.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError('Change exceeds 4096 bytes')
        change = json.loads(raw, object_pairs_hook=_unique)
        revision = room.append(args.branch, _grant(args.grant), args.expected, args.key, change, args.replace)
    return dict(branch=args.branch, revision=revision)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, prog='pixel-scene.py room', allow_abbrev=False)
    actions = cli.add_subparsers(dest='action', required=True)
    for name in ('init', 'grant', 'append', 'sync', 'sample', 'revoke'):
        cmd = actions.add_parser(name, allow_abbrev=False)
        cmd.add_argument('cache' if name == 'sample' else 'db', type=Path)
        cmd.add_argument('pack', type=Path)
        if name not in ('init', 'sample'):
            cmd.add_argument('branch')
        if name in ('append', 'grant', 'revoke'):
            cmd.add_argument('grant', type=Path)
        if name == 'init':
            cmd.add_argument('--origin-ms', type=int, required=True)
        if name == 'grant':
            cmd.add_argument('--ttl-ms', type=int, required=True)
        if name == 'append':
            cmd.add_argument('change', type=Path)
            cmd.add_argument('--expected', type=int, required=True)
            cmd.add_argument('--key', required=True)
            cmd.add_argument('--replace', type=int)
        if name == 'sync':
            cmd.add_argument('cache', type=Path)
        if name == 'sample':
            cmd.add_argument('--utc-ms', type=int, required=True)
            cmd.add_argument('--png', type=Path)
    try:
        print(json.dumps(_run(cli.parse_args(argv)), sort_keys=True))
    except (ValueError, KeyError, OSError, sqlite3.Error, RecursionError, TypeError) as error:
        cli.error(str(error))


if __name__ == '__main__':
    main()
