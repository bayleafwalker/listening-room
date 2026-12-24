"""Select, pause and save Talvisatama in the GTK window with a fake playback backend.

    scripts/listening-dev.sh probe OUT listening-pixel-scene
"""
import os
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-pixel-scene')


def expect(description, ready):
    deadline = time.monotonic() + 6
    while not ready() and time.monotonic() < deadline:
        env.pump(.08)
    assert ready(), description
    print('PASS', description)


with env:
    from next_pixel_scene import PixelLoop

    env.start_station_room()
    window = env.launch(width=1376, height=820, page=None)
    window.show_now()
    scene = window.scene

    def moving():
        return (scene.playing_motion and isinstance(scene.loop, PixelLoop) and scene.loop.texture is not None
                and scene.picture.paintable is scene.loop)

    def still():
        return scene.loop is None and scene.still is not None and scene.picture.paintable is scene.still

    calls = len(env.backend.calls)
    mark = len(env.log)
    window.mix_button.emit('clicked')
    row = window.mix.rows['picture']
    expect('Mix opens the Scene row', row.change.get_mapped)
    row.change.popup()
    expect('Talvisatama is available', lambda: any(b.is_sensitive() for b in env.buttons(row.choices, 'Talvisatama')))
    assert not env.commands(mark), 'Browsing the scene grid sent a command'
    env.press(row.choices, 'Talvisatama')
    expect('Now shows the live paintable', moving)
    assert env.commands(mark) == [('layer', {'layer': 'picture', 'action': 'select', 'preset_id': 'pixel-talvisatama'})]
    first = scene.loop.get_timestamp()
    expect('The scene advances', lambda: scene.loop.get_timestamp() != first)
    expect('Mix names the selected scene', lambda: 'Talvisatama' in row.subtitle.get_text())
    print('Mix:', env.shot(window, 'talvisatama-mix'))

    row.moving.set_active(False)
    expect('Moving picture off uses the plate', still)
    row.moving.set_active(True)
    expect('Moving picture on resumes the live scene', moving)

    row.close.emit('clicked')
    expect('Closing stops the loop', lambda: still() and row.current_scene is None)
    row.change.popup()
    expect('The closed scene can be selected again', lambda: bool(env.buttons(row.choices, 'Talvisatama')))
    env.press(row.choices, 'Talvisatama')
    expect('Reopening the same scene restores motion', moving)

    window.mix.save_button.emit('clicked')
    expect('Save as my room opens', lambda: window.get_visible_dialog() is not None)
    dialog = window.get_visible_dialog()
    window.save_entry.set_text('Talvisatama')
    dialog.emit('response', 'save')
    dialog.force_close()
    expect('The saved room retains the scene', lambda: any(
        room['name'] == 'Talvisatama' and room['picture'].get('preset_id') == 'pixel-talvisatama'
        for room in env.controller.variants()))
    window.sheet.set_open(False)
    window.open_preferences(page='scene')
    env.pump(.6)
    window.preferences.reduced_switch.set_active(True)
    expect('Reduced motion uses the plate', still)
    window.preferences.reduced_switch.set_active(False)
    expect('Disabling reduced motion restores the live scene', moving)
    window.preferences.force_close()

    expect('Now displays the saved room', lambda: window.room_name.get_text() == 'Talvisatama'
           and not window.action_toasts and window.get_visible_dialog() is None)
    window.kick_idle()
    print('Now:', env.shot(window, 'talvisatama-now'))
    audio = [call for call in env.backend.calls[calls:]
             if call[0] in ('start_music', 'music', 'start_atmosphere', 'atmosphere')]
    assert not audio and env.backend.state['music']['status'] == 'Playing', audio
    print('PASS Music continued without any audio commands')
    window.close()
    env.pump(.4)
