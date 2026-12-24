"""Private timeline controls. Nothing here changes the document, pack or playing room."""
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from next_pixel_controls import row, stack, stretch
from next_pixel_preview import world_ticks
from next_widgets import icon_button, label, menu_item, name_it


class WorldControls:
    """The loop and history use the same transport, including single-frame steps."""

    def __init__(self, scrub, redraw, ruler):
        self.scrub, self.redraw, self.ruler = scrub, redraw, ruler
        self.world = self.fps = None
        self.syncing = False
        self.loop = Gtk.ToggleButton(label='Loop', active=True)
        self.mode = Gtk.ToggleButton(label='World', group=self.loop)
        self.mode.set_tooltip_text('Explore the longer history independently of the playing room')
        self.mode.connect('toggled', self.switch)
        self.modes = row(self.loop, self.mode, gap=0)
        self.modes.add_css_class('linked')
        self.modes.set_visible(False)

        self.panel = stack(2)
        self.panel.set_visible(False)
        self.history = name_it(Gtk.DropDown(), 'Branch', 'Change the branch at the same time')
        self.history.set_valign(Gtk.Align.CENTER)
        self.history.connect('notify::selected', self.choose)
        self.jump = Gtk.MenuButton(label='Jump to', valign=Gtk.Align.CENTER)
        controls = row(self.history, self.jump, gap=12)
        self.fields, self.values = {}, {}
        self.overrides = {}
        for key in ('daylight', 'season', 'weather'):
            block = stack(1)
            value = self.values[key] = label('', ['numeric'])
            value.set_width_chars(4)
            block.append(row(stretch(label(key.title(), ['note'])), value, gap=4))
            scale = self.fields[key] = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            name_it(scale, key.title(), 'Override ' + key + ' in the preview only')
            scale.connect('value-changed', self.adjust, key)
            block.append(scale)
            controls.append(stretch(block))
        self.reset = icon_button('edit-undo-symbolic', 'Reset the three axes to their authored defaults',
                                 self.defaults, ['flat'])
        controls.append(self.reset)
        self.panel.append(controls)
        self.track = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.track.set_round_digits(0)
        self.track.set_has_origin(True)
        name_it(self.track, 'World timeline', 'Scrub the full history and pause on a frame')
        self.track.connect('value-changed', self.at)
        self.panel.append(self.track)

    @property
    def active(self):
        return self.world is not None and self.mode.get_active()

    def install(self, world, fps, keep_view=False):
        self.syncing = True
        branch = self.keys[self.history.get_selected()] if keep_view and self.world else None
        self.world = world
        self.modes.set_visible(world is not None)
        if not keep_view or world is None:
            self.loop.set_active(True)
            self.overrides.clear()
        if world is not None:
            self.keys = list(world.branches)
            self.history.set_model(Gtk.StringList.new(list(world.branches.values())))
            self.history.set_selected(self.keys.index(branch if branch in self.keys else world.default_branch))
            self.history.set_sensitive(len(self.keys) > 1)
            options = stack(1, 4)
            scroll = Gtk.ScrolledWindow(child=options, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_width=True, propagate_natural_height=True,
                                        max_content_height=340)
            pop = Gtk.Popover(child=scroll)
            self.markers = {}
            for ms, text in sorted(world.markers.items()):
                minutes, seconds = divmod(ms // 1000, 60)
                item = menu_item(f'{minutes:02d}:{seconds:02d}   {text}',
                                 lambda t=ms: self.jump_to(t), pop)
                item.get_child().set_ellipsize(3)
                item.get_child().set_max_width_chars(48)
                item.set_tooltip_text(text)
                self.markers[ms] = item
                options.append(item)
            self.jump.set_popover(pop)
            self.jump.set_visible(bool(self.markers))
            self.set_axes()
            self.set_range(fps)
        self.panel.set_visible(self.active)
        self.ruler.set_visible(not self.active)
        self.syncing = False

    def jump_to(self, ms):
        # The marker may fall between samples. Show its consequence.
        first = ((ms - 1) * self.fps // 1000) + 1
        self.scrub(min(first, world_ticks(self.world, self.fps) - 1))

    def switch(self, *_):
        if not self.syncing:
            self.panel.set_visible(self.active)
            self.ruler.set_visible(not self.active)
            self.redraw(True)

    def options(self):
        if self.active:
            return dict(self.overrides, branch=self.keys[self.history.get_selected()])
        return None

    def choose(self, *_):
        if not self.syncing and self.active:
            self.redraw(True)

    def set_axes(self):
        for key, field in self.fields.items():
            default = round(100 * self.world.axes[key])
            field.set_tooltip_text(f'Override {key} in this preview. Return to {default}% to follow the scene.')
            value = round(100 * self.overrides.get(key, self.world.axes[key]))
            field.set_value(value)
            self.values[key].set_text(f'{value}%')
        self.reset.set_sensitive(bool(self.overrides))

    def defaults(self):
        self.syncing = True
        self.overrides.clear()
        self.set_axes()
        self.syncing = False
        self.redraw(True)

    def adjust(self, scale, key):
        if not self.syncing and self.active:
            percent = round(scale.get_value())
            self.values[key].set_text(f'{percent}%')
            if percent == round(100 * self.world.axes[key]):
                self.overrides.pop(key, None)
            else:
                self.overrides[key] = percent / 100
            self.reset.set_sensitive(bool(self.overrides))
            self.redraw(False)

    def set_range(self, fps):
        self.fps = fps
        self.track.clear_marks()
        frames = world_ticks(self.world, fps)
        self.track.set_sensitive(frames > 1)
        self.track.set_range(0, max(1, frames - 1))
        self.track.set_increments(1, fps)
        if frames > 1:
            parts = min(4, frames - 1)
            for i in range(parts + 1):
                ms = i * self.world.duration_ms // parts
                minutes, seconds = divmod(ms // 1000, 60)
                stamp = f'{minutes:02d}:{seconds:02d}' if self.world.duration_ms >= 4000 else f'{ms} ms'
                self.track.add_mark(min(frames-1, i*frames//parts), Gtk.PositionType.BOTTOM, stamp)

    def at(self, scale):
        if not self.syncing and self.active:
            self.scrub(round(scale.get_value()))

    def show(self, tick, fps):
        self.syncing = True
        if self.fps != fps:
            self.set_range(fps)
        self.track.set_value(tick)
        self.syncing = False
