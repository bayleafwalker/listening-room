"""Small immutable-by-convention edits. A renderer may still be reading any snapshot."""
from copy import deepcopy
import time

import pixel_catalogue

# These names are the same in the layer list, the inspector and the add menu.
KINDS = {'cycle': 'Colour path', 'ripple': 'Ripple', 'light': 'Light', 'snow': 'Snow'}
GEOMETRY = ('area', 'exclude', 'strokes', 'path')


def unique(stem, used):
    for index in range(1, len(used) + 2):
        candidate = f'{stem[:58].rstrip("-")}-{index}'
        if candidate not in used:
            return candidate


def pulse(frames):
    return {'cycles': min(4, frames // 2), 'keys': [[0, 1], [.5, .15], [1, 1]]}


def new_layer(source, kind, center=None):
    """Start small, with visible motion and a valid shape even on a 2 by 2 plate."""
    width, height = source['size']
    frames = source['frames']
    x, y = center or (width // 2, height // 2)
    dx, dy = max(1, width // 18), max(1, height // 10)
    l, r = max(0, x-dx), min(width-1, x+dx)
    t, b = max(0, y-dy), min(height-1, y+dy)
    area = [[[l, t], [r, t], [r, b], [l, b]]]
    layer = {'id': unique(kind, {a['id'] for a in source['layers']}), 'kind': kind}
    if kind == 'light':
        key = unique('pulse', source['signals'])
        source = dict(source, signals={**source['signals'], key: pulse(frames)})
        layer.update(area=area, signal=key, dim=[9, 21, 37], strength=.65)
    elif kind == 'ripple':
        layer.update(area=area, delta=[18, 30, 43], cycles=min(8, frames))
    elif kind == 'snow':
        if frames < 8:
            raise ValueError('Snow needs a loop of at least eight frames.')
        layer.update(count=160, cycles=min(2, frames // 8), fall=min(220, height),
                     drift=min(48, width), size=2, opacity=.8, color=[216, 233, 255])
    elif kind == 'cycle':
        palette = [[255, 249, 203], [41, 101, 146], [68, 148, 183], [121, 205, 220],
                   [211, 245, 255], [101, 192, 230], [47, 124, 167], [36, 76, 129]][:frames]
        layer.update(colors=palette, opacity=.78, cycles=min(16, frames // len(palette)),
                     strokes=[[[0, x, t, 1], [min(24, b-t), x, b, 1]]])
    else:
        raise ValueError('Choose a supported layer type.')
    return source, layer


def points(layer, selection):
    key, shape, _ = selection
    return layer[key] if key == 'path' else layer[key][shape]


def stroke_bounds(stroke, index, width, height):
    """Keep the ribbon on the plate and strictly monotone, in either direction."""
    _, x, _, size = stroke[index]
    left = (size - 1) // 2
    before = stroke[index-1][2] if index else None
    after = stroke[index+1][2] if index+1 < len(stroke) else None
    if stroke[0][2] > stroke[-1][2]:
        before, after = after, before
    return ((left, width-size+left),
            (0 if before is None else before+1, height-1 if after is None else after-1),
            (1, min(2*x+2, 2*(width-x)-1)))


def cycle_limit(layer, frames):
    if layer['kind'] == 'cycle':
        return frames // len(layer['colors'])
    return frames // 8 if layer['kind'] == 'snow' else frames


class Document:
    """Track authoring changes only. View state and temporary layer mutes never enter a save."""
    def __init__(self, source, world=None, *, on_edit=None):
        self.base_world = self.world = world
        self.on_edit = on_edit
        self.base = self.source = source
        self.active = source['layers'][0]['id']
        self.selection = None
        self.hidden = set()
        self.undo_stack, self.redo_stack = [], []
        self.end_group()

    @property
    def dirty(self):
        return self.source != self.base or self.world != self.base_world

    @property
    def index(self):
        return next(i for i, layer in enumerate(self.source['layers']) if layer['id'] == self.active)

    @property
    def layer(self):
        return self.source['layers'][self.index]

    def end_group(self):
        self.group = self.updated = None

    def select(self, layer_id, selection=None):
        self.end_group()
        self.active, self.selection = layer_id, selection

    def _snapshot(self):
        return self.source, self.world, self.active, self.selection

    def _notify(self, action):
        if self.on_edit is not None:
            self.on_edit(self.source, self.world, action)

    def set_world(self, world, action='Edit history'):
        """The caller validates and compiles a candidate before publishing it."""
        self.replace(self.source, selection=self.selection, world=world, action=action)

    def replace(self, source, group=None, active=None, selection=None, *, world=..., action=None):
        if world is ...:
            world = self.world
        if source == self.source and world == self.world:
            return
        now = time.monotonic()
        if group is None or group != self.group or now - self.updated > .55:
            self.undo_stack.append(self._snapshot())
            del self.undo_stack[:-80]
        self.redo_stack.clear()
        self.group, self.updated = group, now
        self.source, self.world, self.active, self.selection = source, world, active or self.active, selection
        self.hidden.intersection_update(layer['id'] for layer in source['layers'])
        self._notify(action or f'Edit drawing · {self.active}')

    def with_layer(self, layer):
        layers = self.source['layers'].copy()
        layers[self.index] = layer
        return dict(self.source, layers=layers)

    def set_layer(self, layer, selection=None, group=None):
        self.replace(self.with_layer(layer), group, layer['id'], selection)

    def set_signal(self, name, signal, group=None):
        signals = {**self.source['signals'], name: signal}
        self.replace(dict(self.source, signals=signals), group, selection=self.selection)

    def link_signal(self, name, *, independent=False):
        """A reflection can follow a light. Copying its curve lets them diverge."""
        signals, layer = self.source['signals'], dict(self.layer)
        if layer['kind'] not in ('light', 'ripple'):
            raise ValueError('Only lights and ripples use signals.')
        if independent:
            name = unique('pulse', signals)
            curve = signals.get(layer.get('signal')) or pulse(self.source['frames'])
            signals = {**signals, name: curve}
        if name in signals:
            layer['signal'] = name
            layer.setdefault('dim', [9, 21, 37])
        elif name is None and layer['kind'] == 'ripple':
            layer.pop('signal', None)
            layer.pop('dim', None)
        else:
            raise ValueError('Choose an existing signal or make a new one.')
        self.replace(dict(self.with_layer(layer), signals=signals), selection=self.selection)

    def _restore(self, previous, following, action):
        self.end_group()
        if previous:
            following.append(self._snapshot())
            self.source, self.world, self.active, self.selection = previous.pop()
            self.hidden.intersection_update(layer['id'] for layer in self.source['layers'])
            self._notify(action)

    def undo(self):
        self._restore(self.undo_stack, self.redo_stack, 'Undo')

    def redo(self):
        self._restore(self.redo_stack, self.undo_stack, 'Redo')

    def add(self, kind, center=None):
        if len(self.source['layers']) >= 32:
            raise ValueError('A scene can have at most 32 layers.')
        source, layer = new_layer(self.source, kind, center)
        self.replace(dict(source, layers=source['layers'] + [layer]), active=layer['id'])

    def duplicate(self):
        layers = self.source['layers'].copy()
        if len(layers) >= 32:
            raise ValueError('A scene can have at most 32 layers.')
        copy = dict(self.layer, id=unique(self.active, {a['id'] for a in layers}))
        layers.insert(self.index+1, copy)
        self.replace(dict(self.source, layers=layers), active=copy['id'])

    def move(self, offset):
        layers = self.source['layers'].copy()
        index = self.index
        if 0 <= index + offset < len(layers):
            layers.insert(index + offset, layers.pop(index))
            self.replace(dict(self.source, layers=layers), selection=self.selection)

    def delete(self):
        layers = self.source['layers'].copy()
        if len(layers) == 1:
            raise ValueError('Keep at least one layer in the scene.')
        index = self.index
        layers.pop(index)
        self.replace(dict(self.source, layers=layers), active=layers[min(index, len(layers)-1)]['id'])

    def delete_point(self, whole=False):
        if self.selection is None:
            return
        layer = deepcopy(self.layer)
        key, shape, index = self.selection
        vertices = points(layer, self.selection)
        if not whole and len(vertices) > (3 if key in ('area', 'exclude') else 2):
            vertices.pop(index)
        elif key != 'path' and len(layer[key]) > 1:
            layer[key].pop(shape)
        elif key == 'exclude' or (key == 'area' and layer['kind'] == 'snow'):
            del layer[key]
        else:
            raise ValueError('Keep the last shape or remove the layer.')
        self.set_layer(layer)

    def rename(self, name):
        if not pixel_catalogue.ID.fullmatch(name) or len(name) > 64:
            raise ValueError('Use up to 64 lowercase letters, digits or internal hyphens.')
        if name != self.active and any(layer['id'] == name for layer in self.source['layers']):
            raise ValueError('This layer name is already in use.')
        muted = self.active in self.hidden
        self.set_layer(dict(self.layer, id=name), self.selection)
        if muted:
            self.hidden.add(name)
