"""Open all nine generated candidates and their real correction records in GTK.

    LR_T07_RUN=/absolute/path/to/run scripts/listening-dev.sh probe OUT listening-t07-comparison
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
root = Path(os.environ['LR_T07_RUN']).resolve()
rows = json.loads((root / 'comparison.json').read_text())['runs']
env = o6_env.Env(__doc__, '/tmp/listening-t07')


def expect(description, ready):
    deadline = time.monotonic() + 40
    while not ready() and time.monotonic() < deadline:
        env.pump(.06)
    assert ready(), description
    print('PASS', description, flush=True)


with env:
    env.start_station_room()
    window = env.launch(page='rooms')
    mark = len(env.log)
    window.open_scene_editor()
    ed = window.scene_editor
    expect('Editor launches', lambda: ed.doc and ed.canvas.texture and not ed.busy)
    from gi.repository import Gdk

    def displayed():
        if not ed.canvas.texture:
            return ''
        reader = Gdk.TextureDownloader.new(ed.canvas.texture)
        reader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        return sha256(reader.download_bytes()[0].get_data()).hexdigest()

    assert len(rows) == 9
    for row in rows:
        key = row['scene']+'-'+row['method']
        path = root / key
        final = path / 'final' / key
        ed.open_directory(final)
        expect(key + ' opens', lambda: ed.directory == final and not ed.busy and ed.canvas.texture)
        ed.play(False)
        ed.studio.buttons['history'].set_active(True)
        record = json.loads((path / 'review.json').read_text())
        for branch in ('active', 'quiet'):
            proof = next(p for p in record['proofs'] if p['request'] == dict(elapsed_ms=7000, branch=branch))
            ed.world.history.set_selected(ed.world.keys.index(branch))
            ed.world.jump_to(7000)
            expect(key + ' ' + branch, lambda: displayed() == proof['final']['rgba_sha256'])
            if branch == 'active' and row['method'] == 'direct':
                env.shot(ed, key)
        old = getattr(ed.review, 'replay', None)
        ed.review.open(path / 'review.json')
        expect(key + ' replay', lambda: not ed.busy and getattr(ed.review, 'replay', None) not in (old, None)
               and not ed.review.replay.busy)
        replay = ed.review.replay
        assert not replay.error and replay.changed == max(p['changed_pixels'] for p in record['proofs'])
        if row['retained']:
            env.shot(replay, key+'-repair')
            replay.step.set_value(0)
            expect(key + ' original revision', lambda: not replay.busy and not replay.error and replay.changed == 0)
        replay.close()
        env.pump(.1)
    ed.close()
    assert ed.closed and not env.commands(mark)
    print('PASS No playback command during the comparison')
    window.close()
