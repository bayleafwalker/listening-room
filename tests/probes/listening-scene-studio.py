"""Follow two real edits through the history, explanation and review windows.

    scripts/listening-dev.sh probe OUT listening-scene-studio
"""
from copy import deepcopy
from hashlib import sha256
import os
import shutil
import time

import o6_env

os.environ['LISTENING_EMBEDDED_VIDEO'] = '0'
env = o6_env.Env(__doc__, '/tmp/listening-scene-studio')


def expect(description, ready):
    deadline = time.monotonic() + 15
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
    expect('First painting loads', lambda: ed.doc and ed.canvas.texture and not ed.busy)
    from gi.repository import Gdk
    import pixel_corrections as records
    import pixel_catalogue
    import pixel_documents
    import pixel_world

    studio, ctl, review = ed.studio, ed.world, ed.review
    form = studio.history

    def pixels():
        dl = Gdk.TextureDownloader.new(ed.canvas.texture)
        dl.set_format(Gdk.MemoryFormat.R8G8B8A8)
        return dl.download_bytes()[0].get_data()

    def reply(answer):
        dialog = ed.get_visible_dialog()
        dialog.emit('response', answer)
        dialog.force_close()
        env.pump(.2)

    def visit(slug, base, event, point, ms, region, invert, new_time, outcome):
        expect(slug, lambda: ed.directory.name == slug and not ed.busy and ed.canvas.texture)
        original = ed.engine
        first = deepcopy(original.world.spec)
        ed.play(False)
        review.button.emit('clicked')
        env.pump(.3)
        review.method.set_text('gtk-fixture')
        review.brief.set_text('Compare the same moment without ' + event)
        reply('start')
        assert review.capture is not None
        studio.buttons['history'].set_active(True)
        expect('History inspector and event strip', lambda: studio.events.get_mapped() and ctl.active)
        ctl.jump_to(ms)
        before = original.rgba_at(ms)
        expect('Original history', lambda: pixels() == before)
        studio.buttons['trace'].set_active(True)
        ed.canvas.click.emit('pressed', 1, *ed.canvas.to_screen(*point))
        expect('Trace reaches event', lambda: ('event', event) in studio.trace.links)
        addr = (point[1]*original.width+point[0])*4
        assert studio.trace.report['rgb'] == list(before[addr:addr+3])
        env.shot(ed, slug + '-explain')
        studio.trace.links['event', event].emit('clicked')
        assert form.selection == ('event', event)
        assert not len(review.capture)
        form.fields['at_ms'].set_value(new_time)
        assert ed.doc.world == first and form.pending
        studio.buttons['layer'].set_active(True)
        assert studio.mode == 'history' and form.pending
        ed.save_dialog()
        assert ed.get_visible_dialog() is None
        print('PASS Unapplied changes survive navigation and prevent a stale save')
        form.apply_button.emit('clicked')
        assert len(review.capture) == 1
        ed.undo()
        assert ed.doc.world == first
        ed.redo()
        assert ed.doc.dirty
        ed.undo()
        expect('Undo and redo event time', lambda: not ed.doc.dirty and pixels() == before)
        # One pointer gesture is one edit. Returning to the original must restore every pixel.
        strip = studio.events
        t = next(e['at_ms'] for e in first['timeline']['events'] if e['id'] == event)
        strip.begin(strip.drag, strip.coordinate(t), 27)
        strip.end(strip.drag, -12, 0)
        assert ed.doc.world != first
        ed.undo()
        ctl.jump_to(ms)
        form.select('branch', base)
        form.add_button.emit('clicked')
        form.fields['id'].set_text('study')
        form.fields['label'].set_text('Quiet watch')
        form.fields['default'].set_active(True)
        form.apply_button.emit('clicked')
        assert ed.doc.world['timeline']['default_branch'] == 'study' and studio.branch() == 'study'
        form.select('event', event)
        form.fields['branches']['study'].set_active(False)
        form.apply_button.emit('clicked')
        expected = deepcopy(ed.doc.world)
        edited = pixel_world.World(expected, original)
        assert event not in edited.at(ms).ages and event in edited.at(ms, base).ages
        expect('Fork changes the painting', lambda: pixels() != before)
        after = pixels()
        env.shot(ed, slug + '-history')
        ed.original.set_active(True)
        expect('Original handles a new branch at the same time', lambda: pixels() == before)
        ed.original.set_active(False)
        expect('Return to fork', lambda: pixels() == after)
        review.pin.emit('clicked')
        review.delta.set_active(True)
        expect('Difference mask finds visible changes', lambda: ed.preview.changed and ed.canvas.mask_texture)
        env.shot(ed, slug + '-changes')
        review.delta.set_active(False)
        form.select('signal', invert)
        count = len(review.capture)
        form.fields['input'].set_selected(form.choices['input'].index(invert))
        form.apply_button.emit('clicked')
        assert len(review.capture) == count and ed.doc.world == expected
        print('PASS Cycle rejected before history and capture')
        if ed.notice:
            ed.notice.dismiss()
        form.reset_button.emit('clicked')
        form.select('effect', 0)
        new_binding = form.choices['region'].index(region)
        form.fields['region'].set_selected(new_binding)
        form.fields['signal'].set_selected(form.choices['signal'].index('weather'))
        form.apply_button.emit('clicked')
        assert ed.doc.world['effects'][0]['region'] == region
        ed.undo()
        assert ed.doc.world == expected
        form.select('region', region)
        ed.mask.set_active(True)
        expect('Region on canvas', lambda: ed.canvas.layer and ed.canvas.layer['id'] == region and
               ed.canvas.mask_texture is not None)
        x, y = ed.canvas.layer['area'][0][0]
        ed.canvas._begin(ed.canvas.drag, *ed.canvas.to_screen(x, y))
        ed.canvas._drag(ed.canvas.drag, 5, 2)
        ed.canvas._end(ed.canvas.drag, 5, 2)
        assert ed.doc.world != expected
        env.shot(ed, slug + '-region')
        ed.undo()
        assert ed.doc.world == expected
        ed.mask.set_active(False)
        assert ed.engine.world.spec == first
        expect('Canvas geometry undo', lambda: pixels() == after)
        n = len(review.capture)
        old_file = review.last_path
        review.button.emit('clicked')
        env.pump(.3)
        review.note.set_text('Scripted workflow check. Exclude from human timing comparisons.')
        reply(outcome)
        expect('Review saved privately', lambda: not ed.busy and review.last_path != old_file)
        record = records.verify(review.last_path, original)
        assert record['outcome'] == outcome and len(record['edits']) == n
        assert record['proposal']['world'] == first and record['final']['world'] == expected
        assert record['proofs'][0]['changed_pixels'] and record['proofs'][0]['request']['branch'] == 'study'
        shutil.copyfile(review.last_path, env.output / (slug + '-review.json'))
        review.open(review.last_path)
        expect('Replay both endpoints', lambda: not ed.busy and hasattr(review, 'replay') and
               not review.replay.closed and not review.replay.busy and review.replay.changed)
        replay = review.replay
        replay.sample.set_selected(0)
        expect('Pinned instant matches verification', lambda: not replay.busy and
               replay.changed == record['proofs'][0]['changed_pixels'])
        env.shot(replay, slug + '-replay')
        replay.mode.set_selected(3)
        replay.focus.set_active(True)
        env.shot(replay, slug + '-difference')
        replay.step.set_value(0)
        expect('Step zero recovers proposal', lambda: not replay.busy and replay.changed == 0)
        replay.use.emit('clicked')
        expect('Apply revision as a transaction', lambda: replay.closed and ed.doc.world == first)
        ed.undo()
        assert ed.doc.world == expected
        ctl.jump_to(ms)
        expect('Undo restored fork', lambda: pixels() == after)
        ed.save_button.emit('clicked')
        env.pump(.3)
        ed.save_entry.set_text(slug + ' study')
        reply('save')
        expect('Save and reopen', lambda: not ed.busy and ed.directory.name != slug)
        _, reopened = pixel_documents.open_scene(ed.directory)
        assert reopened.world.spec == expected and reopened.rgba_at(ms) == after
        assert not list(ed.directory.glob('*review*')) and not list(ed.directory.glob('*correction*'))
        for proof in record['proofs']:
            request = proof['request']
            options = {k: v for k, v in request.items() if k != 'elapsed_ms'}
            result = reopened.rgba_at(request['elapsed_ms'], **options)
            assert sha256(result).hexdigest() == proof['final']['rgba_sha256']
        print('PASS Reopened samples reproduce the review')
        # A different proposal can share the indexed plate and have no history.
        # Its shorter or longer local score must own the transport immediately.
        local = dict(ed.doc.source, frames=ed.doc.source['frames'] * 2)
        assert studio.restore(local, None, 'Restore a different local score')
        expect('Restored local clock', lambda: not ctl.active and
               ed.frame_label.get_text().endswith(' / ' + str(local['frames'])))
        studio.buttons['history'].set_active(True)
        studio.add.emit('clicked')
        expect('Create the first history on a local score', lambda: ctl.active and studio.branch() == 'main')
        ed.undo()
        assert ed.doc.world is None
        ed.undo()
        expect('Undo both revisions', lambda: not ed.doc.dirty and ed.doc.world == expected and
               ed.frame_label.get_text().endswith(' / ' + str(reopened.frames)))

    visit('talvisatama', 'crossing', 'pass', (500, 456), 138000, 'harbour', 'dark', 125000, 'accepted')
    ed.open_directory(pixel_catalogue.ROOT / 'kipinakoski')
    visit('kipinakoski', 'tended', 'log', (1280, 479), 690000, 'hearth', 'spent', 420000, 'rejected')
    ed.close()
    assert ed.closed and not env.commands(mark), env.commands(mark)
    print('PASS No playback command during either review')
    window.close()
