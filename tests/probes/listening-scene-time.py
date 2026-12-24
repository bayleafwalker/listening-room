"""Exercise both authored histories through the native editor with an isolated fake backend.

    scripts/listening-dev.sh probe OUT listening-scene-time
"""
import os
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-scene-time')


def expect(description, ready):
    deadline = time.monotonic() + 8
    while not ready() and time.monotonic() < deadline:
        env.pump(.06)
    assert ready(), description
    print('PASS', description)


with env:
    env.start_station_room()
    window = env.launch(page='rooms')
    mark = len(env.log)
    window.open_scene_editor()
    ed = window.scene_editor
    expect('First painting loads', lambda: ed.doc and ed.canvas.texture and not ed.busy)
    from gi.repository import Gdk
    import pixel_documents
    import pixel_scene

    def pixels():
        dl = Gdk.TextureDownloader.new(ed.canvas.texture)
        dl.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = dl.download_bytes()
        assert stride == ed.engine.width * 4
        return data.get_data()

    def matches(description, ms, branch, *, edited=False, hidden=(), **axes):
        scene = ed.engine
        if edited:
            spec = pixel_documents.compile_spec(ed.doc.source)
            scene = pixel_scene.Scene(spec, scene.indices, scene.palette, previous=scene)
        tick = ms * scene.fps // 1000
        frame_ms = (tick*1000 + scene.fps - 1) // scene.fps
        reference = scene.rgba_at(frame_ms, branch=branch, hidden=hidden, **axes)
        expect(description, lambda: ed.preview.tick == tick and ed.world.track.get_value() == tick
               and pixels() == reference)
        assert not ed.problem_text, ed.problem_text
        return reference

    def explore(key, ms, first, second, field, layer):
        assert ed.directory.name == key and ed.engine.world
        ctl = ed.world
        assert not ctl.active and ctl.modes.get_visible() and ed.ruler.get_visible()
        ed.guides.set_active(False)
        ctl.mode.set_active(True)
        expect('World transport opens', ctl.panel.get_mapped)
        assert not ed.ruler.get_visible() and ctl.options() == {'branch': first}
        ctl.jump.popup()
        env.pump(.25)
        marker = next(t for t in ctl.markers if t and t != ms)
        assert not ctl.markers[marker].get_child().get_layout().is_ellipsized()
        ctl.markers[marker].emit('clicked')
        matches('Jump to an authored marker', marker, first)
        assert not ed.preview.playing and ed.length.get_text() == '/ 16:00.00'
        # Consecutive seeks must not allow a late texture to overwrite the last.
        for t in (75000, 640000, 24000, ms):
            ctl.track.set_value(t * ed.engine.fps // 1000)
        frame = matches(key + ' / ' + first, ms, first)
        env.shot(ed, key + '-' + first)
        ctl.history.set_selected(ctl.keys.index(second))
        alternate = matches(key + ' / ' + second, ms, second)
        assert frame != alternate and not ed.doc.dirty
        env.shot(ed, key + '-' + second)

        axes = {}
        for name, scale in ctl.fields.items():
            axes[name] = 0 if scale.get_value() > 50 else 1
            scale.set_value(axes[name] * 100)
            matches('Apply ' + name + ' independently', ms, second, **axes)
        ctl.fields['season'].set_value(round(100 * ed.engine.world.axes['season']))
        del axes['season']
        matches('Release one override', ms, second, **axes)
        assert ctl.options() == dict(axes, branch=second)
        ctl.reset.emit('clicked')
        matches('Restore authored values', ms, second)
        assert not ctl.reset.get_sensitive() and not ed.doc.dirty
        ed.mask.set_active(True)
        expect('Mask remains available', lambda: ed.canvas.mask_texture is not None)
        ed.visibility[layer].emit('clicked')
        muted = matches('Hide one layer', ms, second, hidden=[layer])
        assert muted != alternate
        ed.visibility[layer].emit('clicked')
        # The beacon is fully lit at the crossing. Inspect the dim part of
        # its cycle so changing the strength has a visible effect.
        ms += 3000
        ctl.track.set_value(ms * ed.engine.fps // 1000)
        alternate = matches('Seek before editing', ms, second)
        ed.inspector.fields[field].set_value(10)
        edited = matches('Edit on the alternate branch', ms, second, edited=True)
        assert edited != alternate and ed.doc.dirty
        ed.original.set_active(True)
        matches('Compare at the same instant', ms, second)
        assert ed.canvas.mask_texture is None
        ed.original.set_active(False)
        matches('Restore the live edit', ms, second, edited=True)
        ed.mask.set_active(False)
        ed.undo_button.emit('clicked')
        matches('Undo without moving time', ms, second)
        assert not ed.doc.dirty
        authored = (ed.directory / 'world.json').read_bytes()
        ctl.fields['weather'].set_value(axes['weather'] * 100)
        matches('Override before saving', ms, second, weather=axes['weather'])
        ed.save_button.emit('clicked')
        env.pump(.25)
        ed.save_entry.set_text(key + ' study')
        dialog = ed.get_visible_dialog()
        dialog.emit('response', 'save')
        dialog.force_close()
        expect('Save a personal study', lambda: not ed.busy and ed.directory.name != key)
        assert (ed.directory / 'world.json').read_bytes() == authored
        assert ctl.active and ctl.options() == dict(branch=second, weather=axes['weather'])
        ctl.reset.emit('clicked')
        matches('Keep the same time and branch after saving', ms, second)
        ctl.track.set_value(ctl.track.get_adjustment().get_upper())
        ed.step_next.emit('clicked')
        matches('Step through the history seam', 0, second)
        ed.play_button.emit('clicked')
        expect('Private world clock runs', lambda: ed.preview.tick > 0)
        ed.play_button.emit('clicked')
        tick = ed.preview.tick % ed.engine.frames
        ctl.loop.set_active(True)
        expect('Return to the matching short frame', lambda: ed.ruler.get_mapped()
               and ed.ruler.tick == tick and pixels() == ed.engine.rgba(tick))

    explore('talvisatama', 138000, 'crossing', 'cancelled', 'strength', 'water')
    ed.choose.popup()
    env.pump(.25)
    ed.choices['kipinakoski'].emit('clicked')
    expect('Open the falls', lambda: not ed.busy and ed.directory.name == 'kipinakoski' and ed.canvas.texture)
    explore('kipinakoski', 690000, 'tended', 'unattended', 'opacity', 'main-fall')
    ed.close()
    assert ed.closed and not ed.preview.playing
    assert not env.commands(mark), env.commands(mark)
    print('PASS No playback command during either editing session')
    window.close()
