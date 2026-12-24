"""Draw live motion regions, review generated scores and recheck a manual correction.

    scripts/listening-dev.sh probe OUT listening-author

Optionally supply a second LR_AUTHOR_PLATE and its matching LR_AUTHOR_BRIEF.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-author')


def expect(description, ready):
    deadline = time.monotonic() + 50
    while not ready() and time.monotonic() < deadline:
        env.pump(.06)
    assert ready(), description
    print('PASS', description, flush=True)


def drag(panel, box):
    canvas = panel.canvas
    x, y, right, bottom = box
    canvas.drag.emit('drag-begin', *canvas.to_screen(x, y))
    delta = ((right-x)*canvas.scale, (bottom-y)*canvas.scale)
    canvas.drag.emit('drag-update', *delta)
    canvas.drag.emit('drag-end', *delta)
    assert list(panel.regions())[panel.selection][2] == box


with env, tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    env.start_station_room()
    window = env.launch(page='rooms')
    mark = len(env.log)
    window.open_scene_editor()
    ed = window.scene_editor
    expect('Editor launches', lambda: ed.doc and ed.canvas.texture and not ed.busy)
    import authoring
    import pixel_corrections
    import pixel_documents
    from gi.repository import Gdk
    from PIL import Image

    def open_form():
        ed.author_button.emit('clicked')
        panel = ed.author_window
        expect('Private preview opens', lambda: panel.canvas.texture and panel.canvas.get_width() > 0)
        return panel

    def pixels(canvas):
        reader = Gdk.TextureDownloader.new(canvas.texture)
        reader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        return reader.download_bytes()[0].get_data()

    def run(panel, kind=0, path=None):
        panel.method.set_selected(kind)
        if path is None:
            panel.run_button.emit('clicked')
        else:
            panel.file('direct' if kind == 2 else 'reference', path)
        expect('Renderer returns control to author', lambda: not panel.busy)
        assert panel.result is not None, panel.message.get_text()
        panel.play.set_active(False)
        return panel.result

    for name in ('kipinakoski', 'talvisatama'):
        directory = ed.directory.parent / name
        ed.open_directory(directory)
        expect('Open ' + name, lambda: ed.directory == directory and not ed.busy)
        base, prior = ed.doc.source, ed.doc.world
        panel = open_form()
        panel.intent.set_text('A passing shower')
        drag(panel, [182, 65, 488, 227])
        assert panel.keep.get_sensitive()
        panel.keep.set_active(True)
        result = run(panel)
        assert panel.combined and panel.combined[1] == prior
        assert not panel.capture.get_sensitive() and panel.use.get_label() == 'Apply combined'
        assert panel.version.get_selected() == 3 and panel.save.get_sensitive()
        panel.version.set_selected(2)
        assert not panel.use.get_sensitive()
        panel.version.set_selected(3)
        panel.branch.set_selected(1)
        panel.preview.seek(138*24)
        expected = panel.scores[-1].rgba_at(138000, branch=panel.branch_key())
        expect('Preview combined history in ' + name, lambda: pixels(panel.canvas) == expected)
        panel.use.emit('clicked')
        expect('Apply in ' + name, lambda: not ed.author_window and pixels(ed.canvas) == expected)
        assert ed.doc.world == prior and ed.doc.source['frames'] == 576
        assert ed.doc.layer['id'] == 'rain' and ed.doc.layer['cycles'] == result.final[0]['layers'][0]['cycles']*6
        assert [x for x in ed.doc.source['layers'] if x['id'] != 'rain'] == base['layers']
        ed.undo()
        assert ed.doc.source == base and ed.doc.world == prior and not ed.doc.dirty
        print('PASS Added track and undid without disturbing ' + name, flush=True)

    old, history = ed.doc.source, ed.doc.world
    original = (ed.directory/'plate.png').read_bytes()
    panel = open_form()
    panel.intent.set_text('Rain crosses the harbour. The light on the pier reaches the water.')
    drag(panel, [8, 24, 686, 258])
    panel.add('protect')
    drag(panel, [321, 110, 371, 239])
    panel.add('tracks')
    drag(panel, [799, 305, 880, 499])
    panel.delete()
    panel.add('cue')
    assert not panel.keep.get_sensitive()
    drag(panel, [788, 262, 804, 290])
    panel.region.set_selected(3)
    drag(panel, [778, 430, 818, 655])
    assert panel.brief['cue']['source'] == [788, 262, 804, 290]
    brief = deepcopy(panel.brief)
    env.shot(panel, 'harbour-layout')
    for operation, name in [('plate', 'plate.png'), ('request', 'request.json'), ('save', 'brief.json')]:
        path = root / name
        panel.file(operation, path)
        expect(name + ' saved separately', lambda: path.exists() and not panel.busy)
    panel.file('save', root/'brief.json')
    expect('Existing brief protected', lambda: not panel.busy and panel.status.get_text() == 'Needs attention')
    assert authoring.read_brief(root/'brief.json', old['size']) == brief
    panel.close()
    assert ed.doc.source is old and ed.doc.world is history and not ed.doc.dirty

    panel = open_form()
    assert panel.brief == brief
    proposal = json.loads((root/'request.json').read_text())['response']
    # Send the generated path back in reverse order to test the repair surface.
    layer = run(panel).first[0]['layers'][0]
    proposal['tracks'][0] = dict(id=layer['id'], mode='path', path=layer['path'][::-1],
                                  colors=layer['colors'], opacity=layer['opacity'], cycles=layer['cycles'])
    (root/'response.json').write_text(json.dumps(proposal))
    result = run(panel, 2, root/'response.json')
    assert not result.report['first']['passed'] and result.report['passed'] and result.revisions, result.report
    panel.jump()
    tick = panel.preview.position
    edited = panel.scores[2]
    for version, text in [(1, 'First'), (2, 'Reviewed')]:
        panel.version.set_selected(version)
        assert panel.use.get_sensitive() == (version == 2)
        for key in ('quiet', 'active'):
            panel.branch.set_selected(panel.keys.index(key))
            expected = panel.scores[version].rgba_at((tick*1000+23)//24, branch=key)
            expect(f'{text} · {key} at identical time', lambda: pixels(panel.canvas) == expected)
    env.shot(panel, 'harbour-review')
    assert panel.save.get_sensitive()
    panel.file('run', root)
    expect('Project worker finished', lambda: not panel.busy)
    assert panel.saved_run is not None
    import author_projects
    data, snapshot, decision = author_projects.verify(panel.saved_run, 'draft')
    assert snapshot['source']['layers'] == result.final[0]['layers'] and decision is None
    assert data['report'] == result.report
    project = panel.saved_run
    panel.capture.set_active(True)
    panel.use.emit('clicked')
    expect('Reviewed score applied', lambda: not ed.author_window and pixels(ed.canvas) == expected)
    assert ed.review.capture is not None and len(ed.review.capture) == 0
    assert len(ed.doc.undo_stack) == 1 and ed.doc.world['timeline']['duration_ms'] == 16000
    ed.undo()
    assert ed.doc.source == old and ed.doc.world == history
    ed.redo()
    assert ed.doc.source == result.final[0] and ed.doc.world == result.final[1]
    assert len(ed.review.capture) == 2
    print('PASS Single undo restores the entire original score and history')
    # A hand edit after application must be checked against the live drawing.
    ed.doc.set_layer(dict(ed.doc.layer, path=ed.doc.layer['path'][::-1]))
    ed.rebuild()
    panel = open_form()
    panel.passes.set_value(0)
    draft = run(panel, 1)
    assert not draft.report['passed'] and panel.use.get_label() == 'Apply draft'
    panel.passes.set_value(3)
    assert not panel.use.get_sensitive() and panel.result is None
    checked = run(panel, 1)
    assert checked.report['passed'] and checked.final == result.final
    panel.use.emit('clicked')
    assert len(ed.review.capture) == 4 and ed.review.failure is None
    ed.review.finish('accepted', 'Isolated automated GTK probe')
    expect('Private correction record written', lambda: not ed.busy and ed.review.last_path)
    record = pixel_corrections.verify(ed.review.last_path, ed.engine)
    assert record['final']['source'] == checked.final[0]
    # Exercise decision binding in the disposable fixture, never export its elapsed time.
    decision = author_projects.decide(project, 'draft', 'accepted', review=ed.review.last_path)
    assert decision['review_sha256'] == record['sha256']
    assert author_projects.verify(project, 'draft')[2]['outcome'] == 'accepted'
    print('PASS Direct project bound to the exact post-apply editor review')
    ed.save('Probe harbour', root)
    expect('Copy reopens cleanly', lambda: not ed.busy and not ed.doc.dirty)
    source, scene = pixel_documents.open_scene(ed.directory)
    assert scene.rgba_at(5500) == edited.rgba_at(5500)
    assert (root/'plate.png').is_file() and (ed.directory/'plate.png').read_bytes() == original

    # This fixture is a small synthetic 96-frame round trip with a known score.
    image = root/'rgb.png'
    Image.new('RGB', (160, 96), (12, 31, 47)).save(image)
    ed.new_from_plate(image)
    expect('RGB artwork registered', lambda: not ed.busy and ed.doc.source['size'] == [160, 96])
    panel = open_form()
    run(panel)
    frames = root/'frames'
    frames.mkdir()
    for i in range(96):
        Image.frombytes('RGBA', (160, 96), panel.scores[2].rgba(i)).save(frames/f'{i:03}.png')
    fitted = run(panel, 3, frames)
    assert fitted.diagnostics['frames'] == 96
    panel.intent.set_text('Changed after fitting')
    assert not panel.use.get_sensitive() and not panel.result
    panel.close()
    ed.save('Reference fixture', root)
    expect('Preserved unmodified score after dismissing', lambda: not ed.busy and not ed.doc.dirty)
    assert ed.doc.layer['kind'] == 'snow'

    if os.getenv('LR_AUTHOR_PLATE'):
        ed.new_from_plate(Path(os.environ['LR_AUTHOR_PLATE']))
        expect('Second plate opens', lambda: not ed.busy and ed.scratch)
        panel = open_form()
        panel.file('open', Path(os.environ['LR_AUTHOR_BRIEF']))
        expect('Loaded the corresponding brief', lambda: not panel.busy and len(panel.brief['tracks']) > 1)
        env.shot(panel, 'custom-regions')
        result = run(panel)
        assert result.report['passed'], result.report
        panel.jump()
        env.pump(.2)
        env.shot(panel, 'custom-reviewed')
        panel.use.emit('clicked')
        env.pump(.3)
        env.shot(ed, 'custom-editor')
        ed.save('Custom author fixture', root)
        expect('Extra plate exported', lambda: not ed.busy and not ed.doc.dirty)
    ed.close()
    assert ed.closed and not env.commands(mark)
    print('PASS No playback command during authoring')
    window.close()
