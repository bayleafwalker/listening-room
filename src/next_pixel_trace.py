"""One-pixel history. Each link opens the corresponding editable control."""
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from next_pixel_controls import rgb, row, stack, stretch, title
from next_widgets import label, name_it


def _clock(ms):
    minutes, rest = divmod(ms, 60000)
    return f'{minutes:02d}:{rest//1000:02d}.{rest%1000:03d}'


def _swatch(color):
    area = Gtk.DrawingArea(content_width=18, content_height=18, valign=Gtk.Align.CENTER)

    def paint(_, cr, width, height):
        cr.arc(width/2, height/2, 7, 0, 6.284)
        cr.set_source_rgb(*(v/255 for v in color))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, .32)
        cr.stroke()
    area.set_draw_func(paint)
    return area


class TraceInspector:
    def __init__(self, jump):
        self.jump = jump
        self.widget = stack(5, 12)
        self.widget.add_css_class('inspector')
        self.clear()

    def clear(self, text='Select a pixel in the painting to trace its colour.'):
        self.report, self.links = None, {}
        while child := self.widget.get_first_child():
            self.widget.remove(child)
        if text:
            self.widget.append(label(text, ['note'], wrap=True))

    def link(self, category, key, heading, detail, *, color=None, parent=None):
        button = Gtk.Button(css_classes=['flat'])
        button.connect('clicked', lambda *_: self.jump(category, key))
        text = stack(2)
        text.append(label(heading, ['primary'], ellipsize=True))
        if detail:
            text.append(label(detail, ['note'], ellipsize=True))
        content = row(stretch(text), Gtk.Image(icon_name='go-next-symbolic'))
        if color:
            content.prepend(_swatch(color))
        button.set_child(content)
        name_it(button, f'Open {category} · {heading}', heading + '\n' + detail)
        (parent or self.widget).append(button)
        self.links[category, key] = button

    def show(self, report):
        self.clear('')
        self.report = report
        add = self.widget.append
        add(row(stretch(label(f"Pixel {report['x']}, {report['y']}", ['primary'])),
                label(f"Frame {report['frame'] + 1}", ['numeric'])))
        first, last = report['plate'], report['rgb']
        add(row(_swatch(first), label(rgb(first), ['numeric']), label('→', ['muted']),
                _swatch(last), label(rgb(last), ['numeric'])))
        add(label(f"Plate index {report['palette_index']}   →   Rendered", ['note']))
        if report['branch']:
            name = report['branch']
            self.link('branch', name, title(name), _clock(report['episode_ms']))
        if report['marker']:
            marker = report['marker']
            self.link('marker', marker['at_ms'], marker['title'], 'Marker · ' + _clock(marker['at_ms']))

        # Inactive controls still matter, particularly on an alternate branch.
        steps = report['steps']
        add(label('DRAW ORDER', ['section']))
        if not steps:
            add(label('Only the original plate covers this pixel.', ['note'], wrap=True))
        idle = stack(2)
        count = 0
        regions = []
        for step in steps:
            info = []
            key, status = step['key'], step['status']
            if step['kind'] == 'artwork':
                # A registered occluder is a fixed asset. Link its control,
                # never a synthetic effect index or a nonexistent editable mask.
                signal = step['signal']
                category = 'defaults' if signal in report['axes'] else 'signal'
                self.link(category, None if category == 'defaults' else signal,
                          title(key), f'{signal} · {title(status)}', color=step['after'])
                continue
            if step['kind'] == 'layer':
                heading = title(key)
                if 'loop_signal' in step:
                    info.append(f"{step['loop_signal']} {step['value']:.2f}")
            else:
                heading = f"{title(step['op'])} · {step['region']}"
                if step['region'] not in regions:
                    regions.append(step['region'])
            if 'source' in step:
                info.append('From %d, %d' % tuple(step['source']))
            for field in ('signal', 'event'):
                if field in step:
                    info.append(step[field])
            if step['changed']:
                info.insert(0, rgb(step['after']))
            else:
                info.insert(0, 'Unchanged' if status == 'active' else title(status))
            quiet = step['op'] == 'snow' and not step['changed']
            count += int(quiet)
            self.link(step['kind'], key, heading, ' · '.join(info), color=step['after'],
                      parent=idle if quiet else self.widget)
        if count:
            more = Gtk.Expander(label=f'Unchanged snow layers ({count})')
            more.set_child(idle)
            add(more)

        if report['events']:
            add(label('EVENTS', ['section']))
            for name, event in report['events'].items():
                age = event['age_ms']
                if age is not None:
                    status = f'{age/1000:g} s ago' if age else 'Now'
                else:
                    status = 'Other branch' if event['status'] == 'excluded' else 'Upcoming'
                self.link('event', name, title(name), _clock(event['at_ms']) + ' · ' + status)

        if report['signals']:
            add(label('SIGNALS AND INPUTS', ['section']))
            for name, node in report['signals'].items():
                op = node['op']
                if op == 'axis':
                    continue
                inputs = ', '.join(node['inputs'])
                if op == 'curve':
                    inputs = node['event'] + (' · idle' if node['idle'] else '')
                elif op == 'mix':
                    inputs += f" · {node['weight']:.0%}"
                self.link('signal', name, f"{name}   {node['value']:.3f}", title(op) + ' ← ' + inputs)
            axes = [f'{title(k)} {v:.0%}' for k, v in report['axes'].items() if k in report['signals']]
            if axes:
                self.link('defaults', None, 'Environment', ' · '.join(axes))

        if regions:
            add(label('REGIONS', ['section']))
            for region in regions:
                self.link('region', region, title(region), 'Edit mask')
