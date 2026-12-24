"""Exercise the GTK history forms in isolation, using both real paintings.

    scripts/listening-dev.sh probe OUT listening-history-forms
"""
from copy import deepcopy
import json
import sys

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

from next_pixel_editor import CSS
from next_pixel_history import HistoryInspector
import pixel_catalogue
import pixel_scene
import pixel_world


def exercise(slug):
    directory = pixel_catalogue.ROOT / slug
    engine = pixel_scene.load(directory)
    original = json.loads((directory / 'world.json').read_bytes())
    spec = deepcopy(original)
    applied, errors = [], []

    def commit(candidate, action, selection):
        nonlocal spec
        if spec != candidate:
            pixel_world.World(candidate, engine)
        applied.append(action)
        spec = candidate
        form.show(spec, spec['timeline']['default_branch'], selection)
        return True

    form = HistoryInspector(commit, lambda ms: None, lambda region: None)
    window = Gtk.Window(default_width=315, default_height=760, css_classes=['scene-editor'])
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, css_classes=['inspector', 'panel'])
    window.set_child(scroll)
    scroll.set_child(form.widget)
    window.present()

    def fits():
        GLib.MainContext.default().iteration(False)
        width = form.widget.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
        assert width <= 315, (form.selection, width)

    def click(button, changes=True):
        before = len(applied)
        button.emit('clicked')
        if errors:
            raise errors[0]
        assert len(applied) == before + int(changes), form.selection
        fits()

    def choose(key, value):
        form.fields[key].set_selected(form.choices[key].index(value))

    # PyGObject reports callback exceptions through sys.excepthook.
    old_hook = sys.excepthook
    sys.excepthook = lambda _, error, tb: errors.append(error)
    try:
        form.show(spec, spec['timeline']['default_branch'])
        allow = True
        form.can_leave = lambda: allow and not form.pending
        first = form.selection
        assert not form.pending
        form.fields['at_ms'].grab_focus()
        form.fields['at_ms'].set_text('12345')
        assert form.pending
        form.picker.set_selected(1)
        form.category.set_selected(1)
        click(form.add_button, changes=False)
        click(form.delete_button, changes=False)
        assert not form.select('defaults')
        assert form.selection == first and form.fields['at_ms'].get_value() == 12345
        assert form.picker.get_selected() == form.category.get_selected() == 0
        click(form.reset_button, changes=False)
        assert not form.pending
        allow = False
        assert not form.select('region')
        allow = True
        click(form.add_button, changes=False)
        assert form.pending and not form.select('region')
        click(form.reset_button, changes=False)
        assert not form.pending
        print('PASS', slug, 'staged edits survive navigation')
        for category in ('event', 'branch', 'signal', 'effect', 'marker', 'region', 'defaults'):
            form.select(category)
            for key in form._items(category):
                form.select(category, key)
                fits()
                assert not form.pending
                click(form.apply_button)
                assert spec == original, (slug, category, key)
            if category == 'defaults':
                form.fields['duration_ms'].set_value(10_000_000_000)
                click(form.apply_button)
                assert spec['timeline']['duration_ms'] == 10_000_000_000
                form.fields['duration_ms'].set_value(original['timeline']['duration_ms'])
                click(form.apply_button)
            else:
                operations = {'signal': ['curve', 'invert', 'mix', 'product'],
                              'effect': ['add', 'tint', 'wave', 'patch']}
                for op in operations.get(category, [None]):
                    click(form.add_button, changes=False)
                    if op:
                        choose('op', op)
                    if category == 'marker':
                        form.fields['at_ms'].set_value(834)
                    click(form.apply_button)
                    assert spec != original
                    previous = deepcopy(spec)
                    if category == 'branch':
                        form.fields['label'].set_text('Morning')
                    elif category in ('marker', 'event'):
                        form.fields['at_ms'].set_value(2468)
                    elif category == 'signal':
                        if op == 'curve':
                            form.fields['level'].set_value(.93)
                        elif op == 'mix':
                            form.fields['weight'].set_value(.79)
                        elif op == 'product':
                            form.fields['inputs']['season'].set_active(True)
                        else:
                            choose('input', 'weather')
                    elif category == 'effect':
                        choose('signal', 'season')
                    else:
                        form.fields['red'].set_active(True)
                    assert form.pending, (category, op, "missing draft guard")
                    assert spec == previous, (category, op, "editing mutated source")
                    click(form.apply_button)
                    assert spec != previous, (category, op, "edit disappeared")
                    click(form.delete_button)
                    assert spec == original
            assert spec == original
            print('PASS', slug, category)
        assert not errors, errors
    finally:
        sys.excepthook = old_hook
        window.close()


Adw.init()
provider = Gtk.CssProvider()
provider.load_from_string(CSS)
Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
for name in ('talvisatama', 'kipinakoski'):
    exercise(name)
