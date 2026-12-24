"""Edit both shipped paintings through the native interface with an isolated fake backend.

    scripts/listening-dev.sh probe OUT listening-scene-editor
"""
import os
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-scene-editor')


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
    window.menu_button.popup()
    env.pump(.35)
    env.press(window.menu_popover, 'Scene editor…')
    ed = window.scene_editor
    expect('First painting loads', lambda: ed.doc and ed.canvas.texture and not ed.busy)
    from gi.repository import Gdk
    import pixel_catalogue
    import pixel_documents
    import pixel_scene

    def snapshot(directory):
        return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}

    originals = {pixel_catalogue.ROOT / key: snapshot(pixel_catalogue.ROOT / key)
                 for key in ('talvisatama', 'kipinakoski')}

    def pixels():
        dl = Gdk.TextureDownloader.new(ed.canvas.texture)
        dl.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = dl.download_bytes()
        assert stride == ed.engine.width * 4
        return data.get_data()

    def matches(source, tick, description, hidden=()):
        spec = pixel_documents.compile_spec(source)
        reference = pixel_scene.Scene(spec, ed.engine.indices, ed.engine.palette).rgba(tick, hidden=hidden)
        expect(description, lambda: ed.canvas.texture is not None and ed.ruler.tick == tick and pixels() == reference)
        assert not ed.problem_text, ed.problem_text
        return reference

    def switch(key):
        ed.choose.popup()
        env.pump(.25)
        ed.choices[key].emit('clicked')
        expect('Opened ' + key, lambda: ed.directory.name == key and not ed.busy and ed.canvas.texture is not None)

    def layer(key):
        index = [item['id'] for item in ed.doc.source['layers']].index(key)
        ed.layers.select_row(ed.layers.get_row_at_index(index))
        env.pump(.12)
        assert ed.doc.active == key

    def answer(response):
        dialog = ed.get_visible_dialog()
        dialog.emit('response', response)
        dialog.force_close()
        env.pump(.25)

    def save(name):
        before = ed.doc.source
        ed.save_button.emit('clicked')
        env.pump(.25)
        ed.save_entry.set_text(name)
        answer('save')
        expect(name + ' is selectable in Mix', lambda: not ed.busy and any(
            item['name'] == name for item in window.layer_options('picture')))
        assert not ed.doc.dirty and ed.directory.parent == pixel_catalogue.personal_root()
        assert ed.doc.source['layers'] == before['layers'] and ed.doc.source['signals'] == before['signals']
        return ed.directory.name, ed.doc.source

    def drag(point, dx, dy, tick):
        canvas = ed.canvas
        previous = ed.doc.source
        depth = len(ed.doc.undo_stack)
        canvas.drag.emit('drag-begin', *canvas.to_screen(*point))
        assert canvas.selection
        delta = dx * canvas.scale, dy * canvas.scale
        canvas.drag.emit('drag-update', *delta)
        assert previous is ed.doc.source and canvas.layer != ed.doc.layer
        matches(ed.doc.with_layer(canvas.layer), tick, 'Live drag agrees with full render before release')
        canvas.drag.emit('drag-end', *delta)
        assert len(ed.doc.undo_stack) == depth+1

    assert ed.directory.name == 'talvisatama'
    if not ed.preview.playing:
        ed.play_button.emit('clicked')
    first = ed.preview.tick
    expect('Preview is moving', lambda: first != ed.preview.tick)
    ed.ruler.drag.emit('drag-begin', 10., 4.)
    ed.ruler.drag.emit('drag-update', (ed.ruler.get_width()-20)*90/575, 0.)
    assert not ed.preview.playing
    base = matches(ed.doc.base, 90, 'Scrub to a dim beacon')
    graph = ed.inspector.graph
    control = ed.inspector.graph_drag
    control.emit('drag-begin', 7+.18*(graph.get_width()-14), 7+.94*(graph.get_height()-14))
    control.emit('drag-update', 0., -36.)
    control.emit('drag-end', 0., -36.)
    change = matches(ed.doc.source, 90, 'Changing the shared curve relights the lens and reflection')
    assert base != change and len(ed.doc.undo_stack) == 1
    ed.original.set_active(True)
    expect('Original shows the exact opened frame', lambda: pixels() == base)
    ed.original.set_active(False)
    expect('Returning from comparison restores the edit', lambda: pixels() == change)
    ed.undo_button.emit('clicked')
    expect('Undo restores the painting', lambda: pixels() == base and not ed.doc.dirty)
    ed.redo_button.emit('clicked')
    expect('Redo restores the edited frame', lambda: pixels() == change)
    ed.guides.set_active(False)
    env.shot(ed, 'talvisatama-editor')
    ed.guides.set_active(True)
    ed.tools['area'].set_active(True)
    for point in ((764, 250), (810, 250), (797, 285)):
        ed.canvas.click.emit('pressed', 1, *ed.canvas.to_screen(*point))
    ed.inspector.fields['strength'].set_value(52)
    assert len(ed.canvas.draft) == 3
    ed.done.emit('clicked')
    assert len(ed.doc.layer['area']) == 2 and ed.doc.layer['strength'] == .52
    ed.undo()
    ed.undo()
    assert ed.doc.source['layers'] == ed.doc.base['layers']
    print('PASS Changing an inspector field preserves an unfinished shape')
    layer('water')
    ed.inspector.signals['beacon'].emit('clicked')
    assert ed.doc.layer['signal'] == 'beacon'
    matches(ed.doc.source, 90, 'An existing light can drive another reflection')
    ed.undo()
    ed.mask.set_active(True)
    expect('Water mask shown', lambda: ed.canvas.mask_texture is not None)
    drag((493, 369), -20, 32, 90)
    ed.mask.set_active(False)
    ed.visibility['water'].emit('clicked')
    matches(ed.doc.source, 90, 'Eye changes the preview only', ['water'])
    ed.close()
    expect('Unsaved close is guarded', lambda: ed.get_visible_dialog() is not None)
    answer('cancel')
    assert not ed.closed and ed.doc.dirty
    harbour, winter = save('Harbour study')
    matches(winter, 90, 'Saved harbour includes the hidden layer')

    switch('kipinakoski')
    ed.scrub(11)
    assert ed.doc.active == 'main-fall'
    fall = matches(ed.doc.source, 11, 'Scrub the falls')
    drag((566, 427), -16, 0, 11)
    ed.inspector.fields['point-3'].set_value(8)
    y = ed.inspector.fields['point-2']
    assert y.get_adjustment().get_lower() == 303
    assert ed.inspector.fields['point-1'].get_adjustment().get_lower() == 3
    changed = matches(ed.doc.source, 11, 'Changing stroke width retraces the waterfall')
    assert changed != fall and ed.doc.layer['strokes'][0][-1] == [43, 550, 427, 8]
    env.shot(ed, 'kipinakoski-editor')
    ed.tools['strokes'].set_active(True)
    for x, y in [(525, 140), (556, 190), (572, 410)]:
        ed.canvas.click.emit('pressed', 1, *ed.canvas.to_screen(x, y))
    ed.done.emit('clicked')
    assert len(ed.doc.layer['strokes']) == 8
    matches(ed.doc.source, 11, 'Drawing a new stroke changes the preview')
    layer('rising-embers')
    ed.inspector.fields['opacity'].set_value(93)
    matches(ed.doc.source, 11, 'Upward ember path edits')
    ed.play_button.emit('clicked')
    expect('The edited loop animates', lambda: ed.preview.tick != 11)
    ed.inspector.fields['opacity'].set_value(72)
    expect('Live edit reaches the running preview', lambda:
           ed.preview._prepared.source == ed.doc.source and ed.preview.tick != 11)
    ed.scrub(575)
    matches(ed.doc.source, 575, 'Last edited frame')
    ed.step_next.emit('clicked')
    matches(ed.doc.source, 0, 'Single step wraps exactly to the first frame')
    falls, summer = save('Camp by the falls')
    assert (ed.directory / 'strokes.json').is_file()
    switch(harbour)
    assert ed.doc.source == winter
    switch(falls)
    assert ed.doc.source == summer
    matches(summer, 0, 'Reopened scene renders the saved drawing')
    ed.new_from_plate(ed.directory / 'plate.png')
    expect('Start a new drawing from indexed art', lambda: not ed.busy and ed.scratch is not None)
    ed.metadata_button.emit('clicked')
    env.pump(.4)
    fields = ed.get_visible_dialog().get_extra_child()
    fields.get_last_child().set_value(12)
    answer('apply')
    expect('Frame rate changes with the scene details', lambda: ed.preview._prepared.engine.fps == 12)
    ed.action(lambda: ed.doc.add('light'))
    ed.copy_layer.emit('clicked')
    ed.up_layer.emit('clicked')
    ed.delete_layer.emit('clicked')
    matches(ed.doc.source, 0, 'Layer stack controls recompose the new drawing')
    folder = pixel_catalogue.personal_root().parent / 'exports'
    ed.save('Export study', parent=folder)
    expect('Export reopens a portable copy', lambda: not ed.busy and ed.directory.parent == folder.absolute())
    assert not ed.scratch and not ed.doc.dirty
    assert not env.commands(mark), env.commands(mark)
    assert all(snapshot(folder) == value for folder, value in originals.items())
    print('PASS Both originals unchanged and no playback command issued')
    ed.close()
    assert ed.closed and not ed.preview.playing
    window.show_now()
    window.mix_button.emit('clicked')
    scene_row = window.mix.rows['picture']
    expect('Scene chooser opens', scene_row.change.get_mapped)
    scene_row.change.popup()
    expect('Edited scene offered in the grid', lambda: env.buttons(scene_row.choices, 'Camp by the falls'))
    env.press(scene_row.choices, 'Camp by the falls')
    expect('Now plays the edited copy', lambda: window.scene.playing_motion and
           getattr(window.scene.loop, 'directory', None) == pixel_catalogue.personal_root() / falls)
    assert env.commands(mark) == [('layer', {'layer': 'picture', 'action': 'select', 'preset_id': 'pixel-' + falls})]
    window.sheet.set_open(False)
    env.pump(.4)
    window.open_scene_editor()
    ed = window.scene_editor
    expect('The active painting opens first', lambda: ed.doc and not ed.busy and ed.doc.source == summer)
    ed.inspector.fields['opacity'].set_value(71)
    window.open_mini()
    window.close()
    window.mini_window.close()
    expect('Closing the mini player respects unsaved edits', lambda:
           window.get_visible() and not window.closed and ed.get_visible_dialog() is not None)
    answer('discard')
    expect('Discard closes the editor', lambda: window.scene_editor is None)
    window.close()
