"""Compare a native GTK explanation with a disconnected room checkpoint.

    scripts/listening-dev.sh probe OUT listening-registered-room
"""
import os
from pathlib import Path
import tempfile
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-registered-room')


def expect(description, ready):
    deadline = time.monotonic() + 12
    while not ready() and time.monotonic() < deadline:
        env.pump(.06)
    assert ready(), description
    print('PASS', description)


with env, tempfile.TemporaryDirectory() as work:
    from gi.repository import Gdk
    import pixel_catalogue
    import scene_artwork
    from scene_room import Room, Client

    env.start_station_room()
    window = env.launch(page='rooms')
    mark = len(env.log)
    window.open_scene_editor()
    ed = window.scene_editor
    expect('First painting loads', lambda: ed.doc and ed.canvas.texture and not ed.busy)

    def matches(rgba):
        if not ed.canvas.texture:
            return False
        dl = Gdk.TextureDownloader.new(ed.canvas.texture)
        dl.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = dl.download_bytes()
        return stride == ed.engine.width*4 and data.get_data() == rgba

    def inspect(name, branch, when, point, signal):
        folder = Path(work) / name
        folder.mkdir()
        variant = scene_artwork.build(pixel_catalogue.ROOT / name, folder / 'variant')
        room = Room.create(folder / 'room.db', variant, 500)
        if signal == 'season':
            grant = room.issue(branch, 60000)
            room.append(branch, grant, 0, 'freeze',
                        dict(op='sample', axis='season', at_ms=0, until_ms=200000, value=0))
            room.revoke(branch, grant)
        cache = folder / 'cache'
        room.sync(branch, cache)
        _, rgba = Client.load(cache, variant).sample(when+500)
        ed.open_directory(variant)
        expect('Open registered '+name, lambda: ed.directory == variant and not ed.busy)
        ed.play(False)
        ed.world.mode.set_active(True)
        ed.world.history.set_selected(ed.world.keys.index(branch))
        if signal == 'season':
            ed.world.fields[signal].set_value(0)
        ed.world.track.set_value(when * ed.engine.fps // 1000)
        expect('Editor matches offline client for '+name, lambda: matches(rgba))
        ed.studio.buttons['trace'].set_active(True)
        ed.studio.pick(point)
        trace = ed.studio.trace
        expect('Explain the registered surface', lambda: trace.report and any(
            s['kind'] == 'artwork' and s['status'] == 'active' for s in trace.report['steps']))
        target = ('defaults', None) if signal == 'season' else ('signal', signal)
        assert target in trace.links
        env.shot(ed, name+'-registered')
        trace.links[target].emit('clicked')
        expect('Open the driving control', lambda: ed.studio.history.selection == target)
        assert not ed.doc.dirty

    inspect('talvisatama', 'crossing', 138000, (471, 545), 'season')
    inspect('kipinakoski', 'unattended', 690000, (1276, 561), 'cold')
    ed.close()
    assert not env.commands(mark), env.commands(mark)
    print('PASS No playback command during either inspection')
    window.close()
