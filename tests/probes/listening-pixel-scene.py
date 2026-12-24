"""Switch between pixel paintings in one GTK window with a fake playback backend.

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
    from next_widgets import accent_css

    env.start_station_room()
    window = env.launch(width=1376, height=820, page=None)
    window.show_now()
    scene = window.scene

    def moving():
        return (scene.playing_motion and isinstance(scene.loop, PixelLoop) and scene.loop.texture is not None
                and scene.picture.paintable is scene.loop)

    def still():
        return scene.loop is None and scene.still is not None and scene.picture.paintable is scene.still

    row = window.mix.rows['picture']

    def select(title, slug):
        preset_id = 'pixel-' + slug
        preset = next(item for item in window.presets if item['id'] == preset_id)
        mark = len(env.log)
        window.mix_button.emit('clicked')
        expect('Mix opens the Scene row', row.change.get_mapped)
        row.change.popup()
        expect(title + ' is available', lambda: any(b.is_sensitive() for b in env.buttons(row.choices, title)))
        assert not env.commands(mark), 'Browsing the scene grid sent a command'
        env.press(row.choices, title)
        expect('Now shows the live ' + title + ' paintable', lambda: moving() and scene.loop.directory.name == slug)
        assert env.commands(mark) == [('layer', {'layer': 'picture', 'action': 'select', 'preset_id': preset_id})]
        first = scene.loop.get_timestamp()
        expect('The scene advances', lambda: scene.loop.get_timestamp() != first)
        expect('Mix names the selected scene', lambda: title in row.subtitle.get_text())
        expect('Now uses the selected accent', lambda: window.accent_text == accent_css(preset['accent']))
        expect('The scene description follows the selection', lambda:
               window.snapshot['accessibility']['scene']['description'] == preset['description'])

    def check_still():
        plate = scene.still
        directory = scene.loop.directory
        row.moving.set_active(False)
        expect('Moving picture off uses the plate', lambda: still() and scene.still is plate)
        row.moving.set_active(True)
        expect('Moving picture on resumes the live scene', lambda: moving() and scene.loop.directory == directory)

    def save(title, slug):
        window.mix.save_button.emit('clicked')
        expect('Save as my room opens', lambda: window.get_visible_dialog() is not None)
        dialog = window.get_visible_dialog()
        window.save_entry.set_text(title)
        dialog.emit('response', 'save')
        dialog.force_close()
        expect('The saved room retains the scene', lambda: any(
            room['name'] == title and room['picture'].get('preset_id') == 'pixel-' + slug
            for room in env.controller.variants()))
        window.sheet.set_open(False)

    def shot(title, slug):
        expect('Now displays the saved room', lambda: window.room_name.get_text() == title
               and window.get_visible_dialog() is None and not window.sheet.get_open()
               and window.title_dissolve.after.image is None)
        # A pointer over a toast holds it open indefinitely on a virtual display.
        for toast in env.widgets(window.toasts):
            if (toast.get_css_name() == 'toast' and toast.get_mapped()
                    and env.labels(toast, 'Saved ' + title + ' to Yours')):
                close = next(w for w in env.widgets(toast)
                             if isinstance(w, env.Gtk.Button) and w.get_icon_name() == 'window-close-symbolic')
                close.emit('clicked')
                break
        expect('Save confirmation has cleared', lambda: not window.action_toasts)
        window.kick_idle()
        print('Now:', env.shot(window, slug + '-now'))

    calls = len(env.backend.calls)
    select('Talvisatama', 'talvisatama')
    print('Mix:', env.shot(window, 'talvisatama-mix'))
    check_still()

    row.close.emit('clicked')
    expect('Closing stops the loop', lambda: still() and row.current_scene is None)
    row.change.popup()
    expect('The closed scene can be selected again', lambda: bool(env.buttons(row.choices, 'Talvisatama')))
    env.press(row.choices, 'Talvisatama')
    expect('Reopening the same scene restores motion', moving)

    save('Talvisatama', 'talvisatama')
    window.open_preferences(page='scene')
    env.pump(.6)
    window.preferences.reduced_switch.set_active(True)
    expect('Reduced motion uses the plate', still)
    window.preferences.reduced_switch.set_active(False)
    expect('Disabling reduced motion restores the live scene', moving)
    window.preferences.force_close()

    shot('Talvisatama', 'talvisatama')

    harbour, harbour_plate = scene.loop, scene.still
    select('Kipinäkoski', 'kipinakoski')
    expect('The harbour stops after the dissolve', lambda: not harbour.get_playing() and moving())
    assert scene.still is not harbour_plate
    check_still()
    save('Kipinäkoski', 'kipinakoski')
    shot('Kipinäkoski', 'kipinakoski')
    expect('The scene keeps moving after the controls fade', lambda: window.controls.get_opacity() == 0 and moving())
    expect('Only the title needs shading at rest', lambda: window.now_shade.has_css_class('title-only'))
    print('Idle:', env.shot(window, 'kipinakoski-idle'))
    # Polling refreshes the label. Change the fake source so the long
    # track survives a poll between the GTK allocation and the next tick.
    line = window.now_line.get_text()
    music = env.backend.state['music']
    previous = music.get('title')
    long_title = 'A long track title ' * 14
    music['title'] = long_title
    window.poll()
    expect('Long track names keep the full shade', lambda:
           window.now_line.get_text().strip() == long_title.strip()
           and not window.now_shade.has_css_class('title-only'))
    if previous is None:
        music.pop('title')
    else:
        music['title'] = previous
    window.poll()
    expect('Short titles restore the smaller shade', lambda:
           window.now_line.get_text() == line and window.now_shade.has_css_class('title-only'))
    window.kick_idle()
    expect('The full band returns behind the controls', lambda: not window.now_shade.has_css_class('title-only'))
    saved = {room['name']: room['picture']['preset_id'] for room in env.controller.variants()}
    assert saved['Talvisatama'] == 'pixel-talvisatama' and saved['Kipinäkoski'] == 'pixel-kipinakoski'
    print('PASS Both saved rooms keep their own scene')
    audio = [call for call in env.backend.calls[calls:]
             if call[0] in ('start_music', 'music', 'start_atmosphere', 'atmosphere')]
    assert not audio and env.backend.state['music']['status'] == 'Playing', audio
    print('PASS Music continued without any audio commands')
    window.close()
    env.pump(.4)
