"""One local listening session shared by the GTK app, desktop and remote controls.

The durable file contains a return offer, never an instruction to autoplay. Long
loads run on a worker; Quiet and Stop invalidate them before touching players.
This module deliberately has no GTK or D-Bus dependency, so its ownership and
failure rules can be tested independently of a graphical session.
"""
import concurrent.futures
import copy
import datetime
import hashlib
import inspect
import json
import math
import os
import re
from pathlib import Path
import subprocess
import threading
import time
import traceback

import listening_hub as hub
import ambience
import audio_layers
import accessibility
import living_light
import mpv_ipc
import pixel_catalogue
import room_catalogue
import online_stations
import station_engine
import metadata_store
import play_history
import presenter
import room_arrival


class _CombinedCancel:
    """Cancel a staged player for either room cancellation or review revocation."""
    def __init__(self, room, review):
        self.room = room
        self.review = review

    def is_set(self):
        return self.room.is_set() or self.review.is_set()

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            remaining = .05 if deadline is None else min(.05, max(0, deadline - time.monotonic()))
            if remaining <= 0:
                break
            self.review.wait(remaining)
        return self.is_set()


class SessionError(ValueError):
    pass


def level(value, default=50):
    if value is None:
        return default
    if isinstance(value, bool):
        raise SessionError('Choose a level from 0 to 100')
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise SessionError('Choose a level from 0 to 100') from None
    if not math.isfinite(value) or not 0 <= value <= 100:
        raise SessionError('Choose a level from 0 to 100')
    return value


def _copy(value):
    return copy.deepcopy(value)


# Protocol 2 adds the action registry, `version` in inspect and the `subscribe` stream.
PROTOCOL_VERSION = 2
# Where Watch plays: in the main window, or popped out into its own window (the `video_placement` setting).
VIDEO_PLACEMENTS = ('window', 'popped')
# An idle subscriber receives one line per this many seconds and nothing else.
HEARTBEAT_SECONDS = 15
MAX_SUBSCRIBERS = 64


def _is_number(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        return isinstance(value, str) and math.isfinite(float(value))   # older clients send text
    except ValueError:
        return False


_ARGUMENT_KINDS = {'number': (_is_number, 'a number'), 'text': (lambda value: isinstance(value, str), 'text'),
                   'object': (lambda value: isinstance(value, dict), 'an object'),
                   'list': (lambda value: isinstance(value, list), 'a list'),
                   'bool': (lambda value: isinstance(value, bool), 'true or false')}


class Action:
    """One controller action: its handler, whether it runs at once, and its argument shape.

    `immediate` is True, False or a predicate over the arguments. Immediate actions
    run on the request thread; the others are queued behind the generation check on
    the controller worker, so Quiet and Stop invalidate them. `args` names the
    arguments whose type is checked when present; handlers check values and other keys.
    A `stream` action is served by the socket layer rather than `dispatch`.
    """
    def __init__(self, name, handler, immediate, args, stream):
        self.name, self.handler, self.immediate, self.args, self.stream = name, handler, immediate, args, stream

    def runs_immediately(self, args):
        return bool(self.immediate(args) if callable(self.immediate) else self.immediate)

    def check(self, args):
        if not isinstance(args, dict):
            raise SessionError('Session arguments must be an object')
        for field, kind in self.args.items():
            valid, words = _ARGUMENT_KINDS[kind]
            if args.get(field) is not None and not valid(args[field]):
                raise SessionError('%s: %s must be %s' % (self.name, field, words))


ACTIONS = {}


def action(name, immediate=True, args=None, stream=False):
    """Register the decorated Controller method as the handler of `name`."""
    def register(handler):
        if name in ACTIONS:
            raise RuntimeError('Listening action declared twice: ' + name)
        ACTIONS[name] = Action(name, handler, immediate, dict(args or {}), stream)
        return handler
    return register


def action_spec(name):
    spec = ACTIONS.get(name) if isinstance(name, str) else None
    if spec is None:
        raise SessionError('Unknown listening session action: ' + str(name))
    return spec


# How long a new subscriber waits for the feed thread's fresh snapshot before it
# serves the latest good revision instead. The wait holds no lock; it stays well
# inside the client's 45 s budget for a first line.
REFRESH_WAIT_SECONDS = 10


class SnapshotFeed:
    """Revisioned controller snapshots for subscribers and in-process listeners.

    Controller threads only set an event (`notify`), so a change never waits for a
    subscriber. One feed thread takes the snapshot, and a new revision exists only
    when it differs from the last one apart from the clock field `now`. Subscribers
    hold a non-blocking pipe that receives a byte per revision, so an idle
    subscriber sleeps in poll() until a change or its heartbeat.
    """
    def __init__(self, controller, limit=MAX_SUBSCRIBERS):
        self.controller = controller
        self.limit = limit
        self.session = os.urandom(8).hex()   # revisions restart with each controller process
        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._closed = False
        self._revision, self._key, self._snapshot, self._encoded = 0, None, None, None
        self._wakers = set()
        self._listeners = []
        # refresh() hands out tickets; the feed thread completes a ticket once a snapshot
        # attempt that began after it was requested has finished (successfully or not).
        self._done = threading.Condition(threading.Lock())
        self._requested = self._completed = 0
        try:
            self._publish()
        except Exception:   # no revision yet; the feed thread publishes on the next change
            pass
        controller.callbacks.append(self.notify)
        self._thread = threading.Thread(target=self._run, name='room-feed', daemon=True)
        self._thread.start()

    @property
    def closed(self):
        return self._closed

    def notify(self):
        self._dirty.set()

    def _run(self):
        while True:
            self._dirty.wait()
            if self._closed:
                return
            self._dirty.clear()
            with self._done:
                ticket = self._requested
            try:
                self._publish()
            except Exception:   # the next change publishes again
                pass
            with self._done:
                self._completed = max(self._completed, ticket)
                self._done.notify_all()

    def refresh(self, timeout=REFRESH_WAIT_SECONDS):
        """Ask the feed thread to publish the controller's current state and wait for it,
        so a new subscriber's first snapshot includes every command acknowledged before
        it subscribed. Never raises: if the snapshot fails or takes longer than `timeout`
        the latest good revision stands. Returns True when a fresh attempt finished.
        Safe from any thread, including a listener (which cannot wait for itself)."""
        if threading.current_thread() is self._thread:
            self._dirty.set()
            return False
        with self._done:
            self._requested += 1
            ticket = self._requested
        self._dirty.set()
        deadline = time.monotonic() + timeout
        with self._done:
            while self._completed < ticket and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._done.wait(remaining)
        return self._completed >= ticket

    def _publish(self):
        snapshot = self.controller.snapshot()
        key = {name: value for name, value in snapshot.items() if name != 'now'}
        with self._lock:
            if key == self._key:
                return
            try:
                encoded = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
            except (TypeError, ValueError):
                encoded = None
            self._revision += 1
            self._key, self._snapshot, self._encoded = key, snapshot, encoded
            revision, listeners = self._revision, list(self._listeners)
            # Written under the lock so release() never closes a pipe mid-write.
            for waker in self._wakers:
                try:
                    os.write(waker, b'.')
                except OSError:   # full pipe: the subscriber is already woken
                    pass
        for listener in listeners:
            try:
                listener(revision, snapshot)
            except Exception:
                pass

    def latest(self):
        """(revision, snapshot, encoded JSON or None). Callers must not change the snapshot."""
        with self._lock:
            return self._revision, self._snapshot, self._encoded

    def add_listener(self, listener):
        """Call `listener(revision, snapshot)` for each new revision, only ever on the
        feed thread (or, for the first revision, the thread that created the feed before
        any listener exists). A listener may call refresh(); it never blocks."""
        with self._lock:
            self._listeners.append(listener)

    def open(self):
        """A (read, write) pipe for one subscriber; release it with release()."""
        read, write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        with self._lock:
            if self._closed or len(self._wakers) >= self.limit:
                os.close(read)
                os.close(write)
                raise SessionError('Too many listening subscribers; close one and retry')
            self._wakers.add(write)
        return read, write

    def release(self, pipe):
        with self._lock:
            self._wakers.discard(pipe[1])
            for descriptor in pipe:
                os.close(descriptor)

    def close(self):
        with self._lock:
            self._closed = True
            for waker in self._wakers:
                try:
                    os.write(waker, b'.')
                except OSError:
                    pass
        self._dirty.set()


class Backend:
    """Small adapter to existing owned players; never adopts a random MPRIS app."""
    def __init__(self):
        self.remote = None
        self._radio_socket = None

    def layers(self):
        # One connection per player and one state.json read for the whole
        # refresh; state.json is rewritten only when the radio audio changed.
        with mpv_ipc.shared():
            return self._layers()

    def _layers(self):
        state = hub.state()
        self._radio_socket = hub.radio_socket(state)
        music = hub.radio_info(state)
        audio = hub.radio_audio_state(current=state)
        music = dict(music or {}, **audio)
        music.update(source_id=state.get('radio_source_id'), name=state.get('radio_name'),
                     url=state.get('radio_url') or state.get('radio_source_url'),
                     player=state.get('radio_socket'))   # which mpv plays: Living light samples that one
        music.setdefault('status', 'Stopped')
        if self.remote:
            import online_services
            player = next((p for p in online_services.ma_players() if p['id'] == self.remote['player_id']), None)
            if player:
                music = dict(self.remote, id='music-assistant', kind='music_assistant',
                             status={'playing': 'Playing', 'paused': 'Paused'}.get(player['state'], 'Stopped'),
                             volume=player.get('volume'), muted=False, title=self.remote.get('name', ''),
                             name=player['name'])
            else:
                music = dict(self.remote, kind='music_assistant', status='Stopped', volume=None)
        atmosphere = audio_layers.state() or dict(audio_layers.audio_settings(), status='Stopped')
        picture = ambience.state('ambience') or {'status': 'Stopped'}
        return {'music': music, 'atmosphere': atmosphere, 'picture': picture}

    def start_music(self, source, cancel):
        if source.get('kind') == 'local':
            import atmosphere_catalogue
            local = atmosphere_catalogue.source(source.get('source_id') or source.get('id'), cancel)
            source = dict(source, url=local['url'], kind='radio', mpv_options=['--loop-file=inf'])
        reference = source.get('reference') or {}
        if reference.get('provider') == 'music_assistant':
            import online_services
            if cancel.is_set():
                raise SessionError('Room entry cancelled')
            if reference.get('radio_mode') is True:
                online_services.ma_play(reference.get('uri'), reference.get('player_id'), radio_mode=True)
            else:
                online_services.ma_play(reference.get('uri'), reference.get('player_id'))
            if cancel.is_set():
                online_services.ma_command('players/cmd/stop', {'player_id': reference.get('player_id')})
                raise SessionError('Room entry cancelled')
            self.remote = dict(reference)
            if hub.radio_info():
                hub.player_command('radio', 'stop')
            return dict(source, id='music-assistant', kind='music_assistant')
        if reference.get('provider') == 'youtube':
            source = _video_source(source)
        elif source.get('reference'):
            import online_services
            source = online_services.prepare_playback(source['reference'], cancel_event=cancel)
        if cancel.is_set():
            raise SessionError('Room entry cancelled')
        kind = source.get('kind', 'radio')
        if kind == 'radio':
            kwargs = {}
            parameters = inspect.signature(hub.start_radio).parameters
            if 'cancel_event' in parameters:
                kwargs['cancel_event'] = cancel
            if 'fade_seconds' in parameters:
                kwargs['fade_seconds'] = living_light.START_FADE_SECONDS
            if 'crossover_seconds' in parameters:
                kwargs.update(self.crossover())
            options = list(source.get('mpv_options') or [])
            if source.get('reference', {}).get('provider') in TRACK_PROVIDERS:
                # Retain the completed file long enough to observe a positive
                # eof-reached property. A disappeared player is never evidence
                # that a library track finished normally.
                options.append('--keep-open=yes')
            if 'mpv_options' in parameters and options:
                kwargs['mpv_options'] = options
            if source.get('resolver') or source.get('source_id') in ('twitch-channel', 'youtube-video'):
                import shutil
                kwargs['ytdlp'] = shutil.which('yt-dlp')
                if not kwargs['ytdlp']:
                    raise SessionError('The public video resolver is unavailable')
            hub.start_radio(source, **kwargs)
            if self.remote:
                import online_services
                online_services.ma_command('players/cmd/stop', {'player_id': self.remote['player_id']})
                self.remote = None
        else:
            raise SessionError('Choose a direct radio, public video or library item for room music')
        return source

    def start_verified_music(self, source, cancel, audio_file, player_unit=None):
        reference = source.get('reference') or {}
        source = dict(source, id='jellyfin-' + reference['id'], name=reference.get('name', 'Library track'), kind='radio')
        hub.start_radio(source, cancel_event=cancel, fade_seconds=living_light.START_FADE_SECONDS,
                        mpv_options=['--keep-open=yes'], trusted_fd=audio_file.fileno(), trusted_unit=player_unit,
                        **self.crossover())
        return source

    @staticmethod
    def crossover():
        """With music playing, the new player crosses over from it for as long as the room's scene dissolves."""
        return {'crossover_seconds': living_light.CROSSFADE_SECONDS} if hub.radio_info() else {}

    def stop_owned_identity(self, player_unit):
        if not isinstance(player_unit, str) or not re.fullmatch(r'listening-hub-radio-[0-9a-f]{12}\.service', player_unit):
            raise SessionError('Invalid owned player identity')
        if not mpv_ipc.ensure_stopped(hub.run, player_unit):
            raise SessionError('Could not stop an orphaned verified player')

    def music_control(self, action, value=None):
        if self.remote:
            import online_services
            if action == 'muted':
                return
            command = {'pause': 'pause', 'play': 'play', 'stop': 'stop', 'volume': 'volume_set'}.get(action)
            if action in ('toggle', 'play-pause'):
                state = self.layers()['music'].get('status')
                command = 'pause' if state == 'Playing' else 'play'
            if action == 'mute':
                raise SessionError('Use this remote player’s volume control to mute it')
            if not command:
                raise SessionError('This remote player control is unavailable')
            args = {'player_id': self.remote['player_id']}
            if action == 'volume':
                args['volume_level'] = round(level(value))
            return online_services.ma_command('players/cmd/' + command, args)
        if action in ('pause', 'play'):
            hub.ipc(['set_property', 'pause', action == 'pause'])
        elif action in ('toggle', 'play-pause'):
            hub.ipc(['cycle', 'pause'])
        elif action == 'volume':
            hub.set_volume(str(round(level(value))), target_id='radio')
        elif action == 'mute':
            hub.mute(target_id='radio')
        elif action == 'muted':
            hub.ipc(['set_property', 'mute', bool(value)])
        elif action == 'stop':
            hub.player_command('radio', 'stop')
        elif action == 'seek':
            hub.ipc(['seek', float(value), 'relative'])
        else:
            raise SessionError('This music control is unavailable')

    def start_atmosphere(self, selection, cancel):
        kind = selection.get('kind', 'none')
        actual = None
        if kind == 'none':
            audio_layers.control('stop')
            return
        if kind == 'local':
            audio_layers.start_local(selection.get('source_id') or selection.get('id'),
                                     volume=selection.get('volume'), cancel_event=cancel,
                                     window_open=selection.get('window_open', 35))
        elif kind == 'twitch' and not selection.get('reference'):
            audio_layers.start_layer(selection.get('url'), volume=selection.get('volume'), cancel_event=cancel)
        elif kind in ('radio', 'twitch') or selection.get('reference'):
            source = dict(selection)
            if not source.get('url') and not source.get('reference'):
                source = self._direct_source(source)
            actual = audio_layers.start_source(source, volume=selection.get('volume'), cancel_event=cancel)
        else:
            raise SessionError('Choose a local sound or a public Twitch channel')
        live = audio_layers.state() or {}
        if bool(live.get('muted')) != bool(selection.get('muted')):
            audio_layers.control('mute')
        return actual

    def atmosphere_details(self):
        with mpv_ipc.shared():
            return audio_layers.media_details()

    @staticmethod
    def _direct_source(selection):
        source = next((s for s in hub.sources() if s['id'] == selection.get('source_id')), None)
        if not source or source.get('kind') != 'radio':
            raise SessionError('Choose a direct audio source')
        return dict(source, **selection)

    def atmosphere_control(self, action, value=None):
        return audio_layers.control(action, value)

    def start_chime(self, kind, room_id, level_value):
        import room_chime
        return room_chime.play(kind, room_id, level_value)

    def stop_chime(self, player):
        import room_chime
        room_chime.stop(player)

    def start_presenter(self, segment, level_value, muted):
        import presenter_audio
        return presenter_audio.play(segment['_audio_path'], level_value, muted, segment['_max_seconds'])

    def stop_presenter(self, unit):
        import presenter_audio
        presenter_audio.stop(unit)

    def presenter_control(self, unit, action, value):
        import presenter_audio
        presenter_audio.control(unit, action, value)

    def start_picture(self, settings, cancel=None):
        if cancel is not None and cancel.is_set():
            raise SessionError('Picture opening cancelled')
        if not settings.get('enabled', True):
            if ambience.state('ambience'):
                ambience.control('stop', 'ambience')
            return
        preset = next((p for p in ambience.presets() if p['id'] == settings.get('preset_id')), None)
        if preset is None and settings.get('url') and hub.valid_url(settings['url']):
            import online_services
            descriptor = online_services.preview_link(settings['url'])
            if 'picture' not in descriptor['actions']:
                raise SessionError('This link must be opened in its original service')
            preset = {'id': 'pasted-link', 'name': descriptor['name'], 'url': descriptor['url']}
        if not preset:
            raise SessionError('Picture unavailable; choose another view or sound only')
        if settings.get('still'):
            if not preset.get('still_url') or not Path(preset['still_url']).is_file():
                raise SessionError('Still artwork is unavailable for this view')
            preset = dict(preset, url=preset['still_url'], name=preset['name'] + ' · still artwork')
        kwargs = {'mode': 'ambience', 'placement': settings.get('placement', '9'),
                  'video_placement': getattr(self, '_vista_view', getattr(self, '_video_placement', 'window'))}
        if 'cancel_event' in inspect.signature(ambience.start).parameters:
            kwargs['cancel_event'] = cancel
        if 'display' in inspect.signature(ambience.start).parameters and settings.get('display'):
            kwargs['display'] = settings['display']
        result = ambience.start(preset, **kwargs)
        if settings.get('display'):
            ambience.place_on_display(settings['display'])
        return result

    def set_vista_placement(self, where):
        """The vista's placement (the shared one, except under Watch): the next opens there, one showing moves."""
        self._vista_view = where
        return ambience.place_video(where, 'ambience', strict=False)    # a standalone vista window stays put

    def picture_state(self):
        return ambience.state('ambience')

    def picture_control(self, action, value=None):
        if action == 'placement':
            return ambience.place(value, 'ambience')
        return ambience.control(action, 'ambience')

    def extra_video_control(self, action):
        if ambience.state('video'):
            ambience.control(action, 'video')

    # Watch: the video-with-sound window (ambience mode 'video'), a player beside the room, never a layer.
    def start_video(self, item, placement='here', display=None, cancel=None):
        kwargs = {'mode': 'video', 'placement': placement, 'cancel_event': cancel,
                  'video_placement': getattr(self, '_video_placement', 'window')}
        if display:
            kwargs['display'] = display
        return ambience.start(item, **kwargs)

    def set_video_placement(self, where):
        """Where the window shows Watch: the next video opens there, and a playing one moves. A standalone
        player window cannot move: refused, and nothing is recorded."""
        result = ambience.place_video(where)
        self._video_placement = where
        return result

    def seek_video(self, position):
        ambience.control('seek', 'video', position)

    def stop_video(self):
        ambience.control('stop', 'video')

    def video_state(self):
        return ambience.state('video')

    def media_details(self):
        if self.remote:
            return {}
        details = {}
        # The socket the same refresh's layers() read, so no second state.json read.
        path = self._radio_socket
        with mpv_ipc.shared():
            for key, prop in (('position', 'time-pos'), ('duration', 'duration'), ('seekable', 'seekable'),
                              ('eof_reached', 'eof-reached')):
                try:
                    details[key] = hub.ipc(['get_property', prop], timeout=.3, socket_path=path)
                except (OSError, ValueError, hub.HubError):
                    pass
        return details


TRACK_PROVIDERS = ('jellyfin', 'youtube')      # what plays as a track with an end, which a station goes on from
MAX_SKIPS = 5               # tracks in a row a station in order passes over before it says it cannot play


def _video_source(source):
    """A YouTube track as a player source. Its address is made from the id and never kept with the session."""
    reference = source['reference']
    if not isinstance(reference.get('id'), str) or not station_engine.VIDEO_ID.fullmatch(reference['id']):
        raise SessionError('Choose a YouTube video')
    return {'id': 'youtube-' + reference['id'], 'kind': 'radio', 'resolver': True, 'reference': reference,
            'url': station_engine.video_url(reference['id']),
            'name': ' — '.join(x for x in (reference.get('artist'), reference.get('name')) if x) or 'YouTube video'}


def _suggested_atmosphere(identity):
    """A room's own sound bed (a recipe's `bed`, an offline bed id), low under the music; none without one."""
    if identity:
        import atmosphere_catalogue
        sound = next((s for s in atmosphere_catalogue.SOUNDS if s['id'] == identity), None)
        if sound:
            return {'kind': 'local', 'source_id': sound['id'], 'name': sound['name'], 'volume': 15, 'muted': False,
                    'window_open': 35}
    return {'kind': 'none', 'volume': 20, 'muted': False, 'window_open': 35}


def _config_generation():
    """Changes when a library connection or a radio favourite is saved, or when the clock changes the seasonal
    rooms (which are offered, what each plays, which is featured, a subtitle for the hour), so windows reload them.

    Only stats the two files (mtime, size, inode); it never reads them. The seasonal part reads only the recipes
    and the clock (room_catalogue.seasonal_state)."""
    parts = [','.join(room_catalogue.seasonal_state())]
    for path in (Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'listening-hub' / 'connections.json',
                 hub.STATE / 'favorites.json'):
        try:
            info = path.stat()
            parts.append('%d-%d-%d' % (info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            parts.append('-')
    return ':'.join(parts)


class Controller:
    def __init__(self, backend=None, directory=None, clock=time.time, arrival_path=None):
        self.backend = backend or Backend()
        self.directory = Path(directory or hub.STATE)
        self.clock = clock
        self.lock = threading.RLock()
        self.worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-session')
        self.presenter_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-presenter')
        self.presenter_play_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-presenter-play')
        # Related music a station goes on with is asked for here, never on the start path or under the lock.
        self.more_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-station-more')
        self.more = None            # the request for it in flight (or the last that failed): see _ask_more
        stored = hub.load_json(self.directory / 'session.json', {})
        self.last_session = stored.get('last_session') if isinstance(stored, dict) else None
        # The scene opens where you are ("here"). Workspace 9 stays only when it was chosen explicitly:
        # older state stored the default without the placement_chosen mark, so that default is moved.
        self.settings = dict(placement='here', still=False, reduced_motion=False, living_light=True,
                             pause_on_disconnect=True, duck_on_call=False, headphones=False, keep_controls=False, follow_hours=True,
                             captions=None, video_placement='window')   # captions: True, False, or None to follow the system's screen reader
        self.settings.update(stored.get('settings') or {} if isinstance(stored, dict) else {})
        # Arrival: the doorway's once-only record and the chimes switch live beside the other state, not in the
        # session file, so they outlast it (see room_arrival).
        self.arrival = room_arrival.Record(arrival_path)
        self.chime_log = []
        self.chime_player = None     # the chime ringing now: {'unit', 'kind', 'until'}
        self.chime_timer = None      # an arrival chime waiting for the room's music to be heard
        if isinstance(self.backend, Backend):
            self.backend._video_placement = self.backend._vista_view = self.settings.get('video_placement', 'window')
        # Placement bookkeeping lives beside the settings, not in them (the snapshot shows settings).
        marks = stored.get('placement') if isinstance(stored, dict) and isinstance(stored.get('placement'), dict) else {}
        self.placement_chosen = bool(marks.get('chosen') or self.settings.pop('placement_chosen', False))
        self.placement_migrated = bool(marks.get('migrated'))
        if self.settings.get('placement') == '9' and not self.placement_chosen:
            self.settings['placement'] = 'here'
        # Session-wide multiplier (percent) over the Music and Ambience levels.
        # It never changes a layer's own level or mute, so the balance is kept.
        self.room_volume = 100.
        saved_volume = stored.get('room_volume') if isinstance(stored, dict) else None
        if isinstance(saved_volume, (int, float)) and not isinstance(saved_volume, bool) and 0 <= saved_volume <= 100:
            self.room_volume = float(saved_volume)
        self.last_entered_at = stored.get('last_entered_at') if isinstance(stored, dict) else None
        self.timer_ends = {}  # running wind-down / dim timers -> controller-clock end time
        self.recent = (stored.get('recent') or [])[:20] if isinstance(stored, dict) else []
        self.active = None
        self.live = {name: {'status': 'Stopped'} for name in ('music', 'atmosphere', 'picture')}
        self.errors = {}
        self.transition = None
        self.resume_offer = None
        # The outcome of the latest start (enter, Tune in, return): the window keeps a failed start's
        # card on Now, named after the room it tried, instead of reading "no room" as nothing happened.
        self.entry = None
        self.entry_before = None   # what a start replaced (offer, errors, music state), restored by Cancel
        self.video = None   # the Watch window while it is open: status, name, url, started_at, room_paused
        # Counts the controller's own changes to the video's play state (Quiet, Resume, start, stop). A
        # refresh read of the player taken before one of them is stale and never written back.
        self.video_epoch = 0
        self.generation = 0
        self.cancel = threading.Event()
        self.closed = False
        self.timer = None
        self.fade_generation = 0     # a wind-down or leaving fade; its own count, so a pause does not end it
        self.atmosphere_attempt = None   # the ambience last asked for while it has not started (Try again retries it)
        self.ducked = None
        self.duck_manual = set()
        self.policy_status = {}
        self._file_cache = {}
        self.media = {}
        self.callbacks = []
        self.lighting_timer = None
        self.lighting_generation = 0
        self.auto_advance_pending = False
        self.heard_sources = []   # the sources a station that plays in order has played in this run, the current one last
        self.skipped = []         # tracks the running station passed over: [{'name', 'reason'}]
        self.eof_attempted = None
        self.reconnect_attempted = False
        self.playing_since = None
        self.atmosphere_generation = 0
        self.atmosphere_eof_attempted = None
        self.atmosphere_pending = False
        self.program = None
        self.presenter = presenter.Presenter(clock=clock)
        # One ticket per upcoming slot: {'state': pending|ready|dropped, 'segment': ...}.
        self.presenter_slot = None
        self.presenter_slot_pending = False
        self.presenter_ends = 0  # verified track ends since the station was tuned; skips never count
        self.presenter_unit = None
        self.presenter_caption = None   # {'text', 'room_id'} of the segment audible now; set and cleared with presenter_unit
        self._scenes = (0., None)       # (when, the described rooms), see _scenes_now
        self._screen_reader = None      # the last system screen reader state seen by poll_policy
        self.presenter_pause = threading.Condition()
        self.presenter_paused = False
        self.presenter_remaining = 0.
        self._music_position_item = None
        self._music_position = 0.
        self._music_position_at = self.clock()
        self.strict_pending = None
        self.verified_audio = None
        self.verified_record = None
        self.verified_digest = None
        self.pending_revocation_stop = None
        self.metadata_store = metadata_store.MetadataStore(self.directory / 'metadata.sqlite3')
        self.metadata_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-metadata')
        self.analysis_worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='room-analysis')
        self.metadata_jobs = {}
        self.station_history = (stored.get('station_history') or [])[:20] if isinstance(stored, dict) else []
        self.station_memory = (stored.get('station_memory') or {}) if isinstance(stored, dict) and isinstance(stored.get('station_memory') or {}, dict) else {}
        # Who picked each play (play_history): its own file, built once from the station history above.
        self.history = play_history.load(self.directory, self.station_history,
                                         lambda track: station_engine.may_leave({'reference': track}))
        self.history_revision = 0
        self.history_view = None   # what the snapshot shows of the history; rebuilt when it changes
        # Whose run the music is. Neither is stored: a restart starts nothing by itself (Return and Resume add no
        # play), so a restart ends a guest's run and the next start decides again.
        self.guest_run = None      # {'by': client name or None} while the music is a run that came over the link
        self.run_mark = 'station'  # the mark a queue's following items take in the listener's own run
        self._migrate_recipe_placement()
        self.recovery_blocked = False
        self.verified_units = []
        marker_path = self.directory / 'verified-playback.json'
        try:
            with marker_path.open('rb') as marker_file:
                raw_marker = marker_file.read(65537)
            if len(raw_marker) > 65536:
                raise ValueError('Recovery marker is too large')
            saved_units = json.loads(raw_marker)
            if not isinstance(saved_units, list) or len(saved_units) > 20:
                raise ValueError('Invalid recovery marker')
            seen = set()
            for entry in saved_units:
                if (not isinstance(entry, dict) or set(entry) != {'unit', 'origin', 'item_id', 'audio_sha256'}
                        or not isinstance(entry['unit'], str)
                        or not re.fullmatch(r'listening-hub-radio-[0-9a-f]{12}\.service', entry['unit'])
                        or entry['unit'] in seen):
                    raise ValueError('Invalid recovery marker')
                metadata_store._key(entry['origin'], entry['item_id'], entry['audio_sha256'])
                seen.add(entry['unit'])
            self.verified_units = saved_units
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self.recovery_blocked = True
            self.errors['music'] = 'Verified playback recovery marker is unreadable or invalid'
        if self.verified_units:
            self.worker.submit(self._recover_verified_players)

    def _save_verified_units(self):
        hub.save_json(self.directory / 'verified-playback.json', self.verified_units)

    def _recover_verified_players(self, entries=None):
        for entry in list(self.verified_units if entries is None else entries):
            try:
                self.backend.stop_owned_identity(entry['unit'])
            except (OSError, ValueError, hub.HubError):
                with self.lock:
                    self.recovery_blocked = True
                    self.errors['music'] = 'Could not stop an orphaned verified player'
                continue
            with self.lock:
                if entry in self.verified_units:
                    previous = list(self.verified_units)
                    self.verified_units.remove(entry)
                    try:
                        self._save_verified_units()
                    except (OSError, ValueError):
                        self.verified_units = previous
                        self.recovery_blocked = True
                        self.errors['music'] = 'Could not update verified playback recovery marker'



    def _check_pending_review(self):
        pending = self.strict_pending
        if pending:
            current = self.metadata_store.inspect(*pending['record'], pending['digest'])
            if not current or (current.get('review') or {}).get('classification') != 'instrumental':
                pending['event'].set()
        if self.verified_record and self.verified_digest:
            current = self.metadata_store.inspect(*self.verified_record, self.verified_digest)
            if not current or (current.get('review') or {}).get('classification') != 'instrumental':
                target, expected = self.verified_record, self.generation
                marker = (expected, target, self.verified_digest)
                if self.pending_revocation_stop == marker or self.closed:
                    return
                self.pending_revocation_stop = marker
                def stop_revoked():
                    with self.lock:
                        if expected != self.generation or self.verified_record != target or self.verified_digest != marker[2]:
                            return
                    try:
                        self.backend.music_control('stop')
                    finally:
                        with self.lock:
                            if expected == self.generation and self.verified_record == target and self.verified_digest == marker[2]:
                                if self.verified_audio:
                                    self.verified_audio.close()
                                self.verified_audio = None
                                self.verified_record = None
                                self.verified_digest = None
                                self.program = None
                                self.errors['music'] = 'Instrumental review revoked or recording changed'
                        self._changed()
                self.worker.submit(stop_revoked)

    def _metadata_observe(self, *args, **kwargs):
        with self.lock:
            result = self.metadata_store.observe(*args, **kwargs)
            self._check_pending_review()
            return result

    def _metadata_cached(self, item):
        if not isinstance(item, dict) or item.get('provider') != 'jellyfin' or item.get('type') != 'Audio':
            return None
        try:
            import metadata_pipeline
            return self.metadata_store.current(metadata_pipeline.library_origin(), item.get('id'))
        except (ValueError, OSError, RuntimeError, ImportError):
            return None

    def _metadata_needs_refresh(self, item):
        record = self._metadata_cached(item)
        if not record:
            return True
        try:
            age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(record['updated_at'])
            return age.total_seconds() > 7 * 86400
        except (ValueError, KeyError, TypeError):
            return True

    def _schedule_analysis(self, candidates):
        for candidate in candidates[:8]:
            if station_engine.instrumental_score(self._metadata_cached(candidate)) is None:
                with self.lock:
                    pending = any(job['kind'] == 'analyze' and job['status'] in ('queued', 'running') and job.get('_item_id') == candidate.get('id') for job in self.metadata_jobs.values())
                if not pending:
                    try:
                        self._metadata_job('analyze', {'reference': candidate})
                    except (ValueError, ImportError):
                        break

    def _metadata_job(self, kind, args):
        import metadata_pipeline
        with self.lock:
            if sum(j['status'] in ('queued', 'running') for j in self.metadata_jobs.values()) >= 20:
                raise SessionError('Too many metadata jobs')
            job_id = hashlib.sha256(os.urandom(32)).hexdigest()[:16]
            event = threading.Event()
            job = {'job_id': job_id, 'kind': kind, 'status': 'queued', 'message': '', '_cancel': event, '_item_id': (args.get('reference') or {}).get('id') if isinstance(args.get('reference'), dict) else None, '_record': (args.get('origin'), args.get('item_id')) if kind == 'review' else None}
            self.metadata_jobs[job_id] = job
            while len(self.metadata_jobs) > 100:
                oldest = next((key for key, value in self.metadata_jobs.items() if value['status'] not in ('queued', 'running')), None)
                if oldest is None:
                    break
                del self.metadata_jobs[oldest]
        def work():
            with self.lock:
                job['status'] = 'running'
            try:
                if event.is_set() or self.closed:
                    raise InterruptedError()
                if kind == 'enrich':
                    reference = args.get('reference')
                    if not isinstance(reference, dict) or reference.get('provider') != 'jellyfin' or reference.get('type') != 'Audio':
                        raise ValueError('Choose a library audio item')
                    observation = metadata_pipeline.collect_jellyfin(reference, cancel_event=event)
                    if event.is_set() or self.closed:
                        raise InterruptedError()
                    self._metadata_observe(observation['origin'], observation['item_id'], None,
                                                observation.get('identities'), observation.get('features'), observation.get('revision'))
                elif kind in ('match', 'analyze'):
                    reference = args.get('reference')
                    if not isinstance(reference, dict) or reference.get('provider') != 'jellyfin' or reference.get('type') != 'Audio':
                        raise ValueError('Choose a library audio item')
                    origin = metadata_pipeline.library_origin()
                    observation = metadata_pipeline.collect_jellyfin(reference, cancel_event=event)
                    if origin != observation['origin']:
                        raise ValueError('Library changed')
                    if kind == 'match':
                        if args.get('method', 'musicbrainz') == 'acoustid':
                            client_key = metadata_pipeline.acoustid_client_key()
                            if not client_key:
                                raise SessionError('Configure an AcoustID application key first')
                            fingerprint = metadata_pipeline.chromaprint_jellyfin(reference, cancel_event=event)
                            candidates = metadata_pipeline.acoustid_lookup(fingerprint['fingerprint'], fingerprint['duration'], client_key, cancel_event=event)
                        elif args.get('method', 'musicbrainz') == 'musicbrainz':
                            candidates = metadata_pipeline.musicbrainz_search(reference, cancel_event=event)
                        else:
                            raise ValueError('Unknown matching method')
                        if event.is_set() or self.closed:
                            raise InterruptedError()
                        candidates = [{'provider': x['provider'], 'provider_id': str(x['provider_id'])[:80],
                                       'title': (hub.clean(str(x.get('title') or ''))[:200] if not any(c in str(x.get('title') or '') for c in ('/', chr(92))) else 'Recording candidate'), 'status': 'candidate'}
                                      for x in candidates[:20] if isinstance(x, dict) and x.get('provider') in ('MusicBrainz', 'AcoustID') and isinstance(x.get('provider_id'), str)]
                        self._metadata_observe(origin, observation['item_id'], None, observation.get('identities'), observation.get('features'), observation.get('revision'))
                        with self.lock:
                            job['_record'] = (origin, observation['item_id'])
                            job['_revision'] = observation.get('revision')
                            job['result'] = {'candidates': candidates}
                    else:
                        result = metadata_pipeline.classify_jellyfin(reference, cancel_event=event)
                        if event.is_set() or self.closed:
                            raise InterruptedError()
                        if not isinstance(result, dict):
                            raise ValueError('Invalid analysis')
                        if not result.get('audio_sha256'):
                            self._metadata_observe(origin, observation['item_id'], None, observation.get('identities'), observation.get('features'), observation.get('revision'))
                            self.metadata_store.observe_unbound(origin, observation['item_id'], result.get('features', []))
                            with self.lock:
                                job['result'] = {'features': result.get('features', []), 'binding': 'unknown'}
                        else:
                            if not result.get('revision') or result['revision'] != observation.get('revision') or result.get('origin') != origin or origin != metadata_pipeline.library_origin():
                                raise ValueError('Recording changed during analysis')
                            current = self.metadata_store.inspect(origin, observation['item_id'], result['audio_sha256'])
                            if not current:
                                self._metadata_observe(origin, observation['item_id'], result['audio_sha256'], observation.get('identities'), observation.get('features', []) + result.get('features', []), result['revision'])
                            else:
                                self._metadata_observe(origin, observation['item_id'], result['audio_sha256'], current['identities'], [x for x in current['features'] if not (x.get('provider') == 'Essentia MTG' and x.get('name') in ('instrumental score', 'voice score'))] + result.get('features', []), result['revision'])
                            with self.lock:
                                job['result'] = {'features': result.get('features', []), 'binding': 'audio_sha256'}
                else:
                    origin, item_id = args.get('origin'), args.get('item_id')
                    if origin != metadata_pipeline.library_origin():
                        raise ValueError('Library changed')
                    reference = {'provider': 'jellyfin', 'id': item_id, 'type': 'Audio'}
                    before = metadata_pipeline.collect_jellyfin(reference, cancel_event=event)
                    digest = metadata_pipeline.fingerprint_jellyfin(reference, cancel_event=event)
                    after = metadata_pipeline.collect_jellyfin(reference, cancel_event=event)
                    if event.is_set() or self.closed:
                        raise InterruptedError()
                    if before['origin'] != origin or after['origin'] != origin or not before.get('revision') or before.get('revision') != after.get('revision'):
                        raise ValueError('Recording changed')
                    with self.lock:
                        if event.is_set() or self.closed:
                            raise InterruptedError()
                        self._metadata_observe(origin, item_id, digest, after.get('identities'), after.get('features'), after.get('revision'))
                        self.metadata_store.review(origin, item_id, digest, args.get('classification'), args.get('reviewer'))
                        self._check_pending_review()
                with self.lock:
                    if kind in ('enrich', 'analyze') and self.program:
                        self.program.retune()
                    job.update(status='completed', message='Metadata updated')
                    if (kind == 'enrich' and self.program and self.program.station['preferences'].get('speech') == 'Likely instrumental'
                            and any(x.get('id') == args.get('reference', {}).get('id') for x in self.program.candidates[:8])):
                        self._schedule_analysis([args['reference']])
            except Exception:
                with self.lock:
                    job.update(status='cancelled' if event.is_set() or self.closed else 'failed',
                               message='Metadata job cancelled' if event.is_set() or self.closed else ('Analysis unavailable; configure a supported classifier and model' if kind == 'analyze' else 'Metadata job failed; check the library connection and current recording'))
            self._changed()
        (self.analysis_worker if kind == 'analyze' else self.metadata_worker).submit(work)
        return {'accepted': True, 'job_id': job_id}

    def _persist(self):
        hub.save_json(self.directory / 'session.json', {'version': 1, 'last_session': self.last_session,
                       'settings': self.settings, 'recent': self.recent, 'station_history': self.station_history,
                       'station_memory': self.station_memory, 'room_volume': self.room_volume,
                       'last_entered_at': self.last_entered_at,
                       'placement': {'chosen': self.placement_chosen, 'migrated': self.placement_migrated}})

    def _history_changed(self):
        """Called with the lock held, after the plays or the taste changed: on disk before the action answers."""
        self.history_revision += 1
        self.history_view = None
        self.history.save()

    def _history_view(self):
        """The snapshot's `history`: the window draws History, the taste and "From what I chose" from it, so
        showing them asks the session nothing."""
        if self.history_view is None:
            taste = self.history.taste()
            self.history_view = {'revision': self.history_revision, 'total': len(self.history.plays),
                                 'plays': self.history.listing(200)['plays'], 'artists': taste['artists'],
                                 'from_chosen': taste['from_chosen'][:12], 'counts': taste['counts']}
        return self.history_view

    def _starter(self, args, recipe):
        """Who picks the item this request starts (docs/plans/listening-room-history.md, Decisions 2 and 3):
        None for no new play, else {'who': 'listener'|'guest'|'follow'|'queued', 'mark', 'by'}."""
        if '_play' in args:
            return args['_play']
        if args.get('link') is True:
            # Over the desktop link: someone else's, whatever else the request says.
            return {'who': 'guest', 'by': play_history.client_name(args.get('client'))}
        named = isinstance(args.get('music'), dict) and not (recipe.get('music') or {}).get('station')
        # The listener named the item, or started a station or entered a room whose programme picks the music.
        return {'who': 'listener', 'mark': 'chosen' if named else 'station'}

    def _record_play(self, recipe, starter):
        """Called with the lock held, when a start has committed and its music sounds."""
        music = recipe.get('music') or {}
        if not starter or music.get('source_id') in (None, 'none', 'silence') and not music.get('reference') and not music.get('url'):
            return
        by = None
        if starter['who'] == 'guest':
            self.guest_run, mark, by = {'by': starter.get('by')}, 'someone_else', starter.get('by')
        elif starter['who'] == 'listener':
            self.guest_run, mark = None, starter['mark']
            self.run_mark = mark
        elif starter['who'] == 'queued':     # an item the listener queued with Play next
            mark = 'chosen'
        elif self.guest_run:                 # what follows in a guest's run, whoever pressed Next
            mark, by = 'someone_else', self.guest_run['by']
        else:
            mark = starter.get('mark') or self.run_mark
        self.history.record(play_history.describe(music, station_engine.may_leave(music)), mark, self.clock(), by=by)
        self._history_changed()

    def _migrate_recipe_placement(self):
        """Once, when no placement was ever chosen: the last room and saved rooms recorded while workspace 9
        was the implicit default open Here too. A placement chosen later (explicitly) is kept."""
        if self.placement_chosen or self.placement_migrated:
            return

        def moved(recipe):
            picture = recipe.get('picture') if isinstance(recipe, dict) else None
            if isinstance(picture, dict) and picture.get('placement') == '9':
                picture['placement'] = 'here'
                return True
            return False
        try:
            last = moved(self.last_session)
            variants = hub.load_json(self.directory / 'room-variants.json', [])
            if isinstance(variants, list) and [v for v in variants if moved(v)]:
                hub.save_json(self.directory / 'room-variants.json', variants)
            self.placement_migrated = True
            if last or (self.directory / 'session.json').exists():
                self._persist()
        except (OSError, ValueError):
            pass   # the default stays Here; the recipes are moved on the next start

    def _timers(self):
        timers = dict(self.timer_ends)
        offer = self.resume_offer
        if offer and not offer.get('ready'):
            timers['break'] = offer['ready_at']
        return timers

    # ---- arrival: the doorway's record and the chimes ----------------------------------------

    CHIME_LOG = 50
    ARRIVAL_EARLY_SECONDS = .45   # with no music to wait for, the chime rings while the room's music is starting

    def doorway_state(self):
        """pending, shown, entered or dismissed. A state in use before the doorway existed (a saved session or last
        room, no record) is dismissed: the doorway is for a first launch only."""
        state = self.arrival.doorway or 'pending'
        if state == 'pending' and (self.last_session or self.last_entered_at):
            return 'dismissed'
        return state

    def arrival_status(self):
        return {'doorway': {'state': self.doorway_state()},
                'chimes': {'enabled': bool(self.arrival.chimes), 'log': _copy(self.chime_log)}}

    def mark_doorway(self, state):
        with self.lock:
            self.arrival.mark(state)
        self._changed()

    def _silence_chimes(self):
        """A new room, Stop or a timer change ends a chime that is still ringing, and any waiting for its turn.
        Callers may hold the lock (Stop is urgent): the player is only taken here, and stopped on its own thread."""
        timer, self.chime_timer = self.chime_timer, None
        if timer:
            timer.cancel()
        player, self.chime_player = self.chime_player, None
        stop = getattr(self.backend, 'stop_chime', None)
        if player and stop and player['until'] > time.monotonic():
            def end():
                try:
                    stop(player['unit'])
                except (OSError, ValueError, hub.HubError, subprocess.SubprocessError):
                    pass
            threading.Thread(target=end, daemon=True, name='room-chime-stop').start()

    def _ring(self, kind, room_id, recipe, generation=None):
        """Ring one chime, or say why not: the log gets one entry either way. The chime is never louder than the
        room volume allows and is silent when the room volume is 0 or the music is muted (never rung later).
        The room volume, the music layer's level and its mute are read now, not when the entry began."""
        started = self.clock()
        reason, level, player = '', 0., None
        with self.lock:
            if generation is not None and (generation != self.generation or self.closed):
                return
            music = (self.active['music'] if self.active is recipe else recipe.get('music')) or {}
            live = self.live.get('music') or {}
            muted = bool(music.get('muted') or (live.get('status') == 'Playing' and live.get('muted')))
            volume = music.get('volume', 50)
            if not self.arrival.chimes:
                reason = 'chimes are off'
            elif self.room_volume <= 0:
                reason = 'the room volume is 0'
            elif muted or not volume:
                reason = 'the music is muted'
            elif getattr(self.backend, 'start_chime', None) is None:
                reason = 'sound is unavailable'
            else:
                level = int(min(1., self.room_volume / 100. * float(volume) / 100.) * 1000) / 1000.
                self._silence_chimes()
        if not reason:
            try:
                player = self.backend.start_chime(kind, room_id, level)     # outside the lock: it runs systemd-run
            except (OSError, ValueError, hub.HubError, subprocess.SubprocessError) as error:
                reason, level = str(error) or 'the chime could not start', 0.
        stale = None
        with self.lock:
            seconds = float((player or {}).get('duration') or 0.)
            if player and generation is not None and (generation != self.generation or self.closed):
                stale = player            # the room changed while it was starting: it is logged, then ended at once
            elif player:
                self.chime_player = {'unit': player, 'kind': kind, 'until': time.monotonic() + seconds}
            self.chime_log.append({'kind': kind, 'room': room_id or '', 'outcome': 'played' if player else 'skipped',
                                   'reason': reason, 'level': level if player else 0., 'started': started,
                                   'duration': seconds})
            del self.chime_log[:-self.CHIME_LOG]
        if stale is not None:
            try:
                self.backend.stop_chime(stale)
            except (OSError, ValueError, hub.HubError, subprocess.SubprocessError, AttributeError):
                pass
        self._changed()

    def _ring_when_music_starts(self, recipe, generation):
        """Nothing was playing, so there is no crossover to wait for: ring a moment after entering, if the entry is
        still the current one (the room's music is starting under it)."""
        def ring():
            self._ring('arrival', recipe.get('room_id'), recipe, generation)
        timer = threading.Timer(self.ARRIVAL_EARLY_SECONDS, ring)
        timer.daemon = True
        with self.lock:
            if generation == self.generation:
                self.chime_timer = timer
                timer.start()

    def _effective(self, value):
        """Level a player receives: the layer's own level scaled by room volume."""
        if self.room_volume >= 100 or value is None:
            return value
        return value * self.room_volume / 100

    def _scaled(self, selection):
        if self.room_volume >= 100 or selection.get('volume') is None:
            return selection
        return dict(selection, volume=self._effective(selection['volume']))

    def _level_of(self, name, live_volume):
        """The layer's own level behind a player volume that room volume has scaled."""
        if live_volume is None or self.room_volume >= 100:
            return live_volume
        stored = ((self.active or {}).get(name) or {}).get('volume')
        if stored is not None and abs(live_volume - self._effective(stored)) < 1:
            return stored
        if self.room_volume <= 0:
            return stored if stored is not None else live_volume
        return min(100., live_volume * 100 / self.room_volume)

    def set_room_volume(self, value=None, delta=None):
        """Change the multiplier only; layer levels, mutes and epochs stay untouched."""
        with self.lock:
            if value is None:
                if delta is None:
                    raise SessionError('Choose a room volume from 0 to 100')
                if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not math.isfinite(delta):
                    raise SessionError('Choose a room volume change such as +5')
                value = max(0., min(100., self.room_volume + delta))
            self.room_volume = level(value)
            if self.active:
                self.active['room_volume'] = self.room_volume
                self.last_session = _copy(self.active)
            self._persist()
            live = _copy(self.live)
            for name in ('music', 'atmosphere'):
                if (live.get(name) or {}).get('status') not in ('Playing', 'Paused'):
                    continue
                stored = ((self.active or {}).get(name) or {}).get('volume')
                if stored is None:
                    continue
                duck = (self.ducked or {}).get(name)
                if duck and duck['identity'] == self._layer_identity(name):
                    duck['volume'] = self._effective(stored)
                    target = duck['volume'] * .2
                else:
                    target = self._effective(stored)
                control = self.backend.music_control if name == 'music' else self.backend.atmosphere_control
                try:
                    control('volume', target)
                except (OSError, ValueError, hub.HubError) as error:
                    self.errors[name] = str(error)
                else:
                    self.live[name]['volume'] = target
        self._changed()
        return {'message': 'Room volume set', 'room_volume': self.room_volume}

    def stations(self):
        values = hub.load_json(self.directory / 'stations.json', [])
        result = []
        for value in values if isinstance(values, list) else []:
            try:
                result.append(station_engine.normalize(value))
            except (ValueError, TypeError):
                continue
        return result

    def online(self):
        """The stations the service keeps, as the desktop link last copied them (online_stations); None before that."""
        return self._cached_file(online_stations.FILE, lambda: online_stations.load(self.directory))

    def _online_view(self):
        online = self.online()
        if online is None:
            return None
        seen = self._cached_file(online_stations.SEEN, lambda: hub.load_json(self.directory / online_stations.SEEN, []))
        local = {station['id'] for station in self._cached_file('stations.json', self.stations)}
        view = online_stations.index(online, set(x for x in seen if isinstance(x, str)) if isinstance(seen, list) else set())
        view['items'] = [item for item in view['items'] if item['id'] not in local]
        return view

    def _find_station(self, identity):
        """A saved station, this desktop's own or one the service keeps, or None."""
        return next((s for s in self.stations() if s['id'] == identity), None) or next(
            (_copy(entry['station']) for entry in (self.online() or {}).get('stations') or []
             if entry['station']['id'] == identity), None)

    def _online_seen(self, identity):
        """An online station was opened or played: it is no longer New. Ids the service no longer lists are let go."""
        ids = [entry['station']['id'] for entry in (self.online() or {}).get('stations') or []]
        if identity not in ids:
            return
        seen = hub.load_json(self.directory / online_stations.SEEN, [])
        seen = seen if isinstance(seen, list) else []
        if identity not in seen:
            hub.save_json(self.directory / online_stations.SEEN, [x for x in seen if x in ids] + [identity])

    def variants(self):
        values = hub.load_json(self.directory / 'room-variants.json', [])
        return [v for v in values if isinstance(v, dict) and isinstance(v.get('id'), str)
                and isinstance(v.get('name'), str) and isinstance(v.get('music'), dict)] if isinstance(values, list) else []

    def _cached_file(self, name, load):
        """`load()` for a saved file, re-reading only after the file changed.

        The key is mtime, size and inode (saves replace the file atomically). A
        file modified within the last two seconds is not trusted yet, because
        mtime is coarse; it is read again until it has settled.
        """
        try:
            info = (self.directory / name).stat()
            key = (info.st_mtime_ns, info.st_size, info.st_ino)
        except OSError:
            key = None
        cached = self._file_cache.get(name)
        if cached and cached[0] == key and cached[1]:
            return cached[2]
        value = load()
        self._file_cache[name] = (key, key is None or time.time_ns() - key[0] > 2_000_000_000, value)
        return value

    def _speech_layer(self):
        """The presenter's audible layer: Playing or Paused while a slot speaks, else Stopped."""
        status = 'Stopped' if not self.presenter_unit else 'Paused' if self.presenter_paused else 'Playing'
        return {'status': status, 'volume': self.presenter.level, 'muted': self.presenter.muted}

    def _scenes_now(self):
        """The described rooms (accessibility.describe), looked up at most every few seconds and again after a room change."""
        when, found = self._scenes
        if found is None or time.monotonic() - when > 5:
            try:
                found = [accessibility.describe(room) for room in room_catalogue.rooms()]
            except Exception:
                found = found or []
            self._scenes = (time.monotonic(), found)
        return found

    def _accessibility(self):
        """inspect's `accessibility`: the scene on Now, every room's description, the captions (the caption text only
        while the setting allows it)."""
        active = self.active
        scene = None
        if active:
            scenes = self._scenes_now()
            scene = next((s for s in scenes if s['room_id'] and s['room_id'] == active.get('room_id')), None)
            view = pixel_catalogue.for_picture(active.get('picture'))
            if view:
                scene = {'room_id': active.get('room_id'), 'name': view['name'],
                         'description': view['description'], 'source': 'authored'}
            if scene is None:
                scene = {'room_id': active.get('room_id'), 'name': active.get('name'),
                         'description': accessibility.fallback(active.get('name')), 'source': 'fallback'}
        caption = self.presenter_caption
        return {'scene': dict(scene) if scene else None, 'scenes': [dict(s) for s in self._scenes_now()],
                'captions': accessibility.captions_state(self.settings.get('captions'),
                                                         caption['text'] if caption else None,
                                                         caption['room_id'] if caption else None)}

    def snapshot(self):
        with self.lock:
            active_station = (self.program.station if self.program else ((self.active or {}).get('music', {}).get('station') or {}))
            snapshot = _copy({'active': self.active, 'last_session': self.last_session,
                          'variants': self._cached_file('room-variants.json', self.variants), 'layers': dict(self.live, speech=self._speech_layer()), 'settings': self.settings,
                          'recent': self.recent, 'resume_offer': self.resume_offer, 'entry': self.entry, 'video': self.video,
                          'history': self._history_view(),
                          'transition': self.transition, 'errors': self.errors,
                          'media': self.media, 'audio_policy': self.policy_status,
                          'room_volume': self.room_volume, 'last_entered_at': self.last_entered_at,
                          'now': self.clock(), 'timers': self._timers(),
                          'attempts': {'atmosphere': {key: self.atmosphere_attempt.get(key) for key in ('name', 'kind')}}
                                      if self.atmosphere_attempt else {},
                          'levels': {name: self._level_of(name, (self.live.get(name) or {}).get('volume'))
                                     for name in ('music', 'atmosphere')},
                          'stations': self._cached_file('stations.json', self.stations),
                          'online_stations': self._online_view(),
                          'station_recent': self.station_history,
                          'station_learned': {key: bool(value.get('liked_artists') or value.get('disliked'))
                                              for key, value in self.station_memory.items() if isinstance(value, dict)},
                          'presenter': self.presenter.snapshot(active_station, ready=bool(self.presenter_slot and self.presenter_slot['state'] == 'ready')),
                          'config_generation': _config_generation(),
                          'accessibility': self._accessibility(),
                          'station': ({'definition': self.program.station, 'upcoming': ([self.program.override] if self.program.override else []) + self.program.queue,
                                       'recent': self.program.recent,
                                       'current': (self.active or {}).get('music', {}).get('reference'),
                                       'explanation': self.program.explain(self.program.recent[-1]) if self.program.recent else [],
                                       'hold': self.program.hold, 'skipped': self.skipped,
                                       'current_index': self.program.source_of((self.active or {}).get('music', {}).get('reference')),
                                       'heard': self.heard_sources,
                                       'can_next': self.program.can_next(),
                                       'can_previous': False} if self.program else
                                      ({'definition': self.active['music']['station'], 'upcoming': [],
                                        'recent': [], 'current': self.active['music'].get('reference'),
                                        'can_next': False, 'can_previous': False, 'hold': False}
                                       if self.active and self.active.get('music', {}).get('station') else None))})
            snapshot['living_light'] = living_light.inspect_status(snapshot)
            snapshot['arrival'] = self.arrival_status()
            snapshot['settings']['arrival_chimes'] = snapshot['arrival']['chimes']['enabled']
            return snapshot

    def _changed(self):
        for callback in self.callbacks:
            try:
                callback()
            except Exception:
                pass

    def refresh(self):
        """Called off UI/D-Bus threads. Snapshot readers never wait for IPC."""
        if self.closed:
            return
        observed_generation = self.generation
        self._refresh_video()
        try:
            layers = self.backend.layers()
            previous_status = (self.live.get('music') or {}).get('status')
            music = layers.get('music') or {}
            with self.lock:
                if observed_generation != self.generation:
                    return
                if music.get('status') == 'Playing':
                    if self.playing_since is None:
                        self.playing_since = self.clock()
                    elif self.clock() - self.playing_since >= 60:
                        self.reconnect_attempted = False
                else:
                    self.playing_since = None
            selected = (self.active or {}).get('music') or {}
            if music.get('status') != 'Stopped' and selected.get('reference', {}).get('provider') in TRACK_PROVIDERS:
                queue = selected.get('queue') or []
                index = selected.get('queue_index', 0)
                track = queue[index] if isinstance(index, int) and 0 <= index < len(queue) else selected['reference']
                music.update(title=track.get('name') or music.get('title'), artist=track.get('artist', ''),
                             album=track.get('album', ''), station='')
            elif music.get('kind') != 'music_assistant':
                music['station'] = music.get('name') or music.get('artist', '')
                # The original radio adapter uses artist for the station name;
                # it is not evidence identifying the artist of a recording.
                if music.get('artist') == music.get('station'):
                    music['artist'] = ''
            with self.lock:
                if observed_generation != self.generation:
                    return
                self.live = layers
            if hasattr(self.backend, 'media_details') and self.active:
                details = self.backend.media_details()
            else:
                details = {}
            with self.lock:
                if observed_generation != self.generation:
                    return
                self.media = details
                selected = (self.active or {}).get('music') or {}
                reference = selected.get('reference') or {}
                music_layer = self.live.get('music') or {}
                if reference:
                    item_identity = reference.get('id') or reference.get('name')
                    music_layer['item'] = item_identity
                    music_layer['id'] = reference.get('id')
                    music_layer['name'] = reference.get('name') or music_layer.get('name')
                item_identity = reference.get('id') or reference.get('name') or music_layer.get('source_id')
                if item_identity != self._music_position_item:
                    self._music_position_item, self._music_position = item_identity, 0.
                    self._music_position_at = self.clock()
                if isinstance(details.get('position'), (int, float)):
                    self._music_position = max(self._music_position, float(details['position']))
                elif music_layer.get('status') == 'Playing':
                    self._music_position = max(self._music_position, self.clock() - self._music_position_at)
                music_layer['position'] = self._music_position
            atmosphere = (self.active or {}).get('atmosphere') or {}
            atmosphere_queue = atmosphere.get('queue') or []
            atmosphere_index = atmosphere.get('queue_index', 0)
            if isinstance(atmosphere_index, int) and 'atmosphere' in layers:
                layers['atmosphere']['can_next'] = atmosphere_index + 1 < len(atmosphere_queue) and not self.atmosphere_pending
            if atmosphere.get('reference', {}).get('provider') == 'jellyfin' and hasattr(self.backend, 'atmosphere_details'):
                details = self.backend.atmosphere_details()
                with self.lock:
                    identity = (atmosphere.get('source_id'), atmosphere.get('queue_index', 0))
                    if (details.get('eof_reached') is True and observed_generation == self.generation
                            and (layers.get('atmosphere') or {}).get('source_id') == identity[0]
                            and not self.transition and not self.resume_offer and not self.atmosphere_pending
                            and identity != self.atmosphere_eof_attempted):
                        self.atmosphere_eof_attempted = identity
                        self._atmosphere_next(automatic=True)
            with self.lock:
                selected = (self.active or {}).get('music') or {}
                queue = selected.get('queue') or []
                if (selected.get('station') and previous_status == 'Playing'
                        and music.get('status') == 'Stopped' and observed_generation == self.generation
                        and self.media.get('eof_reached') is not True
                        and not self.transition and not self.resume_offer and not self.reconnect_attempted):
                    self.reconnect_attempted = True
                    recipe = _copy(self.active)
                    recipe['music']['_station_continuation'] = True
                    recipe['music']['_station_reconnect'] = True
                    recipe['music']['position'] = 0
                    # A station in order that cannot reconnect goes on to its next track.
                    ordered = _copy(self.program) if self.program and station_engine.in_order(self.program.station) else None
                    self.enter({'recipe': recipe, '_automatic': True, '_request_generation': observed_generation, '_play': None,
                                **({'_program_next': ordered} if ordered else {})})
                    return
                eof_identity = (layers.get('music', {}).get('source_id'),
                                selected.get('queue_index', 0), repr(selected.get('reference')))
                if (self.media.get('eof_reached') is True
                        and selected.get('reference', {}).get('provider') in TRACK_PROVIDERS
                        and layers.get('music', {}).get('source_id') == selected.get('source_id')
                        and observed_generation == self.generation
                        and (self.program is not None or int(selected.get('queue_index', 0)) + 1 < len(queue))
                        and eof_identity != self.eof_attempted
                        and not self.transition and not self.resume_offer and not self.auto_advance_pending):
                    self.auto_advance_pending = True
                    self.eof_attempted = eof_identity
                    self._presenter_then_next(observed_generation)
        except (OSError, ValueError, hub.HubError) as error:
            with self.lock:
                self.errors['refresh'] = str(error)
        with self.lock:
            if self.resume_offer and not self.resume_offer.get('ready'):
                if self.clock() >= self.resume_offer['ready_at']:
                    self.resume_offer['ready'] = True
        self._changed()

    def recipe(self, args):
        identity = args.get('variant_id') or args.get('room_id')
        saved = next((v for v in self.variants() if v['id'] == identity), None)
        if saved:
            recipe = _copy(saved)
        elif identity:
            room = next((r for r in room_catalogue.rooms() if r['id'] == identity), None)
            if not room:
                raise SessionError(room_catalogue.out_of_season(identity) or 'Room not found')
            recipe = {'id': room['id'], 'room_id': room['id'], 'name': room['name'],
                      'poster_path': room.get('poster_path'), 'accent': room.get('accent'),
                      'music': {'source_id': room['source_id'], 'volume': 50, 'muted': False},
                      'atmosphere': _suggested_atmosphere(room.get('bed')),
                      'picture': {'preset_id': room.get('view_id'), 'enabled': True,
                                  'still': self.settings['still'] or self.settings['reduced_motion'],
                                  'placement': self.settings['placement'],
                                  'display': self.settings.get('display') or self.settings.get('preferred_display')}}
        elif args.get('recipe'):
            recipe = _copy(args['recipe'])
        elif args.get('music'):
            recipe = _copy(self.active or self.last_session or {
                'id': 'custom', 'room_id': None, 'name': 'Your listening room',
                'atmosphere': {'kind': 'none', 'volume': 20, 'muted': False, 'window_open': 35},
                'picture': {'enabled': False, 'placement': self.settings['placement']}})
        else:
            raise SessionError('Choose a room first')
        for key in ('music', 'atmosphere', 'picture'):
            if key in args:
                if key == 'music' and 'station' not in args[key]:
                    for field in ('station', 'station_source_index', '_station_continuation', '_station_replay', '_station_reconnect', '_station_from'):
                        recipe.setdefault('music', {}).pop(field, None)
                if key == 'music' and (args[key].get('source_id') != recipe.get('music', {}).get('source_id')
                                       or ('reference' in args[key] and args[key]['reference'] != recipe.get('music', {}).get('reference'))
                                       or ('url' in args[key] and args[key]['url'] != recipe.get('music', {}).get('url'))):
                    for field in ('url', 'reference', 'collection_reference', 'queue', 'queue_index', 'position', 'resolver'):
                        recipe.setdefault('music', {}).pop(field, None)
                recipe.setdefault(key, {}).update(args[key])
        if 'with_view' in args:
            recipe['picture']['enabled'] = bool(args['with_view'])
        for key in ('still', 'placement', 'display'):
            if key in args:
                recipe['picture'][key] = args[key]
        self._validate_recipe(recipe)
        return recipe

    def _validate_recipe(self, recipe):
        if not isinstance(recipe, dict) or not isinstance(recipe.get('music'), dict):
            raise SessionError('This saved room is incomplete')
        for key in ('music', 'atmosphere'):
            selection = recipe.setdefault(key, {})
            selection['volume'] = level(selection.get('volume'), 50 if key == 'music' else 20)
            selection['muted'] = bool(selection.get('muted', False))
        if recipe.get('room_volume') is not None:
            recipe['room_volume'] = level(recipe['room_volume'], 100)
        atmosphere = recipe['atmosphere']
        atmosphere.setdefault('kind', 'none')
        atmosphere['window_open'] = level(atmosphere.get('window_open'), 35)
        picture = recipe.setdefault('picture', {'enabled': False})
        if picture.get('placement', '9') not in ('9', 'here', 'pin', 'pip'):
            raise SessionError('Choose workspace 9, Here, Pin or Picture in picture')
        recipe['name'] = hub.clean(recipe.get('name')) or 'Your listening room'

    def _source(self, recipe):
        music = recipe['music']
        if music.get('kind') == 'local':
            import atmosphere_catalogue
            identity = music.get('source_id') or music.get('id')
            if not str(identity).startswith('score-'):     # a room score is made later, on the worker
                atmosphere_catalogue.source(identity)
            return dict(music, id=identity)
        if music.get('reference'):
            return dict(music, id=music.get('source_id', 'library'), kind='radio')
        source = next((s for s in hub.sources() if s['id'] == music.get('source_id')), None)
        if source:
            source = _copy(source)
        elif music.get('url') and hub.valid_url(music['url']):
            source = dict(music, id=music.get('source_id', 'custom-stream'), kind='radio')
        else:
            raise SessionError('Music source unavailable; choose a station or library item')
        if source.get('kind') != 'radio':
            raise SessionError('This source opens another app; choose a direct source for a saved room')
        return source

    def _invalidate(self, keep_timers=False):
        """Cancel what is in flight (a start, the presenter, queued layer work). ``keep_timers`` leaves a running
        wind-down and Dim the scene alone: Pause, Break and a layer's own Pause or Stop are not a reason to drop
        them, so timers coexist and a wind-down goes on through a pause (UXQ-02, UXQ-05)."""
        with self.lock:
            self.cancel.set()
            old_unit = self.presenter_unit
            self.presenter_unit = None
            self.presenter_caption = None
            self._scenes = (0., None)
            with self.presenter_pause:
                self.presenter_paused = False
                self.presenter_remaining = 0.
                self.presenter_pause.notify_all()
            self.cancel = threading.Event()
            self.generation += 1
            self.atmosphere_generation += 1
            self.atmosphere_pending = False
            if not keep_timers:
                self._cancel_fade()
                self.lighting_generation += 1
                if self.lighting_timer:
                    self.lighting_timer.cancel()
                    self.lighting_timer = None
                self.timer_ends.clear()
                self.transition = None
            elif (self.transition or {}).get('kind') not in ('wind_down', 'leave'):
                # A leave fade runs on to its stop (leaving ends everything), so the room keeps showing it.
                self.transition = None
            self._silence_chimes()
            self._presenter_release_slot()
            self.presenter_slot_pending = False
            if old_unit:
                try: self.backend.stop_presenter(old_unit)
                except (OSError, ValueError, hub.HubError, AttributeError): pass
            return self.generation, self.cancel

    def _cancel_fade(self):
        """Stop a wind-down or a leaving fade where it is; the caller restores or stops the music."""
        with self.lock:
            self.fade_generation += 1
            if self.timer:
                self.timer.cancel()
                self.timer = None
            self.timer_ends.pop('wind_down', None)
            if (self.transition or {}).get('kind') in ('wind_down', 'leave'):
                self.transition = None

    def enter(self, args):
        recipe = self.recipe(args)
        source = self._source(recipe)  # Validate before cancelling the previous session.
        with self.lock:
            expected = args.get('_request_generation')
            if expected is not None and expected != self.generation:
                return {'message': 'Room entry cancelled'}
            same_room = bool(self.active and self.active.get('id') == recipe['id'])
            generation, cancel = self._invalidate()
            if not args.get('_automatic'):
                self.eof_attempted = None
                self.reconnect_attempted = False
                self.playing_since = None
            self.atmosphere_attempt = None
            self.entry_before = {'id': generation, 'resume_offer': _copy(self.resume_offer), 'errors': _copy(self.errors),
                                 'music': (self.live.get('music') or {}).get('status'), 'active': bool(self.active)}
            self.resume_offer = None
            self.errors = {}
            self.transition = {'kind': 'enter', 'name': recipe['name'], 'id': generation}
            self.entry = {'id': generation, 'name': recipe['name'], 'state': 'connecting'}
        # A room chosen by name (Rooms, the doorway, roomctl enter) rings its arrival chime, unless it is the room
        # already on Now; returning, resuming and a station's next track never do.
        chime = bool((args.get('room_id') or args.get('variant_id')) and not args.get('_automatic') and not same_room)
        self.worker.submit(self._enter, recipe, source, generation, cancel, args.get('_program_next'), chime,
                           self._starter(args, recipe))
        self._changed()
        return {'accepted': True, 'message': 'Entering ' + recipe['name'], 'id': generation}

    @staticmethod
    def _station_continuation(reference, seeds, cancel):
        """Related music a station goes on with after its own tracks (STS criterion 15): AudioMuse's similar tracks
        when AudioMuse is connected and answers, else Jellyfin's Instant Mix of the seed. A genre or an artist is an
        Instant Mix already. One that cannot be had leaves the station as it was."""
        import online_services
        if online_services.audiomuse_configured():
            found, seen = [], set()
            for seed in [item for item in seeds if isinstance(item, dict) and item.get('type') == 'Audio'][:3]:
                try:
                    rows = online_services.audiomuse_similar(seed, cancel_event=cancel)
                except (OSError, ValueError, hub.HubError):
                    if cancel.is_set():
                        return None
                    break           # AudioMuse is not answering (or has not analysed this music): the Instant Mix
                found += [row for row in rows if row.get('id') not in seen and not seen.add(row.get('id'))]
                if len(found) >= 20:
                    break
            if found:
                return found
        try:
            return online_services.jellyfin_instant_mix(reference, limit=100, cancel_event=cancel)
        except (OSError, ValueError, hub.HubError):
            return None

    def _ordered_program(self, station, music, cancel):
        """The programme of a station that plays in order: its tracks (an album's or a playlist's own, in theirs),
        from the first one, or from the track the session was at. A replay plays what was heard, once."""
        replay = music.pop('_station_replay', None)
        if replay is not None:
            return station_engine.Program(dict(station, end_policy='stop'), replay, trusted_resolver=self._metadata_cached)
        start = music.pop('_station_from', None)
        items, origins = [], []
        for index, source in enumerate(station['sources']):
            item = station_engine.track(source)
            if item.get('provider') == 'jellyfin' and item.get('type') != 'Audio':
                import online_services
                try:
                    items += online_services.jellyfin_queue(item, cancel_event=cancel)
                except (OSError, ValueError, hub.HubError):
                    if cancel.is_set():
                        raise
                    items.append(item)      # it is passed over, and named, when its turn comes
            else:
                items.append(item)
            origins += [index] * (len(items) - len(origins))
        program = station_engine.Program(station, items, trusted_resolver=self._metadata_cached)
        program.follow_sources(origins, start)
        if start is None:
            program.start_at(music.get('reference'))
        return program

    def _enter(self, recipe, source, generation, cancel, program_next=None, chime=False, starter=None):
        strict_guard = None
        strict_started = False
        verified_file = None
        def valid():
            return not cancel.is_set() and not self.closed and generation == self.generation
        try:
            if not valid():
                return
            if self.recovery_blocked:
                raise SessionError('Could not stop an orphaned verified player; restart the room service to retry')
            previous = _copy(self.active)
            if recipe.get('audio'):
                self.apply_settings(recipe['audio'])
            station = recipe['music'].get('station')
            new_program = None
            generated_fallback = False
            fallback_offset = 0
            continuation = recipe['music'].get('_station_continuation')
            reconnecting = recipe['music'].pop('_station_reconnect', False)
            if station and not continuation:
                station = station_engine.normalize(station)
                recipe['music']['position'] = 0
                source_index = recipe['music'].get('station_source_index', 0)
                if not isinstance(source_index, int) or isinstance(source_index, bool) or not 0 <= source_index < len(station['sources']):
                    source_index = 0
                replay_items = recipe['music'].get('_station_replay')
                reference = (replay_items[0] if isinstance(replay_items, list) and replay_items else
                             station['sources'][source_index].get('reference') or {})
                in_order = station_engine.in_order(station)
                if station['preferences'].get('speech') == 'Strict instrumental' and (
                        reference.get('provider') != 'jellyfin' and not in_order
                        or in_order and any(not source_.get('reference') for source_ in station['sources'])):
                    raise SessionError('Strict instrumental requires verified library tracks')
                if in_order:
                    new_program = self._ordered_program(station, recipe['music'], cancel)
                    if not valid():
                        return
                    item = new_program.next()
                    if not item:
                        raise SessionError('This station has no playable tracks')
                    for field in ('url', 'resolver', 'queue', 'queue_index', 'collection_reference'):
                        recipe['music'].pop(field, None)
                    recipe['music']['reference'] = item
                    source = self._source(recipe)
                elif reference.get('provider') == 'jellyfin':
                    import online_services
                    replay = recipe['music'].pop('_station_replay', None)
                    try:
                        if replay is not None:
                            candidates = replay
                        elif station['generation']['kind'] == 'audiomuse':
                            candidates = online_services.audiomuse_similar(reference, cancel_event=cancel)
                        else:
                            candidates = online_services.jellyfin_queue(reference, cancel_event=cancel)
                    except (OSError, ValueError, hub.HubError):
                        if not valid() or replay is not None or station['preferences'].get('speech') == 'Strict instrumental' or not station['fallbacks']:
                            raise
                        for fallback_offset, fallback in enumerate(station['fallbacks'], 1):
                            try:
                                source = self._source({'music': fallback})
                                generated_fallback = True
                                break
                            except (ValueError, hub.HubError):
                                continue
                        if not generated_fallback:
                            raise
                        candidates = None
                    if not valid():
                        return
                    if candidates is not None:
                        for candidate in candidates[:8]:
                            if self._metadata_needs_refresh(candidate):
                                try:
                                    self._metadata_job('enrich', {'reference': candidate})
                                except (ValueError, ImportError):
                                    break
                        if station['preferences'].get('speech') == 'Likely instrumental':
                            self._schedule_analysis(candidates)
                        new_program = station_engine.Program(station, candidates, trusted_resolver=self._metadata_cached)
                        if replay is None and station_engine.goes_on(station, reference):
                            # The seed plays at once; what it goes on with is asked for while its last track plays.
                            new_program.go_on_from(reference, candidates)
                        if replay is None:
                            memory = self.station_memory.get(station['id']) or {}
                            new_program.liked_artists = {x for x in memory.get('liked_artists', []) if isinstance(x, str)}
                            new_program.disliked = {tuple(x) for x in memory.get('disliked', []) if isinstance(x, list) and len(x) == 3 and all(isinstance(y, (str, type(None))) for y in x)}
                            previous = [track for entry in self.station_history
                                        if (entry.get('station') or {}).get('id') == station['id']
                                        and entry.get('time', 0) > memory.get('reset_at', -1)
                                        for track in reversed(entry.get('tracks') or []) if isinstance(track, dict)][:station_engine.MAX_QUEUE]
                            new_program.consumed = {station_engine.identity(x) for x in previous}
                            new_program.retune()
                            while not new_program.seed_left() and previous:
                                new_program.consumed.discard(station_engine.identity(previous.pop()))
                                new_program.retune()
                        if replay is not None:
                            new_program.station['end_policy'] = 'stop'
                            new_program.queue = []
                            new_program.replay = _copy(replay)
                            new_program.refill()
                        item = new_program.next()
                        if not item:
                            raise SessionError('This station has no playable tracks')
                        source = dict(source, reference=item)
                        recipe['music']['reference'] = item
            recipe['music'].pop('_station_continuation', None)
            if station and station['preferences'].get('speech') == 'Strict instrumental':
                import metadata_pipeline
                ref = source.get('reference') or {}
                if ref.get('provider') != 'jellyfin' or ref.get('type') != 'Audio':
                    raise SessionError('Strict instrumental requires reviewed library tracks')
                snapshot = metadata_pipeline.acquire_verified_snapshot(ref, cancel_event=cancel)
                verified_file = snapshot['file']
                digest = snapshot['audio_sha256']
                if not valid():
                    return
                origin = metadata_pipeline.library_origin()
                if snapshot.get('origin') != origin:
                    raise SessionError('Library changed during audio verification')
                with self.lock:
                    if not valid():
                        return
                    record = self.metadata_store.inspect(origin, ref.get('id'), digest)
                    if not record:
                        self._metadata_observe(origin, ref.get('id'), digest)
                    if not record or (record.get('review') or {}).get('classification') != 'instrumental':
                        raise SessionError('Recording has not been reviewed as instrumental or has changed')
                    if len(self.verified_units) >= 20:
                        raise SessionError('Too many pending verified players; restart the room service to recover them')
                    player_unit = 'listening-hub-radio-' + os.urandom(6).hex() + '.service'
                    strict_guard = {'record': (origin, ref['id']), 'digest': digest, 'event': threading.Event(), 'unit': player_unit}
                    self.verified_units.append({'unit': player_unit, 'origin': origin, 'item_id': ref['id'], 'audio_sha256': digest})
                    self._save_verified_units()
                    self.strict_pending = strict_guard
                playback_cancel = _CombinedCancel(cancel, strict_guard['event'])
            music_was_playing = (self.live.get('music') or {}).get('status') == 'Playing'
            if chime and not music_was_playing:
                self._ring_when_music_starts(recipe, generation)
            strict = bool(station and station['preferences'].get('speech') == 'Strict instrumental')
            # A station in order goes on to its next track when one cannot be played, and tries each once.
            ordered = (new_program or program_next) if station and station_engine.in_order(station) and not strict else None
            attempts, skipped, own = [source] if ordered else [source, source], [], 1 if ordered else 2
            if station and station['preferences'].get('speech') != 'Strict instrumental':
                for fallback in station.get('fallbacks', [])[fallback_offset if generated_fallback else 0:]:
                    try:
                        attempts.append(self._source({'music': fallback}))
                    except (ValueError, hub.HubError):
                        continue
            used_fallback = generated_fallback
            for index, attempt in enumerate(attempts):
                try:
                    if strict_guard and playback_cancel.is_set():
                        raise SessionError('Instrumental review was revoked')
                    actual = (self.backend.start_verified_music(attempt, playback_cancel, verified_file, strict_guard['unit'])
                              if strict_guard else self.backend.start_music(attempt, cancel))
                    if strict_guard:
                        strict_started = True
                        if playback_cancel.is_set():
                            raise SessionError('Instrumental review was revoked')
                    if index >= own or generated_fallback:
                        used_fallback = True
                        new_program = None
                        for field in ('reference', 'queue', 'queue_index', 'collection_reference', 'url'):
                            recipe['music'].pop(field, None)
                    break
                except (OSError, ValueError, hub.HubError) as error:
                    if ordered and valid() and index < own and len(skipped) < MAX_SKIPS:
                        missing = attempt.get('reference') or {}
                        ordered.not_aired(missing)
                        skipped.append({'name': missing.get('name') or 'A track', 'reason': str(error),
                                        'index': ordered.source_of(missing)})
                        item = ordered.next()
                        if item:
                            attempts.insert(own, self._source({'music': dict(recipe['music'], reference=item)}))
                            own += 1
                    if not valid() or (strict_guard and playback_cancel.is_set()) or index == len(attempts) - 1 or not station:
                        raise
            if not valid():
                # Cancelled (or interrupted) after the player started: this start leaves nothing playing.
                # The one worker runs every start, so the current player is this attempt's own.
                self._abandon(('music',) if not strict_guard else ())
                return
            for field in ('id', 'url', 'name', 'kind', 'reference', 'queue', 'queue_index'):
                if field in actual:
                    if field in ('queue', 'queue_index') and recipe['music'].get('collection_reference'):
                        continue
                    recipe['music']['source_id' if field == 'id' else field] = actual[field]
            if (actual.get('reference') or {}).get('provider') == 'youtube':
                for field in ('queue', 'queue_index', 'collection_reference'):
                    recipe['music'].pop(field, None)
            if used_fallback and (actual.get('reference') or {}).get('provider') == 'jellyfin':
                candidates = actual.get('queue') or []
                if candidates:
                    new_program = station_engine.Program(station, candidates, trusted_resolver=self._metadata_cached)
                    first = _copy(candidates[0])
                    new_program.consumed.add(station_engine.identity(first))
                    new_program.recent = [first]
                    new_program.played = [first]
                    new_program.retune()
                    recipe['music']['reference'] = first
                    used_fallback = False
            known_source = any(item['id'] == actual.get('id') for item in hub.sources())
            private_url = bool(actual.get('url') and hub.private_favorite(actual))
            if known_source or actual.get('reference') or private_url:
                recipe['music'].pop('url', None)
            recipe['music'].pop('mpv_options', None)
            if private_url and not known_source and not actual.get('reference'):
                recipe['music']['replay_requires_favorite'] = True
            rescaled = recipe.get('room_volume') is not None and float(recipe['room_volume']) != self.room_volume
            if recipe.get('room_volume') is not None:
                self.room_volume = float(recipe['room_volume'])
            recipe['room_volume'] = self.room_volume
            self.backend.music_control('volume', self._effective(recipe['music']['volume']))
            self.backend.music_control('muted', recipe['music']['muted'])
            if recipe['music'].get('position') and recipe['music'].get('reference'):
                self.backend.music_control('seek', recipe['music']['position'])
            with self.lock:
                committed = valid()
                if committed and strict_guard and strict_guard['event'].is_set():
                    raise SessionError('Instrumental review was revoked')
            if not committed:
                self._abandon(('music',) if not strict_guard else ())
                return
            with self.lock:
                if not valid():
                    self._abandon(('music',) if not strict_guard else ())
                    return
                obsolete_units = [entry for entry in self.verified_units if not strict_guard or entry['unit'] != strict_guard['unit']]
                if obsolete_units:
                    self.worker.submit(self._recover_verified_players, obsolete_units)
                old_verified, self.verified_audio = self.verified_audio, verified_file
                self.verified_record = strict_guard['record'] if strict_guard else None
                self.verified_digest = strict_guard['digest'] if strict_guard else None
                self.pending_revocation_stop = None
                verified_file = None
                if old_verified:
                    old_verified.close()
                self.active = recipe
                self.entry = {'id': generation, 'name': recipe['name'], 'state': 'started'}
                if not continuation:
                    self.skipped, self.heard_sources = [], []
                if new_program or program_next:
                    source_now = (new_program or program_next).source_of(recipe['music'].get('reference'))
                    if source_now is not None:
                        self.heard_sources = [x for x in self.heard_sources if x != source_now] + [source_now]
                self.skipped = (self.skipped + skipped)[-station_engine.MAX_RECENT:]
                if station and new_program:
                    self.program = new_program
                elif station and continuation and program_next is not None and not used_fallback:
                    self.program = program_next
                elif not station or used_fallback or not continuation:
                    self.program = None
                self._prefetch_more()
                if station:
                    if not continuation:
                        self.presenter_ends = 0
                    if not continuation or not self.station_history:
                        self.station_history.insert(0, {'id': hashlib.sha256((station['id'] + str(self.clock()) + str(generation)).encode()).hexdigest()[:16],
                                                        'station': _copy(station), 'time': self.clock(), 'source_index': recipe['music'].get('station_source_index', 0), 'tracks': []})
                        self.station_history = self.station_history[:20]
                    ref = recipe['music'].get('reference')
                    if ref and self.station_history and not reconnecting:
                        tracks = self.station_history[0]['tracks']
                        tracks.append(_copy(ref))
                        del tracks[:-station_engine.MAX_RECENT]
                self.last_session = _copy(recipe)
                self.last_entered_at = self.clock()
                self.recent = [recipe['id']] + [r for r in self.recent if r != recipe['id']][:19]
                self._persist()
                if not reconnecting:
                    self._record_play(recipe, starter)
                if station and recipe['music'].get('reference'):
                    self._schedule_presenter(station, recipe['music']['reference'], generation, cancel)
            if chime and music_was_playing:
                # The music crossover has finished (the start waits for it): the chime follows it.
                self._ring('arrival', recipe.get('room_id'), recipe, generation)
            # Picture and atmosphere failures do not roll back working music.
            for layer, launch, selection in (
                    ('atmosphere', self.backend.start_atmosphere, recipe['atmosphere']),
                    ('picture', self.backend.start_picture, recipe['picture'])):
                if not valid():
                    return
                if previous and previous.get(layer) == selection:
                    if layer == 'atmosphere' and rescaled and self.live.get('atmosphere', {}).get('status') == 'Playing':
                        # An unchanged ambience keeps playing, so it needs the new multiplier too.
                        try:
                            self.backend.atmosphere_control('volume', self._effective(selection['volume']))
                        except (OSError, ValueError, hub.HubError):
                            pass
                    continue
                try:
                    if layer == 'atmosphere':
                        actual_layer = launch(self._scaled(selection), cancel)
                        with self.lock:
                            if valid():
                                self._commit_atmosphere(selection, actual_layer)
                                self.last_session = _copy(self.active)
                                self._persist()
                    else:
                        if 'cancel' in inspect.signature(launch).parameters:
                            launch(selection, cancel=cancel)
                        else:
                            launch(selection)
                except (OSError, ValueError, hub.HubError) as error:
                    if valid():
                        with self.lock:
                            self.errors[layer] = str(error)
            if valid():
                self._route_preferred()
                self._home_action('activate_room_scene', recipe.get('room_id'), cancel_event=cancel)
        except (OSError, ValueError, hub.HubError) as error:
            with self.lock:
                if self.chime_timer and generation == self.generation:
                    self.chime_timer.cancel()      # the room did not start: no chime for it
                    self.chime_timer = None
            if valid() and not strict_guard and not previous and self.active is None:
                # From idle, each layer fails on its own: a room whose ambience or scene can start is entered
                # with its music failure on the Music layer. Only a room where nothing starts fails as a whole.
                self._enter_without_music(recipe, generation, cancel, valid, str(error), starter)
            if valid():
                with self.lock:
                    self.errors['music'] = str(error)
                    if (self.entry or {}).get('id') == generation and self.entry.get('state') == 'connecting':
                        # The previous room (if any) is still the active one; say which start failed.
                        self.entry = {'id': generation, 'name': recipe['name'], 'state': 'failed',
                                      'error': str(error), 'kept': (self.active or {}).get('name')}
        finally:
            if verified_file:
                verified_file.close()
            with self.lock:
                revoked = bool(strict_guard and (strict_guard['event'].is_set() or cancel.is_set()))
                if strict_guard and self.strict_pending is strict_guard:
                    self.strict_pending = None
                if generation == self.generation:
                    self.transition = None
                    self.auto_advance_pending = False
            if revoked and strict_started:
                try:
                    self.backend.music_control('stop')
                except (OSError, ValueError, hub.HubError):
                    pass
            self.refresh()

    def _enter_without_music(self, recipe, generation, cancel, valid, music_error, starter=None):
        """Start the ambience and scene of a room whose music failed; commit the room when one of them
        plays. Returns whether the room was entered."""
        started, errors = [], {}
        atmosphere, picture = recipe.get('atmosphere') or {}, recipe.get('picture') or {}
        if atmosphere.get('kind', 'none') != 'none':
            try:
                self._commit_atmosphere(atmosphere, self.backend.start_atmosphere(self._scaled(atmosphere), cancel))
                started.append('atmosphere')
            except (OSError, ValueError, hub.HubError) as error:
                errors['atmosphere'] = str(error)
        if picture.get('enabled') and valid():
            try:
                self._start_picture(picture, cancel)
                started.append('picture')
            except (OSError, ValueError, hub.HubError) as error:
                errors['picture'] = str(error)
        if not started:
            return False
        with self.lock:
            committed = valid()
        if not committed:
            self._abandon(started)
            return False
        with self.lock:
            if not valid():
                self._abandon(started)
                return False
            recipe['room_volume'] = self.room_volume
            self.active = recipe
            self.program = None
            self.errors.update(errors, music=music_error)
            self.entry = {'id': generation, 'name': recipe['name'], 'state': 'started', 'music_error': music_error}
            self.last_session = _copy(recipe)
            self.last_entered_at = self.clock()
            self.recent = [recipe['id']] + [r for r in self.recent if r != recipe['id']][:19]
            self._persist()
        self._route_preferred()
        self._home_action('activate_room_scene', recipe.get('room_id'), cancel_event=cancel)
        return True

    def _abandon(self, layers):
        """Stop what an abandoned start already started (its music, or a failed music's ambience and scene)."""
        for layer in layers:
            try:
                self._control(layer)('stop')
            except (OSError, ValueError, hub.HubError):
                pass

    def cancel_entry(self, args):
        """Cancel a start that is still connecting. The attempt is abandoned like any interrupted start
        (its candidate player is stopped, nothing it began plays afterwards) and the room before it comes
        back: its resume offer and errors, still playing when its music was never replaced. When the
        candidate had already replaced the previous music, the room stops instead (idle), never half."""
        wanted = args.get('id')
        with self.lock:
            entry = self.entry or {}
            if entry.get('state') != 'connecting' or (self.transition or {}).get('kind') != 'enter' \
                    or (wanted is not None and wanted != entry.get('id')):
                state = 'started' if entry.get('state') == 'started' and (wanted is None or wanted == entry.get('id')) else None
                return {'cancelled': False, 'state': state or entry.get('state'),
                        'message': (entry.get('name') or 'The room') + ' has already started' if state else 'Nothing is connecting'}
            before = self.entry_before if (self.entry_before or {}).get('id') == entry.get('id') else {}
            generation, _cancel = self._invalidate()
            self.resume_offer = before.get('resume_offer')
            self.errors = before.get('errors') or {}
            self.entry = {'id': entry.get('id'), 'name': entry.get('name'), 'state': 'cancelled',
                          'kept': (self.active or {}).get('name')}
            self.entry_before = None
        # Queued behind the abandoned attempt on the one worker, so it sees what that attempt left.
        self.worker.submit(self._settle_cancelled, generation, before)
        self._changed()
        return {'cancelled': True, 'message': 'Stopped connecting to ' + (entry.get('name') or 'the room')}

    def _settle_cancelled(self, generation, before):
        if self.closed or generation != self.generation:
            return
        try:
            music = (self.backend.layers().get('music') or {}).get('status')
        except (OSError, ValueError, hub.HubError):
            music = None
        with self.lock:
            replaced = (generation == self.generation and self.active and before.get('active')
                        and before.get('music') in ('Playing', 'Paused') and music == 'Stopped')
        if replaced:
            self.stop()
            with self.lock:
                if (self.entry or {}).get('state') == 'cancelled':
                    self.entry['kept'] = None
        self.refresh()

    def _home_action(self, method, *args, **kwargs):
        try:
            import online_services
            operation = getattr(online_services, method, None)
            if operation:
                operation(*args, **kwargs)
        except (OSError, ValueError, hub.HubError) as error:
            with self.lock:
                self.errors['connections'] = str(error)

    def _capture(self):
        with self.lock:
            if not self.active:
                raise SessionError('Enter a room before saving its mix')
            recipe = _copy(self.active)
            layers = _copy(self.live)
            recipe['audio'] = {key: self.settings.get(key) for key in
                               ('preferred_output', 'pause_on_disconnect', 'duck_on_call')}
            recipe['room_volume'] = self.room_volume
        if recipe['music'].get('replay_requires_favorite'):
            raise SessionError('Save this private stream as a favorite, select it, then save the room')
        for key in ('music', 'atmosphere'):
            live = layers.get(key) or {}
            for field in ('volume', 'muted'):
                if field in live and live[field] is not None:
                    recipe[key][field] = self._level_of(key, live[field]) if field == 'volume' else live[field]
            duck = (self.ducked or {}).get(key)
            if duck and duck['identity'] == self._layer_identity(key):
                recipe[key]['volume'] = self._level_of(key, duck['volume'])
        atmosphere = layers.get('atmosphere') or {}
        if atmosphere.get('status') != 'Stopped':
            for field in ('source_id', 'kind', 'url', 'name', 'window_open'):
                if field in atmosphere:
                    recipe['atmosphere'][field] = atmosphere[field]
        if recipe['music'].get('reference') and self.media.get('seekable'):
            recipe['music']['position'] = self.media.get('position', 0)
        picture = layers.get('picture') or {}
        if picture.get('placement'):
            recipe['picture']['placement'] = picture['placement']
        self._validate_recipe(recipe)
        return recipe

    def save(self, args):
        name = hub.clean(args.get('name'))
        if not name:
            raise SessionError('Name your room variant')
        recipe = self._capture()
        for key in ('music', 'atmosphere', 'picture'):
            if key in args:
                recipe[key].update(args[key])
        self._validate_recipe(recipe)
        recipe.update(id='variant-' + hashlib.sha256(name.encode()).hexdigest()[:16], name=name)
        with self.lock:
            variants = [v for v in self.variants() if v['id'] != recipe['id']]
            hub.save_json(self.directory / 'room-variants.json', variants + [recipe])
            self.active = recipe
            self.last_session = _copy(recipe)
            self._persist()
        self._changed()
        return {'message': 'Saved ' + name, 'variant': _copy(recipe)}

    def rename(self, args):
        name = hub.clean(args.get('name'))
        if not name:
            raise SessionError('Name your room')
        with self.lock:
            variants = self.variants()
            current = next((v for v in variants if v['id'] == args.get('id')), None)
            if current is None:
                raise SessionError('Saved room not found')
            identity = 'variant-' + hashlib.sha256(name.encode()).hexdigest()[:16]
            if identity != current['id'] and any(v['id'] == identity for v in variants):
                raise SessionError('You already have a room with that name')
            renamed = dict(current, id=identity, name=name)
            hub.save_json(self.directory / 'room-variants.json', [renamed if v is current else v for v in variants])
            for held in (self.active, self.last_session):
                if held and held.get('id') == current['id']:
                    held.update(id=identity, name=name)
            self.recent = [identity if r == current['id'] else r for r in self.recent]
            self._persist()
        self._changed()
        return {'message': 'Renamed to ' + name, 'variant': _copy(renamed)}

    PAUSABLE = ('music', 'atmosphere', 'picture')

    def _control(self, layer):
        return {'music': self.backend.music_control, 'atmosphere': self.backend.atmosphere_control,
                'picture': self.backend.picture_control}[layer]

    def audible(self):
        """Whether the room makes any sound: the room transport pauses when it does and plays when not.
        A watched video is part of the room: it sounds too."""
        with self.lock:
            return (any((self.live.get(layer) or {}).get('status') == 'Playing' for layer in ('music', 'atmosphere'))
                    or (self.video or {}).get('status') == 'Playing'
                    or bool(self.presenter_unit and not self.presenter_paused))

    def _pause_presenter(self):
        with self.presenter_pause:
            unit = self.presenter_unit
            if not unit or self.presenter_paused:
                return False
            self.backend.presenter_control(unit, 'pause', None)
            self.presenter_paused = True
            self.presenter_pause.notify_all()
            return True

    def _resume_presenter(self):
        with self.presenter_pause:
            unit = self.presenter_unit
            if not unit or not self.presenter_paused:
                return False
            self.backend.presenter_control(unit, 'play', None)
            self.presenter_paused = False
            self.presenter_pause.notify_all()
            return True

    def _video_control(self, action):
        """Pause or play the Watch window's player (the same mpv property Quiet already set)."""
        control = getattr(self.backend, 'extra_video_control', None)
        if control:
            control(action)

    def quiet(self, minutes=None, pause_presenter=False):
        """Room Pause: pause every playing layer and remember exactly those in the resume offer.

        A layer the user had already paused on its own is not in the offer, so Resume leaves it paused.
        A second Quiet (a timer, a call, Watch) adds to an offer for the same room instead of erasing it.

        A watched video that plays pauses too and is marked ``transport_paused`` on the snapshot's ``video``:
        Resume plays it again. Quiet while watching keeps the video's offer (``reason: 'video'``), so room
        Play brings back the video, not the room the video paused, and Stop watching still offers Resume."""
        duration = float(minutes or 0)
        if not math.isfinite(duration) or not 0 <= duration <= 1440:
            raise SessionError('Choose an interruption from 0 to 1440 minutes')
        if pause_presenter:
            presenter_paused = self._pause_presenter()
        else:
            self._invalidate(keep_timers=True)
            presenter_paused = False
        with self.lock:
            current = _copy(self.live)
            identity = self.active.get('id') if self.active else None
            previous = _copy(self.resume_offer) if self.resume_offer and self.resume_offer.get('session_id') == identity else None
            video = self.video if (self.video or {}).get('status') == 'Playing' else None
        paused, errors = [], {}
        for layer in self.PAUSABLE:
            if current.get(layer, {}).get('status') == 'Playing':
                try:
                    self._control(layer)('pause')
                    paused.append(layer)
                except (OSError, ValueError, hub.HubError) as error:
                    errors[layer] = str(error)
        video_paused = False
        try:
            self._video_control('pause')
            video_paused = video is not None
        except (OSError, ValueError, hub.HubError) as error:
            errors['video'] = str(error)
        kept = [layer for layer in (previous or {}).get('layers', [])
                if layer not in paused and current.get(layer, {}).get('status') == 'Paused']
        layers = [layer for layer in self.PAUSABLE if layer in paused or layer in kept]
        with self.lock:
            self.resume_offer = {'layers': layers, 'session_id': identity, 'ready_at': self.clock() + duration * 60,
                                 'ready': not duration, 'message': 'Resume when you are ready'} if layers else None
            if self.resume_offer and (previous or {}).get('reason') == 'video' and self.video is not None:
                # Paused for the video before; what this Quiet paused (the Scene, a layer resumed under the
                # video) comes back with the video.
                again = [layer for layer in (previous or {}).get('with_video', []) if layer in kept]
                self.resume_offer.update(reason='video', with_video=[layer for layer in layers if layer in paused or layer in again])
            if video_paused and self.video is video:
                video.update(status='Paused', transport_paused=True)
                self.video_epoch += 1
            self.errors.update(errors)
            for layer in paused:
                self.live[layer]['status'] = 'Paused'
        self._changed()
        return {'message': 'Room quiet. Resume is always explicit.', 'paused': paused, 'errors': errors,
                'presenter_paused': presenter_paused}

    # ---- Watch (video with sound) ------------------------------------------------------------

    def start_video(self, args):
        """Watch a public YouTube video in its own window, with sound.

        The room's Music and Ambience pause the way Quiet pauses them, with the resume offer
        recorded; the Scene keeps going. Resume stays explicit: nothing here or in
        stop_video ever plays the room again. With no room, the video just plays."""
        import online_services
        try:
            descriptor = online_services.preview_link(args.get('url'))
        except (online_services.ConnectionError, OSError) as error:
            raise SessionError(str(error)) from None
        if descriptor.get('kind') != 'youtube':
            raise SessionError('Watch plays a public YouTube video')
        if not hasattr(self.backend, 'start_video'):
            raise SessionError('Watching is unavailable here')
        url = descriptor['url']
        name = ' '.join(str(args.get('name') or '').split())[:160] or 'YouTube video'
        generation = args.get('_request_generation', self.generation)
        cancel = args.get('_cancel_event', self.cancel)
        if generation != self.generation or cancel.is_set():
            return {'message': 'Watch cancelled'}
        with self.lock:
            current = _copy(self.live)
            identity = self.active.get('id') if self.active else None
        paused, errors = [], {}
        for layer, control in (('music', self.backend.music_control), ('atmosphere', self.backend.atmosphere_control)):
            if current.get(layer, {}).get('status') == 'Playing':
                try:
                    control('pause')
                    paused.append(layer)
                except (OSError, ValueError, hub.HubError) as error:
                    errors[layer] = str(error)
        started = self.clock()
        with self.lock:
            if paused and not self.resume_offer:
                self.resume_offer = {'layers': paused, 'session_id': identity, 'ready_at': started, 'ready': True,
                                     'message': 'Resume when you are ready', 'reason': 'video'}
            for layer in paused:
                self.live[layer]['status'] = 'Paused'
            self.errors.update(errors)
            self.errors.pop('video', None)
            placement = self.settings.get('video_placement', 'window')
            if placement not in VIDEO_PLACEMENTS:
                placement = 'window'
            video = self.video = {'status': 'Opening', 'name': name, 'url': url, 'started_at': started,
                                  'room_paused': bool(self.resume_offer), 'placement': placement,
                                  'position': 0., 'rendering': False, 'frames': {'shown': 0, 'dropped': 0}}
            self.video_epoch += 1
        self._changed()
        mover = getattr(self.backend, 'set_video_placement', None)
        if mover is not None:
            try:
                mover(placement)    # where the window shows it once it loads (the remembered placement)
            except (OSError, ValueError, hub.HubError):
                pass
        try:
            self.backend.start_video({'id': 'youtube-watch', 'name': name, 'url': url},
                                     placement=self.settings.get('placement', 'here'),
                                     display=self.settings.get('display'), cancel=cancel)
        except (OSError, ValueError, hub.HubError) as error:
            with self.lock:
                if self.video is video:
                    self.video = None
                    self.video_epoch += 1
                    if not cancel.is_set():     # Pause, Leave or Stop watching cancelled it: not a failure
                        self.errors['video'] = str(error) or 'The video could not be played'
            self._changed()
            return {'message': 'The video could not be played', 'error': str(error), 'paused': paused}
        with self.lock:
            if self.video is video:
                video['status'] = 'Playing'
                self.video_epoch += 1
        self._changed()
        return {'message': 'Watching ' + name, 'paused': paused}

    def stop_video(self):
        """Close the Watch window. The room stays paused: Resume is offered, never automatic."""
        error = None
        if hasattr(self.backend, 'stop_video'):
            try:
                self.backend.stop_video()
            except (OSError, ValueError, hub.HubError) as failure:
                error = str(failure)
        with self.lock:
            self.video = None
            self.video_epoch += 1
            offer = bool(self.resume_offer)
        self._vista_follows()
        self._changed()
        return {'message': 'Stopped watching', 'resume_offer': offer, 'errors': {'video': error} if error else {}}

    def place_vista_only(self, value):
        """The window moved the vista on its own (its popped window was closed under Watch): record where it is,
        so the player's request matches it and the next move (when Watch ends, or Pop out) is a real change.
        The remembered placement and the video stay as they are."""
        if value not in VIDEO_PLACEMENTS:
            raise SessionError('Choose a vista placement: window or popped')
        mover = getattr(self.backend, 'set_vista_placement', None)
        if mover is not None:
            try:
                mover(value)
            except (OSError, ValueError, hub.HubError) as error:
                raise SessionError(str(error)) from None
        picture = (self.live or {}).get('picture')
        if isinstance(picture, dict) and picture.get('embedded'):
            picture['view'] = value
        self._changed()
        return {'message': 'Vista back in the window' if value == 'window' else 'Vista popped out',
                'placement': value, 'moved': 'vista'}

    def place_video(self, value):
        """Move the playing video between the main window and its own window ('toggle' flips it). The stream is
        not reopened: the window moves the same picture. The choice is remembered as ``video_placement``."""
        if value not in VIDEO_PLACEMENTS + ('toggle',):
            raise SessionError('Choose a video placement: window, popped or toggle')
        with self.lock:
            video = self.video
        if video is None:
            # No video: the room's vista, when it shows in the window, moves instead (the same toggle).
            reader = getattr(self.backend, 'picture_state', None)
            picture = (reader() if reader else None) or {}
            if picture.get('status') not in ('Playing', 'Paused') or not picture.get('embedded'):
                raise SessionError('No video is playing')
            # The one placement (the vista follows it when no video plays): rapid toggles never read a stale view.
            current = self.settings.get('video_placement', 'window')
            if value == 'toggle':
                value = 'window' if current == 'popped' else 'popped'
            self.apply_settings({'video_placement': value})
            return {'message': 'Vista popped out' if value == 'popped' else 'Vista back in the window',
                    'placement': value, 'moved': 'vista'}
        if value == 'toggle':
            value = 'window' if video.get('placement') == 'popped' else 'popped'
        self.apply_settings({'video_placement': value})     # moves the video (_move_video) and remembers it
        return {'message': 'Video popped out' if value == 'popped' else 'Video back in the window', 'placement': value}

    def _vista_follows(self):
        """Watch ended: the room's vista adopts the one remembered placement (it stayed put under Watch)."""
        try:
            self._move_vista(self.settings.get('video_placement', 'window'))
        except SessionError:
            pass

    def _move_vista(self, target):
        """The room's vista follows ``video_placement`` too: one showing in the window moves, the next opens there."""
        reader, mover = getattr(self.backend, 'picture_state', None), getattr(self.backend, 'set_vista_placement', None)
        if mover is None:
            return
        try:
            mover(target)       # remembered for the next vista; one showing in the window moves
            shown = reader() if reader is not None else None
        except (OSError, ValueError, hub.HubError) as error:
            raise SessionError(str(error)) from None
        if not isinstance(shown, dict) or not shown.get('embedded'):
            return
        picture = (self.live or {}).get('picture')
        if isinstance(picture, dict) and picture.get('embedded'):
            picture['view'] = target
        if target == 'popped' and isinstance(picture, dict) and picture.get('embedded'):
            # The popped-out window takes the picture's Hyprland placement once it maps.
            where = (self.active or {}).get('picture', {}).get('placement') or self.settings.get('placement', 'here')
            threading.Thread(target=self._place_popped_vista, args=(where,), daemon=True).start()
        self._changed()

    def _place_popped_vista(self, where):
        for _attempt in range(20):
            time.sleep(.15)
            try:
                if ambience._window('ambience') is not None:
                    self.backend.picture_control('placement', where)
                    return
            except (OSError, ValueError, hub.HubError, AttributeError):
                return

    def _move_video(self, target):
        with self.lock:
            video = self.video
            before = (video or {}).get('placement', 'window')
        if video is None or before == target:
            return
        report = {}
        mover = getattr(self.backend, 'set_video_placement', None)
        if mover is not None:
            try:
                report = mover(target) or {}
            except (OSError, ValueError, hub.HubError) as error:
                raise SessionError(str(error)) from None
        with self.lock:
            if self.video is video:
                video['placement'] = target
                # The window measures the move itself and its report replaces this one at the next refresh;
                # until then: nothing was reopened, so no gap and no shift.
                video['last_move'] = {'from': before, 'to': target, 'audio_gap_ms': 0, 'position_shift_s': 0.,
                                      'restarted': False, **{key: report[key] for key in
                                                             ('audio_gap_ms', 'position_shift_s', 'restarted')
                                                             if key in report}}
                self.video_epoch += 1
        self._changed()

    def seek_video(self, position):
        if not isinstance(position, (int, float)) or isinstance(position, bool) or not math.isfinite(position) \
                or position < 0:
            raise SessionError('Choose a video position in seconds')
        with self.lock:
            video = self.video
            if video is None:
                raise SessionError('No video is playing')
        seeker = getattr(self.backend, 'seek_video', None)
        if seeker is not None:
            try:
                seeker(float(position))
            except (OSError, ValueError, hub.HubError) as error:
                raise SessionError(str(error)) from None
        with self.lock:
            if self.video is video:
                video['position'] = float(position)
                self.video_epoch += 1
        self._changed()
        return {'message': 'Video position %.0f s' % position}

    def _refresh_video(self):
        """Notice the Watch window closing or its video ending; an ended video's window is closed."""
        with self.lock:
            video, epoch = self.video, self.video_epoch
        if not video or video.get('status') == 'Opening' or not hasattr(self.backend, 'video_state'):
            return
        try:
            state = self.backend.video_state()
        except (OSError, ValueError, hub.HubError):
            state = None
        if state and state.get('ended'):
            try:
                self.backend.stop_video()
            except (OSError, ValueError, hub.HubError):
                pass
            state = None
        with self.lock:
            if self.video is not video or self.video_epoch != epoch:
                return      # Quiet, Resume or Stop watching changed it after this read: the read is stale
            ended = state is None
            if ended:
                self.video = None
            else:
                video['status'] = state.get('status') or video['status']
                for key in ('position', 'rendering', 'frames', 'last_move'):
                    if state.get(key) is not None:
                        video[key] = state[key]
                if video['status'] == 'Playing':
                    video.pop('transport_paused', None)   # played again in its own window
        if ended:
            self._vista_follows()

    def resume(self):
        """Room Play. With an offer it plays exactly the layers room Pause paused; without one (every
        layer was paused on its own) it plays every paused layer, so Play never does nothing.

        A paused watched video plays again when room Pause paused it, or when nothing else would resume
        (it was paused in its own window). While the room is paused for that video (``reason: 'video'``)
        only the video plays and the room's offer stays for after it."""
        with self.lock:
            offer = _copy(self.resume_offer)
            identity = self.active.get('id') if self.active else None
            paused = [layer for layer in self.PAUSABLE if (self.live.get(layer) or {}).get('status') == 'Paused']
            video = self.video if (self.video or {}).get('status') == 'Paused' else None
            presenter_paused = bool(self.presenter_unit and self.presenter_paused)
        watching = bool(offer and offer.get('reason') == 'video')
        play_video = bool(video and (video.get('transport_paused') or not offer or watching))
        if not offer and not (self.active and paused) and not play_video and not presenter_paused:
            raise SessionError('There is no paused room to resume')
        if offer and identity != offer['session_id'] and not play_video:
            raise SessionError('The paused room has changed; choose it again to resume')
        keep_offer = play_video and watching
        layers = (offer.get('with_video') or [] if keep_offer else offer['layers'] if offer else
                  paused if self.active else [])
        for layer in layers:
            self._control(layer)('play')
            self.live[layer]['status'] = 'Playing'
        if play_video:
            self._video_control('play')
        if presenter_paused:
            self._resume_presenter()
        with self.lock:
            if not keep_offer:
                self.resume_offer = None
            elif self.resume_offer:
                self.resume_offer.pop('with_video', None)
                self.resume_offer['layers'] = [layer for layer in self.resume_offer['layers'] if layer not in layers]
                if not self.resume_offer['layers']:
                    self.resume_offer = None
            if play_video and self.video is video:
                video['status'] = 'Playing'
                video.pop('transport_paused', None)
                self.video_epoch += 1
        self._changed()
        return {'message': 'Video resumed' if keep_offer else 'Room resumed'}

    def transport(self, action='toggle'):
        """The one room Play/Pause that MPRIS, media keys and roomctl share with the window's button:
        Pause is Quiet, Play is Resume, and a room with nothing left to resume is entered again."""
        if action not in ('toggle', 'pause', 'play'):
            raise SessionError('Choose toggle, pause or play')
        audible = self.audible()
        if action == 'pause' or (action == 'toggle' and audible):
            if not audible:
                return {'message': 'The room is already quiet'}
            return self.quiet(pause_presenter=True)
        if audible:
            return {'message': 'The room is already playing'}
        with self.lock:
            offer, active = self.resume_offer, _copy(self.active)
            paused = any((self.live.get(layer) or {}).get('status') == 'Paused' for layer in self.PAUSABLE)
            video_paused = (self.video or {}).get('status') == 'Paused'
            presenter_paused = bool(self.presenter_unit and self.presenter_paused)
        if offer or (active and paused) or video_paused or presenter_paused:
            return self.resume()
        if active:
            return self.enter({'recipe': active, '_play': None})
        raise SessionError('Choose a room first')

    def _layer_leaves_offer(self, name):
        """A layer paused, played or stopped on its own is the user's choice: room Resume leaves it alone."""
        with self.lock:
            offer = self.resume_offer
            if offer and name in offer.get('layers', []):
                offer['layers'] = [layer for layer in offer['layers'] if layer != name]
                if not offer['layers']:
                    self.resume_offer = None

    def stop(self):
        self._invalidate()
        errors = {}
        for layer, control in (('music', self.backend.music_control),
                               ('atmosphere', self.backend.atmosphere_control),
                               ('picture', self.backend.picture_control)):
            try:
                control('stop')
            except (OSError, ValueError, hub.HubError) as error:
                if self.live.get(layer, {}).get('status') != 'Stopped':
                    errors[layer] = str(error)
        try:
            extra_video = getattr(self.backend, 'extra_video_control', None)
            if extra_video:
                extra_video('stop')
        except (OSError, ValueError, hub.HubError) as error:
            errors['video'] = str(error)
        with self.lock:
            if self.verified_audio:
                self.verified_audio.close()
                self.verified_audio = None
                self.verified_record = None
                self.verified_digest = None
            if 'music' not in errors and not self.recovery_blocked and self.verified_units:
                self.worker.submit(self._recover_verified_players, list(self.verified_units))
            self.active = None
            self.program = None
            self.resume_offer = None
            self.atmosphere_attempt = None
            self.video = None
            self.video_epoch += 1
            self.live = {name: {'status': 'Stopped'} for name in self.live}
            self.errors.update(errors)
        # Restoring optional remote lighting must not hold the urgent Stop RPC
        # behind a network request. The adapter serializes its own snapshot and
        # restore operations against an activation that is still finishing.
        self.worker.submit(self._home_action, 'restore_room_scene')
        self._changed()
        return {'message': 'Room stopped', 'errors': errors}

    def leave(self, seconds=1.2):
        seconds = float(seconds)
        if not math.isfinite(seconds) or not 0 <= seconds <= 30:
            raise SessionError('Choose a fade from 0 to 30 seconds')
        if not seconds:
            return self.stop()
        return self._fade(seconds, leave=True)

    def _fade(self, seconds, leave=False):
        """Leaving ends everything in flight. A wind-down ends only an earlier wind-down: Dim the scene keeps
        running beside it, and it runs on through Pause, Break and a layer's own pause (the level it has reached
        is applied while the music plays; at its end the music stops, playing or paused)."""
        with self.lock:
            rewind = not leave and (self.transition or {}).get('kind') == 'wind_down'
            generation, _cancel = self._invalidate(keep_timers=not leave)
            self._cancel_fade()
            fade = self.fade_generation
        if rewind and self.active and self.live.get('music', {}).get('status') in ('Playing', 'Paused'):
            # A second wind-down starts from the room's level, not from where the first had faded to.
            restored = self._effective(self.active['music'].get('volume', 50))
            try:
                self.backend.music_control('volume', restored)
                self.live['music']['volume'] = restored
            except (OSError, ValueError, hub.HubError) as error:
                self.errors['music'] = str(error)
        started = time.monotonic()
        volumes = {layer: self.live.get(layer, {}).get('volume', 0) or 0
                   for layer in ('music', 'atmosphere')}
        self.transition = {'kind': 'leave' if leave else 'wind_down', 'seconds': seconds, 'id': generation}
        if not leave:
            self.timer_ends['wind_down'] = self.clock() + seconds
        def tick():
            if self.closed or fade != self.fade_generation:
                return
            progress = min(1, (time.monotonic() - started) / seconds)
            for layer in ('music', 'atmosphere') if leave else ('music',):
                if self.live.get(layer, {}).get('status') == 'Playing' and fade == self.fade_generation:
                    try:
                        control = self.backend.music_control if layer == 'music' else self.backend.atmosphere_control
                        control('volume', volumes[layer] * (1 - progress))
                    except (OSError, ValueError, hub.HubError) as error:
                        self.errors[layer] = str(error)
            if progress >= 1:
                if leave:
                    self.stop()
                else:
                    music = dict(self.live.get('music') or {})
                    try:
                        self.backend.music_control('stop')
                    except (OSError, ValueError, hub.HubError) as error:
                        self.errors['music'] = str(error)
                    self.transition = None
                    self.timer_ends.pop('wind_down', None)
                    if music.get('status') == 'Playing':
                        # The music has faded to nothing: one bell rings out where it was, at the level it played at
                        # (the layer's own, read now, with the room volume and mute as they are now).
                        self._ring('closing', (self.active or {}).get('room_id'), self.active or {}, self.generation)
                    self.live['music']['status'] = 'Stopped'
                    self._layer_leaves_offer('music')   # ended while paused: Play has no music to bring back
                self._changed()
                return
            self.timer = threading.Timer(min(.2 if leave else 2, seconds / 10), tick)
            self.timer.daemon = True
            self.timer.start()
        tick()
        self._changed()
        return {'message': 'Leaving room' if leave else 'Music will fade while atmosphere continues'}

    def layer(self, args):
        name, action, value = args.get('layer'), args.get('action'), args.get('value')
        if name not in ('music', 'atmosphere', 'picture'):
            raise SessionError('Choose Music, Atmosphere or Picture')
        if action in ('stop', 'pause'):
            self._invalidate(keep_timers=True)
            if action == 'stop' and name == 'music' and 'wind_down' in self.timer_ends:
                self._cancel_fade()     # nothing left to wind down; the next music starts at the room's level
        if self.ducked is not None and name in ('music', 'atmosphere') and action in ('volume', 'mute', 'muted'):
            # An intentional adjustment during a call belongs to the user. A
            # later call-end event must not overwrite it with an old level.
            self.ducked.pop(name, None)
            self.duck_manual.add(name)
        generation = args.get('_request_generation', self.generation)
        cancel = args.get('_cancel_event', self.cancel)
        if generation != self.generation or cancel.is_set():
            return {'message': 'Room update cancelled'}
        if action == 'place':
            action, value = 'placement', args.get('placement')
        if action == 'openness':
            action = 'window'
        if action == 'sequence' and name == 'picture':
            return self.sequence(args.get('minutes', 30))
        if action in ('next', 'previous') and name == 'music':
            return self.queue_step(1 if action == 'next' else -1)
        if action == 'next' and name == 'atmosphere':
            return self._atmosphere_next()
        if action in ('select', 'retry'):
            if name == 'atmosphere':
                selection = {key: args[key] for key in ('kind', 'source_id', 'url', 'name', 'volume', 'muted', 'window_open', 'reference', 'resolver') if key in args}
                if action == 'retry' and self.active:
                    # What failed last, when that was a new choice: the room's stored ambience is still the one
                    # before it (or none), and retrying that would retry nothing (UXQ-03).
                    selection = _copy(self.atmosphere_attempt or self.active['atmosphere'])
                elif self.active:
                    for field in ('volume', 'muted'):
                        selection.setdefault(field, self.active['atmosphere'].get(field, 20 if field == 'volume' else False))
                selection.setdefault('kind', 'radio' if selection.get('reference') or selection.get('url') else 'local')
                with self.lock:
                    self.atmosphere_generation += 1
                    layer_generation = self.atmosphere_generation
                    self.atmosphere_eof_attempted = None
                    self.atmosphere_pending = False
                    self.atmosphere_attempt = _copy(selection) if selection.get('kind') != 'none' else None
                actual_layer = self.backend.start_atmosphere(self._scaled(selection), cancel)
                with self.lock:
                    if layer_generation == self.atmosphere_generation:
                        self.atmosphere_attempt = None
                self._commit_atmosphere(selection, actual_layer)
                if self.active and generation == self.generation and not cancel.is_set():
                    with self.lock:
                        if layer_generation == self.atmosphere_generation:
                            self.active['atmosphere'] = selection
            elif name == 'picture':
                if not self.active:
                    raise SessionError('Enter a room first')
                picture = _copy(self.active['picture'])
                if 'enabled' not in args:
                    picture['enabled'] = True
                if args.get('preset_id') and args['preset_id'] != picture.get('preset_id'):
                    # A saved local view must never fall back to a previously pasted URL.
                    picture.pop('url', None)
                picture.update({key: args[key] for key in ('preset_id', 'enabled', 'still', 'placement', 'display') if key in args})
                self._start_picture(picture, cancel)
                if generation == self.generation and not cancel.is_set():
                    self.active['picture'] = picture
            else:
                if not self.active:
                    raise SessionError('Choose a room first')
                return self.enter({'recipe': self._capture(), '_play': None})
        elif name == 'picture' and action in ('still', 'motion'):
            if not self.active:
                raise SessionError('Enter a room first')
            picture = _copy(self.active['picture'])
            picture['still'] = bool(args.get('still', True)) if action == 'still' else False
            self._start_picture(picture, cancel)
            if generation == self.generation and not cancel.is_set():
                self.active['picture'] = picture
        else:
            operation = {'music': self.backend.music_control, 'atmosphere': self.backend.atmosphere_control,
                         'picture': self.backend.picture_control}[name]
            operation(action, self._effective(level(value)) if action == 'volume' and self.room_volume < 100 else value)
            if action in ('pause', 'play', 'toggle', 'play-pause', 'stop'):
                self._layer_leaves_offer(name)
            if self.active:
                field = {'window': 'window_open', 'placement': 'placement', 'volume': 'volume'}.get(action)
                if field:
                    self.active[name][field] = value
                if action == 'stop':
                    if name == 'music':
                        self.live.setdefault('music', {})['status'] = 'Stopped'
                        self.media = {}
                        self.auto_advance_pending = False
                    elif name == 'atmosphere':
                        self.active[name]['kind'] = 'none'
                    elif name == 'picture':
                        self.active[name]['enabled'] = False
        with self.lock:
            if generation != self.generation or cancel.is_set():
                return {'message': 'Room update cancelled'}
            self.errors.pop(name, None)
            if name == 'atmosphere':
                self.atmosphere_attempt = None
            if self.active:
                self.last_session = _copy(self.active)
                self._persist()
        self.refresh()
        if name == 'atmosphere' and action in ('select', 'retry'):
            self._route_preferred()
        return {'message': name.capitalize() + ' updated'}

    def _start_picture(self, picture, cancel):
        if 'cancel' in inspect.signature(self.backend.start_picture).parameters:
            return self.backend.start_picture(picture, cancel=cancel)
        return self.backend.start_picture(picture)

    @staticmethod
    def _commit_atmosphere(selection, actual):
        if not isinstance(actual, dict) or not actual.get('reference'):
            return
        selection['source_id'] = actual.get('id', selection.get('source_id'))
        if not selection.get('collection_reference'):
            queue = actual.get('queue') or []
            selection['queue'] = _copy(queue)
            selection['queue_index'] = 0
            if queue:
                selection['collection_reference'] = _copy(actual['reference'])
                selection['reference'] = _copy(queue[0])

    def _atmosphere_next(self, automatic=False):
        with self.lock:
            if not self.active or self.atmosphere_pending or self.transition:
                raise SessionError('There is no next background track')
            selection = _copy(self.active['atmosphere'])
            queue = selection.get('queue') or []
            index = selection.get('queue_index', 0) + 1
            if not 0 <= index < len(queue):
                if automatic:
                    self.errors['atmosphere'] = 'Background queue exhausted'
                    return {'message': 'Background queue exhausted'}
                raise SessionError('There is no next background track')
            selection.update(reference=queue[index], queue_index=index)
            expected, layer_generation, cancel = self.generation, self.atmosphere_generation, self.cancel
            self.atmosphere_pending = True

        def advance():
            try:
                actual = self.backend.start_atmosphere(self._scaled(selection), cancel)
                self._commit_atmosphere(selection, actual)
                with self.lock:
                    if (not cancel.is_set() and expected == self.generation
                            and layer_generation == self.atmosphere_generation and self.active):
                        self.active['atmosphere'] = selection
                        self.last_session = _copy(self.active)
                        self.errors.pop('atmosphere', None)
                        self._persist()
            except (OSError, ValueError, hub.HubError) as error:
                with self.lock:
                    if not cancel.is_set() and expected == self.generation and layer_generation == self.atmosphere_generation:
                        self.errors['atmosphere'] = str(error)
            finally:
                with self.lock:
                    if expected == self.generation and layer_generation == self.atmosphere_generation:
                        self.atmosphere_pending = False
                self._changed()
        self.worker.submit(advance)
        return {'accepted': True, 'message': 'Changing background track'}

    def _prefetch_more(self):
        """(Under the lock.) While the last known track of a station plays, ask for what it goes on with, so the
        next track is there when this one ends; a request for a station that no longer plays is dropped."""
        job, program = self.more, self.program
        if job is not None and (program is None or job['run'] != program.run):
            job['cancel'].set()
            self.more = job = None
        if program is not None and program.wants_more() and (job is None or job['state'] != 'asking'):
            self._ask_more(program)

    def _ask_more(self, program, step=None):
        """(Under the lock.) Ask once, off the lock, for the related music `program` goes on with. A `step` (Next,
        or the end of a track) waits for the answer and is taken when it lands, unless the session moved on."""
        job = self.more
        if job is not None and job['run'] == program.run and job['state'] == 'asking':
            if step is not None:
                job['step'] = step
            return
        if job is not None:
            job['cancel'].set()
        self.more = job = {'run': program.run, 'state': 'asking', 'cancel': threading.Event(), 'step': step,
                           'ask': program.asking()}
        try:
            self.more_worker.submit(self._more_answer, job)
        except RuntimeError:            # closing
            self.more = None

    def _more_answer(self, job):
        found = self._station_continuation(job['ask']['reference'], job['ask']['seeds'], job['cancel'])
        with self.lock:
            if self.more is not job or job['cancel'].is_set() or self.closed:
                return
            program = self.program if self.program is not None and self.program.run == job['run'] else None
            if program is None:
                self.more = None
                return
            if found is None:
                self.more = dict(job, state='failed', step=None)   # the step goes on as it would without it
            else:
                self.more = None
                program.go_on_with(found)
            step = job['step']
            if step is not None and step[2] != self.generation:
                step = None                                         # paused, stopped or changed since: no step
                self.auto_advance_pending = False
        if step is not None:
            try:
                self.queue_step(step[0], step[1])
            except SessionError as error:
                with self.lock:
                    self.errors['music'] = str(error)
        self._changed()

    def queue_step(self, step, automatic=False):
        with self.lock:
            expected_generation = self.generation
            if not self.active:
                raise SessionError('Choose a library album or playlist first')
            recipe = self._capture()
            music = recipe['music']
            if self.program and music.get('station') and step > 0:
                if self.program.wants_more():
                    job = self.more if self.more is not None and self.more['run'] == self.program.run else None
                    if job is None or job['state'] == 'asking':
                        self._ask_more(self.program, (step, automatic, expected_generation))
                        return {'accepted': True, 'message': 'Finding more music like this'}
                    self.more = None    # the last request failed: go on as the station would without it
                next_program = _copy(self.program)
                queued = next_program.override is not None
                item = next_program.next()
                if not item:
                    self.errors['music'] = 'Station queue exhausted'
                    self.auto_advance_pending = False
                    return {'message': 'Station queue exhausted'}
                music.update(reference=item, position=0, _station_continuation=True,
                             station=_copy(next_program.station))
                music.pop('collection_reference', None)
                if station_engine.in_order(next_program.station):
                    for field in ('url', 'resolver', 'queue', 'queue_index'):
                        music.pop(field, None)
                return self.enter({'recipe': recipe, '_automatic': automatic, '_request_generation': expected_generation,
                                   '_program_next': next_program,
                                   '_play': {'who': 'queued'} if queued else {'who': 'follow', 'mark': 'station'}})
            queue = music.get('queue') or []
            index = int(music.get('queue_index', 0)) + step
            if not 0 <= index < len(queue):
                raise SessionError('There is no next track' if step > 0 else 'There is no previous track')
            parent_reference = music.get('collection_reference') or music.get('reference')
            music.update(reference=queue[index], queue_index=index, position=0)
            music['collection_reference'] = parent_reference
            # Preparing a single track yields a one-item queue. Preserve the public
            # collection queue explicitly for subsequent Next/Previous operations.
            # The next item of an album or queue belongs to the run it follows.
            result = self.enter({'recipe': recipe, '_automatic': automatic, '_request_generation': expected_generation,
                                 '_play': {'who': 'follow'}})
            return result

    @staticmethod
    def _primary_speech(station, active):
        if station.get('speech') is True:
            return True
        for selection in ((active or {}).get(name) or {} for name in ('music', 'atmosphere')):
            reference = selection.get('reference') or {}
            kind = str(selection.get('kind') or reference.get('kind') or '').casefold()
            provider = str(reference.get('provider') or selection.get('provider') or '').casefold()
            identity = str(selection.get('id') or selection.get('source_id') or '').casefold()
            if (selection.get('live') is True or kind in ('twitch', 'podcast', 'youtube', 'live')
                    or provider in ('youtube', 'podcast')
                    or any(word in identity for word in ('youtube', 'twitch', 'podcast', 'live-channel'))):
                return True
        return False

    def _presenter_clip(self, station):
        used = {segment.get('source') for segment in self.presenter.segments
                if segment.get('outcome') == 'played' and segment.get('source')
                and segment.get('_station_id') == station.get('id')}
        for clip in (station.get('preferences') or {}).get('presenter_clips') or []:
            if (clip.get('allowed_placement') == 'between_tracks'
                    and clip.get('expires_at', float('inf')) >= self.clock()
                    and clip.get('source') not in used):
                return clip
        return None

    def _presenter_metadata(self, station, item):
        record = self._metadata_cached(item)
        if record or not isinstance(item, dict) or not item.get('id'):
            return record
        # A saved station source may name the opaque library origin used by the
        # captured metadata store.  The reference still selects the exact item;
        # display fields never become facts.
        for source in station.get('sources') or []:
            origin = source.get('source_id') if isinstance(source, dict) else None
            if not isinstance(origin, str):
                continue
            try:
                record = self.metadata_store.current(origin, item['id'])
            except (ValueError, OSError):
                continue
            if record:
                return record
        return None

    def _prepare_presenter(self, station, item, generation, cancel, ticket):
        """Provider work stays on the controller worker, outside the session lock."""
        try:
            try:
                record = self._presenter_metadata(station, item)
                segment, drop = self.presenter.prepare_slot(station, item, metadata_record=record,
                    primary_speech=self._primary_speech(station, self.active), clip=self._presenter_clip(station),
                    cancel=cancel)
            except Exception:
                # Whatever preparation did not anticipate is still just this slot's one dropped record.
                traceback.print_exc()
                segment, drop = None, ('presenter error', ())
            with self.lock:
                if ticket is not self.presenter_slot or self.closed or cancel.is_set():
                    # The slot already ended (late) or the session moved on: record nothing.
                    self.presenter.discard(segment)
                elif drop:
                    self.presenter.record_drop(*drop)
                    ticket['state'] = 'dropped'
                elif segment:
                    ticket.update(state='ready', segment=segment)
                else:
                    self.presenter_slot = None
        finally:
            self._changed()

    def _presenter_release_slot(self):
        ticket, self.presenter_slot = self.presenter_slot, None
        if ticket and ticket['segment']:
            self.presenter.discard(ticket['segment'])
        return ticket

    @staticmethod
    def _presenter_due(ends, setting):
        """The next verified end is a slot: the first one, then every `every_tracks` ends."""
        return bool(setting['enabled'] and ends % setting['budget']['every_tracks'] == 0)

    def _schedule_presenter(self, station, item, generation, cancel):
        """Prepare for the slot at the end of this track, if that end is a slot."""
        setting = presenter.preferences(station.get('presenter'))
        if not item or not self._presenter_due(self.presenter_ends, setting):
            return
        with self.lock:
            if self.presenter_slot is not None:
                return
            ticket = self.presenter_slot = {'state': 'pending', 'segment': None}
        self.presenter_worker.submit(self._prepare_presenter, _copy(station), _copy(item), generation, cancel, ticket)

    def _presenter_then_next(self, generation):
        """Use only prepared slots; late work is dropped and music continues at once."""
        station = self.program.station if self.program else ((self.active or {}).get('music', {}).get('station') or {})
        setting = presenter.preferences(station.get('presenter'))
        ticket, self.presenter_slot = self.presenter_slot, None
        due = self._presenter_due(self.presenter_ends, setting)
        self.presenter_ends += 1
        if not due:
            if ticket and ticket['segment']:
                self.presenter.discard(ticket['segment'])
            self.queue_step(1, automatic=True)
            return
        segment = ticket and ticket['segment']
        if not segment:
            # A prepare-time drop is this slot's one record; otherwise preparation is late.
            if not ticket or ticket['state'] == 'pending':
                self.presenter.record_drop('late')
            self.queue_step(1, automatic=True)
            return
        if self._primary_speech(station, self.active):
            # Speech began on another layer since preparation (ruling 8).
            self.presenter.discard(segment)
            self.presenter.record_drop('primary speech source', segment.get('sources', ()))
            self.queue_step(1, automatic=True)
            return
        self.presenter_slot_pending = True
        duration, level_value, muted = min(segment['duration'], segment['_max_seconds']), self.presenter.level, self.presenter.muted
        slot_cancel = self.cancel
        def play_slot():
            unit = None
            try:
                if slot_cancel.is_set():
                    self.presenter.discard(segment)
                    return
                unit = self.backend.start_presenter(segment, level_value, muted)
                with self.lock:
                    if generation == self.generation:
                        self.presenter.record_played(segment)
                        with self.presenter_pause:
                            self.presenter_unit = unit
                            self.presenter_caption = {'text': segment.get('text'),
                                                      'room_id': (self.active or {}).get('room_id')}
                            self.presenter_pause.notify_all()
                        self._changed()     # the caption shows
                # Muting does not alter the programme clock. Room Pause does: its
                # own clock stops until Play, while invalidation ends the slot.
                remaining = duration
                with self.presenter_pause:
                    self.presenter_remaining = remaining
                    self.presenter_paused = False
                while remaining > 0 and not slot_cancel.is_set():
                    with self.presenter_pause:
                        while self.presenter_paused and not slot_cancel.is_set():
                            self.presenter_pause.wait(.2)
                        if slot_cancel.is_set():
                            break
                        started = time.monotonic()
                        self.presenter_pause.wait(remaining)
                        if not self.presenter_paused:
                            remaining = max(0., remaining - (time.monotonic() - started))
                        self.presenter_remaining = remaining
            except (OSError, ValueError, hub.HubError, AttributeError):
                self.presenter.discard(segment)
                self.presenter.record_drop('audio unavailable', segment.get('sources', ()))
            finally:
                try: self.backend.stop_presenter(unit)
                except (OSError, ValueError, hub.HubError, AttributeError): pass
                self.presenter.discard(segment)
                with self.lock:
                    if self.presenter_unit == unit:
                        self.presenter_unit = None
                        self.presenter_caption = None
                        with self.presenter_pause:
                            self.presenter_paused = False
                            self.presenter_remaining = 0.
                            self.presenter_pause.notify_all()
                    if generation == self.generation:
                        self.presenter_slot_pending = False
                    if generation == self.generation and not self.cancel.is_set():
                        self.queue_step(1, automatic=True)
                self._changed()
        self.presenter_play_worker.submit(play_slot)

    def _route_preferred(self):
        if not self.settings.get('preferred_output'):
            return
        try:
            import audio_devices
            audio_devices.route(self.settings['preferred_output'], remember=False)
        except (ImportError, OSError, ValueError) as error:
            self.errors['output'] = str(error)

    def sequence(self, minutes=30):
        duration = float(minutes)
        if not math.isfinite(duration) or not 0 <= duration <= 1440:
            raise SessionError('Choose a lighting sequence from 0 to 1440 minutes')
        self.lighting_generation += 1
        identity = self.lighting_generation
        if self.lighting_timer:
            self.lighting_timer.cancel()
            self.lighting_timer = None
        self.timer_ends.pop('dim', None)
        if not duration:
            ambience.set_lighting(0.)
            return {'message': 'Original room lighting restored'}
        if self.settings.get('reduced_motion'):
            raise SessionError('Turn off reduced motion before starting changing room lighting')
        started = time.monotonic()
        self.timer_ends['dim'] = self.clock() + duration * 60
        def tick():
            if self.closed or self.lighting_generation != identity:
                return
            progress = min(1., (time.monotonic() - started) / (duration * 60))
            if progress >= 1:
                self.timer_ends.pop('dim', None)
            try:
                ambience.set_lighting(progress)
            except (OSError, ValueError) as error:
                self.errors['picture'] = str(error)
                return
            if progress < 1:
                self.lighting_timer = threading.Timer(5, tick)
                self.lighting_timer.daemon = True
                self.lighting_timer.start()
        tick()
        return {'message': 'Room lighting will slowly move from dusk to night'}

    def apply_settings(self, values):
        # {'undo': True} among the values marks an Undo: the values put back what a change replaced, so the
        # placement "chosen" mark goes back to what it was before that change instead of being set. Old clients
        # never send it; it is not a setting and is never stored.
        restore = False
        if isinstance(values, dict) and 'undo' in values:
            values = dict(values)
            restore = values.pop('undo') is True
        allowed = {'placement', 'still', 'reduced_motion', 'living_light', 'preferred_output',
                   'pause_on_disconnect', 'duck_on_call', 'headphones', 'preferred_display', 'display',
                   'lighting_sequence', 'keep_controls', 'follow_hours', 'captions', 'arrival_chimes', 'video_placement'}
        if not isinstance(values, dict) or set(values) - allowed:
            raise SessionError('Unknown room setting')
        if 'captions' in values and values['captions'] is not None and not isinstance(values['captions'], bool):
            raise SessionError('Captions are on, off, or follow the system')
        if 'arrival_chimes' in values and not isinstance(values['arrival_chimes'], bool):
            raise SessionError('Arrival chimes must be on or off')
        if values.get('placement', self.settings['placement']) not in ('9', 'here', 'pin', 'pip'):
            raise SessionError('Choose a supported picture location')
        if 'video_placement' in values and values['video_placement'] not in VIDEO_PLACEMENTS:
            raise SessionError('Choose where videos play: window or popped')
        if 'video_placement' in values and self.video is not None:
            self._move_video(values['video_placement'])      # Preferences moves a playing video too
        if 'video_placement' in values and self.video is None:
            # The toggle moves what shows: while Watch runs only the video moves, and the paused vista
            # adopts the placement when Watch ends (_vista_follows).
            self._move_vista(values['video_placement'])
        routing = {key: values[key] for key in ('preferred_output', 'pause_on_disconnect', 'duck_on_call', 'headphones') if key in values}
        adapter, prior_routing = None, None
        try:
            import audio_devices
            adapter = audio_devices
        except ImportError:
            pass
        with self.lock:
            previous = _copy(self.settings)
            if routing and adapter is not None:
                prior_routing = adapter.settings()
                # The routing file is atomic. If it cannot be written, neither
                # the session's settings nor its durable return offer changes.
                adapter.configure(**routing)
            self.settings = dict(previous, **values)
            chosen_before = self.placement_chosen
            chimes_before = self.arrival.chimes
            if 'placement' in values:
                if restore:
                    self.placement_chosen = getattr(self, '_placement_chosen_undo', chosen_before)
                else:
                    self._placement_chosen_undo = chosen_before   # what an Undo of this change restores
                    self.placement_chosen = True
            try:
                if 'arrival_chimes' in values:
                    self.arrival.chimes = values['arrival_chimes']
                    self.arrival.save()
                    if not values['arrival_chimes']:
                        self._silence_chimes()      # takes effect at once: a chime ringing now ends
                self._persist()
            except (OSError, ValueError):
                self.settings = previous
                if 'arrival_chimes' in values:
                    self.arrival.chimes = chimes_before
                    try:
                        self.arrival.save()
                    except (OSError, ValueError):
                        pass
                self.placement_chosen = chosen_before
                if prior_routing is not None:
                    try:
                        adapter.configure(**prior_routing)
                    except (OSError, ValueError) as rollback_error:
                        self.errors['output'] = 'Could not restore audio preferences: ' + str(rollback_error)
                raise
        if 'preferred_output' in values and values['preferred_output']:
            self._route_preferred()
        if 'headphones' in values and bool(values['headphones']) != bool(previous.get('headphones')):
            self.worker.submit(self._follow_headphones)
        self._changed()
        return {'message': 'Room preferences saved'}

    def _follow_headphones(self):
        """The Headphones switch changed while sound plays: move a running bed and a running local score to the
        other presentation and change nothing else (levels, mute, pause, the picture and the lights stay as they
        are). The new file is made (or found) first, so the old sound plays on until it is ready; a score being
        made for the presentation just left is cancelled by the change itself (atmosphere_catalogue.source)."""
        with self.lock:
            if self.closed:
                return
            generation, cancel = self.generation, self.cancel
            music = _copy((self.active or {}).get('music') or {})
            live_music = dict(self.live.get('music') or {})
        try:
            audio_layers.follow_presentation(cancel)
        except (OSError, ValueError, hub.HubError) as error:
            with self.lock:
                if generation == self.generation and not cancel.is_set() and 'cancelled' not in str(error):
                    self.errors['atmosphere'] = str(error)
        if music.get('kind') == 'local' and live_music.get('status') in ('Playing', 'Paused'):
            try:
                self.backend.start_music(self._source({'music': music}), cancel)
                if live_music.get('volume') is not None:
                    self.backend.music_control('volume', live_music['volume'])
                if live_music.get('muted'):
                    self.backend.music_control('muted', True)
                if live_music.get('status') == 'Paused':
                    self.backend.music_control('pause')
            except (OSError, ValueError, hub.HubError) as error:
                with self.lock:
                    if generation == self.generation and not cancel.is_set() and 'cancelled' not in str(error):
                        self.errors['music'] = str(error)
        self.refresh()

    def _set_policy_status(self, state):
        changed = state != self.policy_status
        self.policy_status = state
        if changed:
            self._changed()   # audio_policy is part of the snapshot

    def poll_policy(self):
        try:
            import audio_devices
            state = audio_devices.poll_policy(detect_calls=bool(self.settings.get('duck_on_call')))
        except (ImportError, OSError, ValueError) as error:
            self._set_policy_status({'error': str(error)})
            return
        self._set_policy_status(state)
        reader = accessibility.screen_reader_enabled()
        if reader != self._screen_reader:
            changed, self._screen_reader = self._screen_reader is not None, reader
            if changed:
                self._changed()     # captions follow the screen reader until the listener chooses
        if state.get('disconnect') and (self.transition or any(
                self.live.get(name, {}).get('status') == 'Playing' for name in ('music', 'atmosphere'))):
            self.quiet()
        if state.get('duck') or (state.get('call_active') and self.settings.get('duck_on_call')):
            if self.ducked is None:
                self.ducked = {}
                self.duck_manual.clear()
            for name in ('music', 'atmosphere'):
                live = self.live.get(name) or {}
                identity = self._layer_identity(name)
                existing = self.ducked.get(name)
                if existing and existing['identity'] == identity:
                    continue
                if name in self.duck_manual:
                    continue
                if live.get('status') == 'Playing' and live.get('volume') is not None:
                    self.ducked[name] = {'volume': live['volume'], 'identity': identity}
                    control = self.backend.music_control if name == 'music' else self.backend.atmosphere_control
                    control('volume', live['volume'] * .2)
        elif self.ducked is not None:
            for name, saved in self.ducked.items():
                if saved['identity'] == self._layer_identity(name):
                    control = self.backend.music_control if name == 'music' else self.backend.atmosphere_control
                    control('volume', saved['volume'])
            self.ducked = None
            self.duck_manual.clear()

    def _layer_identity(self, name):
        selection = (self.active or {}).get(name) or {}
        return (selection.get('source_id') or selection.get('id'), selection.get('url'),
                repr(selection.get('reference')))

    def dispatch(self, action, args=None):
        """Run one registered action (see ACTIONS); the socket layer serves stream actions."""
        args = args or {}
        spec = action_spec(action)
        spec.check(args)
        if spec.stream:
            raise SessionError(action + ' streams over the session socket')
        return spec.handler(self, args)

    @action('inspect')
    @action('get')
    def _act_inspect(self, args):
        if args.get('fields') == []:
            # Version probe (session_client): no snapshot and no controller lock, so it
            # stays cheap under load and for any snapshot size. A protocol-1 controller
            # ignores the argument and returns its whole snapshot, which has no version.
            return {'version': PROTOCOL_VERSION}
        return dict(self.snapshot(), version=PROTOCOL_VERSION)

    @action('arrival.seen')
    def _act_arrival_seen(self, args):
        """The window put the first-run doorway on screen: it is never offered again by itself."""
        if self.doorway_state() == 'pending':
            self.mark_doorway('shown')
        return {'state': self.doorway_state()}

    @action('arrival.resolve', args={'outcome': 'text'})
    def _act_arrival_resolve(self, args):
        """The listener entered the proposed room or skipped it; asking again from Rooms never comes here."""
        outcome = args.get('outcome')
        if outcome not in ('entered', 'dismissed'):
            raise SessionError('The doorway ends as entered or dismissed')
        self.mark_doorway(outcome)
        return {'state': self.doorway_state()}

    @action('subscribe', args={'fields': 'list'}, stream=True)
    def _act_subscribe(self, args):
        raise SessionError('subscribe streams over the session socket')

    # Metadata handlers persist small records or start their own cancellable jobs,
    # so they return their actual result rather than a queued acknowledgement.
    @action('metadata.status')
    def _act_metadata_status(self, args):
        import metadata_pipeline
        return {'acoustid_ready': bool(metadata_pipeline.acoustid_client_key())}

    @action('metadata.configure_acoustid')
    def _act_metadata_configure_acoustid(self, args):
        import metadata_pipeline
        result = metadata_pipeline.configure_acoustid_client_key(args.get('client_key'))
        return {'message': 'AcoustID application key saved' if result['configured'] else 'AcoustID application key cleared', 'acoustid_ready': result['configured']}

    @action('metadata.list')
    def _act_metadata_list(self, args):
        page = self.metadata_store.export_page(limit=100)
        return {'records': page['records'], 'truncated': page['next_cursor'] is not None}

    @action('metadata.export')
    def _act_metadata_export(self, args):
        return self.metadata_store.export_page(cursor=args.get('cursor'), limit=args.get('limit', 50))

    @action('metadata.import')
    def _act_metadata_import(self, args):
        return {'imported': self.metadata_store.import_records(args.get('records'))}

    @action('metadata.inspect')
    def _act_metadata_inspect(self, args):
        return {'record': self.metadata_store.current(args.get('origin'), args.get('item_id'))}

    @action('metadata.lookup_reference')
    def _act_metadata_lookup_reference(self, args):
        return {'record': self._metadata_cached(args.get('reference'))}

    @action('metadata.jobs')
    def _act_metadata_jobs(self, args):
        with self.lock:
            return {'jobs': [{k: v for k, v in job.items() if not k.startswith('_')} for job in self.metadata_jobs.values()]}

    @action('metadata.cancel')
    def _act_metadata_cancel(self, args):
        with self.lock:
            job = self.metadata_jobs.get(args.get('job_id'))
            if not job:
                raise SessionError('Metadata job not found')
            job['_cancel'].set()
        return {'message': 'Cancellation requested'}

    @action('metadata.confirm_identity')
    def _act_metadata_confirm_identity(self, args):
        import metadata_pipeline
        with self.lock:
            job = self.metadata_jobs.get(args.get('job_id'))
            candidates = (job.get('result') or {}).get('candidates', []) if job and job['kind'] == 'match' and job['status'] == 'completed' else []
            selected = next ( (c for c in candidates if c['provider_id'] == args.get('provider_id')), None)
            if not selected or not job.get('_record') or job['_record'][0] != metadata_pipeline.library_origin():
                raise SessionError('Choose a candidate from the current library')
            origin, item_id = job['_record']
            record = self.metadata_store.current(origin, item_id)
            if not record:
                raise SessionError('Recording no longer available')
            revision = job.get('_revision')
            revision_hash = hashlib.sha256(json.dumps(revision, sort_keys=True, separators=(',', ':')).encode()).hexdigest() if revision is not None else None
            if not revision_hash or not any(x.get('name') == 'revision' and x.get('value') == revision_hash for x in record['identities']):
                raise SessionError('Recording changed; search again')
            identity = {'provider': selected['provider'], 'provider_id': selected['provider_id'], 'name': 'recording', 'method': 'user selected candidate', 'status': 'confirmed'}
            identities = [x for x in record['identities'] if not (x.get('provider') == 'MusicBrainz' and x.get('name') == 'recording')] + [identity]
            self._metadata_observe(origin, item_id, record['audio_sha256'], identities, record['features'])
        return {'message': 'Recording identity confirmed'}

    @action('metadata.match')
    def _act_metadata_match(self, args):
        return self._metadata_job('match', args)

    @action('metadata.analyze')
    def _act_metadata_analyze(self, args):
        return self._metadata_job('analyze', args)

    @action('metadata.enrich')
    def _act_metadata_enrich(self, args):
        return self._metadata_job('enrich', args)

    @action('metadata.review')
    def _act_metadata_review(self, args):
        if args.get('acknowledged') is not True:
            raise SessionError('Confirm that you reviewed the whole recording')
        if args.get('classification') not in ('instrumental', 'vocal', 'spoken', 'unknown'):
            raise SessionError('Choose a review classification')
        return self._metadata_job('review', args)

    @action('metadata.revoke')
    def _act_metadata_revoke(self, args):
        with self.lock:
            for job in self.metadata_jobs.values():
                if job.get('_record') == (args.get('origin'), args.get('item_id')) and job['status'] in ('queued', 'running'):
                    job['_cancel'].set()
            record = self.metadata_store.current(args.get('origin'), args.get('item_id'))
            if not record or not record['audio_sha256']:
                raise SessionError('Recording not found')
            self.metadata_store.revoke(record['origin'], record['item_id'], record['audio_sha256'])
            self._check_pending_review()
        return {'message': 'Review revoked'}

    # Station handlers persist small local recipes or schedule their own
    # cancellable playback work. Lists and edits return their actual result.
    @action('station.list')
    def _act_station_list(self, args):
        with self.lock:
            return {'stations': self.stations()}

    @action('station.get', args={'id': 'text'})
    def _act_station_get(self, args):
        """One whole station, for its page. Opening a station the service keeps also ends its New mark."""
        with self.lock:
            station = self._find_station(args.get('id'))
            if station is None:
                raise SessionError('Station not found')
            self._online_seen(station['id'])
            return {'station': station}

    @action('station.recent')
    def _act_station_recent(self, args):
        with self.lock:
            return {'recent': _copy(self.station_history)}

    @action('station.save')
    def _act_station_save(self, args):
        return self._save_station(args, update=False)

    @action('station.update', args={'preferences': 'object'})
    def _act_station_update(self, args):
        return self._save_station(args, update=True)

    def _save_station(self, args, update):
        with self.lock:
            if self.transition:
                raise SessionError('Wait until the current room change finishes before saving a station')
            existing = next((s for s in self.stations() if s['id'] == args.get('id')), None)
            if update:
                if not existing:
                    raise SessionError('Station not found')
                value = dict(existing, preferences=dict(existing['preferences'], **(args.get('preferences') or {})))
            else:
                value = args.get('station')
            station = station_engine.normalize(value)
            if not existing and online_stations.is_online(station['id']) and not any(
                    s['id'] == station['id'] for s in self.stations()) and self._find_station(station['id']):
                raise SessionError('This station is kept online; keep a copy to change it here')
            if (self.active and self.active.get('music', {}).get('station', {}).get('id') == station['id']
                    and station['preferences'].get('speech') == 'Strict instrumental'):
                raise SessionError('Strict instrumental cannot be enabled while an unverified source is playing; stop it first')
            hub.save_json(self.directory / 'stations.json', [s for s in self.stations() if s['id'] != station['id']] + [station])
            if self.program and self.program.station['id'] == station['id']:
                self.program.station = _copy(station)
                self.program.retune()
                if station['preferences'].get('speech') == 'Likely instrumental':
                    self._schedule_analysis(self.program.candidates)
                if self.active:
                    self.active['music']['station'] = _copy(station)
                    self.last_session = _copy(self.active)
                    self._persist()
            return {'message': 'Station saved', 'station': station}

    @action('presenter.configure', args={'enabled': 'bool', 'budget': 'object', 'muted': 'bool', 'level': 'number'})
    def _act_presenter_configure(self, args):
        with self.lock:
            target = args.get('id') or ((self.program.station if self.program else ((self.active or {}).get('music', {}).get('station') or {})).get('id'))
            current = next((item for item in self.stations() if item['id'] == target), None)
            if not current:
                raise SessionError('Choose a saved station first')
            if 'muted' in args:
                self.presenter.muted = args['muted']
                if self.presenter_unit:
                    self.backend.presenter_control(self.presenter_unit, 'muted', args['muted'])
            if 'level' in args:
                self.presenter.level = level(args['level'])
                if self.presenter_unit:
                    self.backend.presenter_control(self.presenter_unit, 'level', self.presenter.level)
            setting = presenter.preferences(dict(current.get('presenter') or {}, **{key: args[key] for key in ('enabled', 'budget') if key in args}))
            saved = dict(current, presenter=setting)
            hub.save_json(self.directory / 'stations.json', [s for s in self.stations() if s['id'] != target] + [saved])
            if self.program and self.program.station['id'] == target:
                self.program.station = saved
            return {'message': 'Music only' if not setting['enabled'] else 'Presenter updated', 'presenter': self.presenter.snapshot(saved)}

    @action('presenter.feedback')
    def _act_presenter_feedback(self, args):
        target = args.get('id') or ((self.program.station if self.program else ((self.active or {}).get('music', {}).get('station') or {})).get('id'))
        station = next((item for item in self.stations() if item['id'] == target), {})
        current = presenter.preferences(station.get('presenter'))
        less = dict(current['budget'])
        if less['every_tracks'] < 20:
            less['every_tracks'] = min(20, less['every_tracks'] + 2)
        elif less['max_seconds'] > 5:
            less['max_seconds'] -= 1
        return self._act_presenter_configure({'id': target,
                                               'enabled': False if args.get('action') == 'music_only' else current['enabled'],
                                               'budget': less})

    @action('station.play_next')
    def _act_station_play_next(self, args):
        with self.lock:
            if not self.program or not self.active or self.transition:
                raise SessionError('Start a library station first')
            self.program.play_next(args.get('item'))
            return {'message': 'Added to play next'}

    @action('station.feedback')
    def _act_station_feedback(self, args):
        with self.lock:
            if not self.program or not self.active or self.transition:
                raise SessionError('Start a library station first')
            self.program.feedback(args.get('rating'))
            saved_memory = self.station_memory.get(self.program.station['id']) or {}
            self.station_memory[self.program.station['id']] = {'liked_artists': sorted(self.program.liked_artists)[-100:],
                                                               'disliked': [list(x) for x in list(self.program.disliked)[-100:]],
                                                               'reset_at': saved_memory.get('reset_at', -1)}
            self._persist()
            return {'message': 'Upcoming selections updated'}

    @action('station.reset_memory')
    def _act_station_reset_memory(self, args):
        with self.lock:
            identity = args.get('id')
            if self.transition:
                raise SessionError('Wait until the current room change finishes')
            if not any(s['id'] == identity for s in self.stations()):
                raise SessionError('Station not found')
            self.station_memory[identity] = {'reset_at': self.clock()}
            if self.program and self.program.station['id'] == identity:
                self.program.liked_artists.clear()
                self.program.disliked.clear()
                self.program.retune()
            self._persist()
            return {'message': 'Station memory reset'}

    @action('station.delete')
    def _act_station_delete(self, args):
        with self.lock:
            identity = args.get('id')
            if self.transition or (self.active and self.active.get('music', {}).get('station', {}).get('id') == identity):
                raise SessionError('Stop or leave this station before removing it')
            values = self.stations()
            index = next((i for i, s in enumerate(values) if s['id'] == identity), None)
            if index is None:
                raise SessionError('Station not found')
            hub.save_json(self.directory / 'stations.json', values[:index] + values[index + 1:])
            memory = self.station_memory.pop(identity, None)
            self._persist()
            # What Undo gives back (station.restore): the station where it was listed and what it learned.
            return {'message': 'Station removed',
                    'restore': {'station': _copy(values[index]), 'index': index, 'memory': _copy(memory)}}

    @action('station.restore', args={'station': 'object', 'index': 'number', 'memory': 'object'})
    def _act_station_restore(self, args):
        """Undo of Delete: the station back at its place in the list, with what it learned (likes, dislikes, a
        reset), as station.delete returned them."""
        with self.lock:
            if self.transition:
                raise SessionError('Wait until the current room change finishes before saving a station')
            station = station_engine.normalize(args.get('station'))
            values = [s for s in self.stations() if s['id'] != station['id']]
            index = args.get('index')
            index = min(max(int(index), 0), len(values)) if isinstance(index, (int, float)) and not isinstance(index, bool) else len(values)
            hub.save_json(self.directory / 'stations.json', values[:index] + [station] + values[index:])
            memory = args.get('memory')
            if isinstance(memory, dict):
                kept = {}
                if isinstance(memory.get('liked_artists'), list):
                    kept['liked_artists'] = [x for x in memory['liked_artists'] if isinstance(x, str)][-100:]
                if isinstance(memory.get('disliked'), list):
                    kept['disliked'] = [x for x in memory['disliked'] if isinstance(x, list) and len(x) == 3
                                        and all(isinstance(y, (str, type(None))) for y in x)][-200:]
                if isinstance(memory.get('reset_at'), (int, float)) and not isinstance(memory.get('reset_at'), bool):
                    kept['reset_at'] = memory['reset_at']
                if kept:
                    self.station_memory[station['id']] = kept
                    self._persist()
            return {'message': 'Station restored', 'station': station}

    @action('station.hold')
    def _act_station_hold(self, args):
        with self.lock:
            if not self.program or not self.active or self.transition or not isinstance(args.get('hold'), bool):
                raise SessionError('Choose whether to hold the current mood')
            self.program.hold = args['hold']
            return {'message': 'Mood held' if self.program.hold else 'Program arc resumed'}

    @action('station.seeds')
    def _act_station_seeds(self, args):
        """What New station's "From what you've been playing" starts from, for this machine's window only: recent
        plays of library music (name, artist and the play's private item key, newest first, the listener's own and
        the stations' picks, not someone else's) and the artists the listener gave "More like this"."""
        with self.lock:
            removed = set(self.history.removed)
            plays, seen = [], set()
            for play in self.history._newest_first():
                if (play['mark'] == 'someone_else' or not play.get('may_leave') or not play.get('name') or not play.get('item')
                        or play['item'] in seen or (play.get('artist') or '').casefold() in removed):
                    continue
                seen.add(play['item'])
                plays.append({key: play.get(key) for key in ('name', 'artist', 'item', 'mark', 'time')})
                if len(plays) >= 40:
                    break
            liked = []
            for memory in self.station_memory.values():
                for artist in (memory or {}).get('liked_artists') or [] if isinstance(memory, dict) else []:
                    if isinstance(artist, str) and artist.strip() and artist.casefold() not in liked + list(removed):
                        liked.append(artist.casefold())
            return {'plays': plays, 'liked_artists': liked[:20]}

    @action('history.list')
    def _act_history_list(self, args):
        limit = args.get('limit')
        if limit is not None and (not _is_number(limit) or not math.isfinite(limit) or limit < 0):
            raise SessionError('history.list: limit must be a number, zero or more')
        with self.lock:
            answer = self.history.listing(limit, leaving=args.get('leaving') is True)
            # An answer on its way over the link is bounded in bytes too: it must fit this socket and a link frame.
            return _copy(play_history.bounded(answer, ('plays',)) if args.get('leaving') is True else answer)

    @action('history.correct')
    def _act_history_correct(self, args):
        return self._correct_history(lambda: self.history.correct(
            args.get('id'), args.get('mark'), args.get('client'), leaving=args.get('leaving') is True))

    @action('taste.list')
    def _act_taste_list(self, args):
        with self.lock:
            answer = self.history.taste(leaving=args.get('leaving') is True)
            return _copy(play_history.bounded(answer, ('artists', 'from_chosen')) if args.get('leaving') is True else answer)

    @action('taste.correct')
    def _act_taste_correct(self, args):
        return self._correct_history(lambda: self.history.correct_taste(
            args.get('id'), args.get('removed'), args.get('client'), leaving=args.get('leaving') is True))

    def _correct_history(self, change):
        with self.lock:
            try:
                result = _copy(change())
            except play_history.HistoryError as error:
                raise SessionError(str(error)) from None
            self._history_changed()
        self._changed()
        return result

    @action('station.start')
    def _act_station_start(self, args):
        return self._start_station(args, replay=False)

    @action('station.replay')
    def _act_station_replay(self, args):
        return self._start_station(args, replay=True)

    def _start_station(self, args, replay):
        with self.lock:
            history = next((s for s in self.station_history if s['id'] == args.get('id')), None) if replay else None
            station = history['station'] if history else self._find_station(args.get('id')) if args.get('id') else None
            if not station and not replay and not args.get('id') and isinstance(args.get('station'), dict):
                # An unsaved run (STS decision 4): it plays like a station and enters Your stations only when saved.
                try:
                    station = station_engine.normalize(args['station'])
                except ValueError as error:
                    raise SessionError(str(error)) from None
            if not station:
                raise SessionError('Station not found')
            if replay and (not history or not history.get('tracks')):
                raise SessionError('This listening history has no recorded tracks to replay')
            previous = next((entry for entry in self.station_history if (entry.get('station') or {}).get('id') == station['id']), None)
            previous_index = (previous or {}).get('source_index', -1)
            if not isinstance(previous_index, int) or isinstance(previous_index, bool):
                previous_index = -1
            source_index = (history.get('source_index', 0) if history else (previous_index + 1) % len(station['sources']))
            if not isinstance(source_index, int) or not 0 <= source_index < len(station['sources']):
                source_index = 0
            start = args.get('index')
            if start is not None and (replay or not station_engine.in_order(station) or not isinstance(start, int)
                                      or isinstance(start, bool) or not 0 <= start < len(station['sources'])):
                raise SessionError('That track is not in this station')
            if station_engine.in_order(station):
                source_index = start or 0
            source = _copy(station['sources'][source_index])
            if history:
                source = {'reference': _copy(history['tracks'][0])}
            source['station'] = station
            source['station_source_index'] = source_index
            if start is not None:
                source['_station_from'] = start
            self._online_seen(station['id'])
            if history:
                source['_station_replay'] = _copy(history['tracks'])
            source['source_id'] = source.get('source_id') or source.get('id') or 'library'
            if self.active:
                source.setdefault('volume', self.active['music'].get('volume', 50))
                source.setdefault('muted', self.active['music'].get('muted', False))
            return self.enter({'music': source, 'link': args.get('link'), 'client': args.get('client')})

    @action('enter', args={'room_id': 'text', 'variant_id': 'text', 'recipe': 'object',
                           'music': 'object', 'atmosphere': 'object', 'picture': 'object'})
    def _act_enter(self, args):
        return self.enter(args)

    @action('return')
    def _act_return(self, args):
        if not self.last_session:
            raise SessionError('There is no previous room to return to')
        return self.enter({'recipe': _copy(self.last_session), '_play': None})

    @action('save', immediate=False, args={'music': 'object', 'atmosphere': 'object', 'picture': 'object'})
    def _act_save(self, args):
        return self.save(args)

    @action('variants')
    def _act_variants(self, args):
        return {'variants': self.variants()}

    @action('rename')
    def _act_rename(self, args):
        return self.rename(args)

    @action('delete')
    def _act_delete(self, args):
        hub.save_json(self.directory / 'room-variants.json', [v for v in self.variants() if v['id'] != args.get('id')])
        return {'message': 'Saved room removed'}

    @action('room_volume')
    def _act_room_volume(self, args):
        return self.set_room_volume(args.get('value'), args.get('delta'))

    @action('quiet', args={'minutes': 'number'})
    def _act_quiet(self, args):
        return self.quiet(args.get('minutes'))

    @action('resume')
    def _act_resume(self, args):
        return self.resume()

    # Room Play/Pause for MPRIS, media keys and roomctl; Pause interrupts like Quiet.
    @action('transport', args={'action': 'text'})
    def _act_transport(self, args):
        return self.transport(args.get('action', 'toggle'))

    # Start opens a window (seconds): it is queued. Stop, and anything else, answers at once.
    @action('video', immediate=lambda args: args.get('action') != 'start',
            args={'action': 'text', 'url': 'text', 'name': 'text', 'placement': 'text', 'position': 'number',
                  'target': 'text'})
    def _act_video(self, args):
        if args.get('action') == 'start':
            return self.start_video(args)
        if args.get('action') == 'stop':
            return self.stop_video()
        if args.get('action') == 'placement':
            if args.get('target') == 'vista':
                return self.place_vista_only(args.get('placement'))
            return self.place_video(args.get('placement'))
        if args.get('action') == 'seek':
            return self.seek_video(args.get('position'))
        raise SessionError('Choose video start, stop, placement or seek')

    # Cancel a start still connecting (the Mix's Cancel): it answers at once, like Stop.
    @action('entry.cancel', args={'id': 'number'})
    def _act_entry_cancel(self, args):
        return self.cancel_entry(args)

    @action('stop')
    def _act_stop(self, args):
        return self.stop()

    @action('leave', args={'fade_seconds': 'number'})
    def _act_leave(self, args):
        return self.leave(args.get('fade_seconds', 1.2))

    @action('wind_down', args={'minutes': 'number'})
    def _act_wind_down(self, args):
        minutes = float(args.get('minutes', 30))
        if not math.isfinite(minutes) or not 0 <= minutes <= 1440:
            raise SessionError('Choose a wind down from 1 to 1440 minutes')
        if not minutes:
            self._cancel_fade()      # only the wind-down: Dim the scene and a Break keep running
            if self.active:
                restored = self._effective(self.active['music'].get('volume', 50))
                self.backend.music_control('volume', restored)
                if self.live.get('music', {}).get('status') in ('Playing', 'Paused'):
                    self.live['music']['volume'] = restored
            self._changed()
            return {'message': 'Wind down cancelled; music level restored'}
        return self._fade(minutes * 60)

    # Pause and Stop interrupt like Quiet; other layer changes wait their turn.
    @action('layer', immediate=lambda args: args.get('action') in ('pause', 'stop'),
            args={'layer': 'text', 'action': 'text', 'minutes': 'number'})
    def _act_layer(self, args):
        return self.layer(args)

    @action('picture', immediate=lambda args: args.get('action') in ('pause', 'stop'),
            args={'action': 'text', 'minutes': 'number'})
    def _act_picture(self, args):
        return self.layer(dict(args, layer='picture'))

    @action('settings')
    def _act_settings(self, args):
        # {'values': {...}}; a flat {'video_placement': ...} (the settings themselves) is read the same way.
        values = args.get('values')
        if values is None:
            values = {key: value for key, value in args.items() if not key.startswith('_')}
        return self.apply_settings(values or {})

    @action('online')
    def _act_online(self, args):
        reference = args.get('item')
        if not isinstance(reference, dict):
            raise SessionError('Choose a library item')
        if reference.get('provider') == 'link':
            return self.open_link({'url': reference.get('url'), 'destination': reference.get('route', 'music')})
        if reference.get('provider') == 'music_assistant' and reference.get('action') == 'transfer':
            import online_services
            online_services.ma_transfer(reference.get('source_player_id'), reference.get('player_id'))
            if self.active and self.active['music'].get('reference', {}).get('provider') == 'music_assistant':
                self.active['music']['reference']['player_id'] = reference['player_id']
                if getattr(self.backend, 'remote', None):
                    self.backend.remote['player_id'] = reference['player_id']
            return {'message': 'Music queue transferred; local atmosphere and picture stay here'}
        return self.enter({'music': {'reference': reference, 'name': reference.get('name', 'Library music'),
                                     'source_id': 'library', 'volume': 50, 'muted': False}})

    @action('music', args={'item': 'object', 'source_id': 'text'})
    def _act_music(self, args):
        item = args.get('item') or {}
        music = dict(item, source_id=item.get('id') or args.get('source_id'))
        if self.active:
            music.setdefault('volume', self.active['music'].get('volume', 50))
            music.setdefault('muted', self.active['music'].get('muted', False))
        options = {'music': music}
        if '_request_generation' in args:
            options['_request_generation'] = args['_request_generation']
        return self.enter(options)

    @action('atmosphere', immediate=False, args={'source_id': 'text', 'id': 'text'})
    def _act_atmosphere(self, args):
        return self.layer(dict(args, layer='atmosphere', action='select',
                               source_id=args.get('source_id') or args.get('id')))

    @action('link', immediate=False, args={'destination': 'text'})
    def _act_link(self, args):
        return self.open_link(args)

    def close(self):
        try:
            self.backend.stop_presenter(self.presenter_unit)
        except (OSError, ValueError, hub.HubError, AttributeError):
            pass
        self._presenter_release_slot()
        if self.verified_audio:
            self.verified_audio.close()
            self.verified_audio = None
        self.closed = True
        self._invalidate()
        if self.lighting_timer:
            self.lighting_timer.cancel()
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.presenter_worker.shutdown(wait=False, cancel_futures=True)
        self.presenter_play_worker.shutdown(wait=False, cancel_futures=True)
        with self.lock:
            if self.more is not None:
                self.more['cancel'].set()
        self.more_worker.shutdown(wait=False, cancel_futures=True)
        with self.lock:
            for job in self.metadata_jobs.values():
                job['_cancel'].set()
        self.metadata_worker.shutdown(wait=False, cancel_futures=True)
        self.analysis_worker.shutdown(wait=False, cancel_futures=True)
        try:
            import online_services
            online_services.close_playback_relay()
        except (ImportError, AttributeError):
            pass

    def open_link(self, args):
        url = args.get('url')
        destination = args.get('destination', 'music')
        import online_services
        descriptor = online_services.playable_link(url)     # an extensionless stream plays when its server says audio
        if destination not in descriptor['actions']:
            raise SessionError('This link cannot be sent to ' + destination + '; open its original service')
        url = descriptor['url']
        generation = args.get('_request_generation', self.generation)
        cancel = args.get('_cancel_event', self.cancel)
        if generation != self.generation or cancel.is_set():
            return {'message': 'Link action cancelled'}
        if destination == 'picture':
            picture = {'preset_id': 'pasted-link', 'url': url, 'enabled': True,
                       'still': False, 'placement': self.settings['placement'], 'display': self.settings.get('display')}
            self._start_picture(picture, cancel)
            if self.active and generation == self.generation and not cancel.is_set():
                self.active['picture'] = picture
                self.last_session = _copy(self.active)
                self._persist()
            return {'message': 'Silent picture opened'}
        if destination == 'atmosphere':
            import urllib.parse
            host = (urllib.parse.urlsplit(url).hostname or '').lower()
            resolver = host in ('youtube.com', 'www.youtube.com', 'music.youtube.com', 'm.youtube.com', 'youtu.be', 'twitch.tv', 'www.twitch.tv')
            return self.layer({'layer': 'atmosphere', 'action': 'select', 'kind': 'radio', 'url': url, 'resolver': resolver,
                               '_request_generation': generation, '_cancel_event': cancel})
        if destination != 'music':
            raise SessionError('Send this link to Music or Picture')
        import urllib.parse
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
        if host in ('youtube.com', 'www.youtube.com', 'music.youtube.com', 'm.youtube.com', 'youtu.be'):
            url = hub.youtube_video_url(url)
            item = {'id': 'youtube-video', 'name': 'YouTube audio', 'url': url, 'resolver': True}
        elif host in ('twitch.tv', 'www.twitch.tv'):
            url = audio_layers._url(url)
            item = {'id': 'twitch-channel', 'name': 'Twitch · ' + url.rstrip('/').rsplit('/', 1)[-1], 'url': url, 'resolver': True}
        else:
            item = {'id': 'custom-stream', 'name': 'Your stream', 'url': url}
        return self.dispatch('music', {'item': item, '_request_generation': generation})
