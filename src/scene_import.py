"""Import a promoted WorldWindow release as a local Listening Room scene.

The release and its review record are plain YAML files in the owner's
WorldWindow checkout; the master is a lossless FFV1 Matroska loop outside it.
Nothing from that checkout is copied here: this module verifies the recorded
decision and master digest, then writes its own delivery, poster, still and
provenance under ``$XDG_DATA_HOME/listening-hub/scenes/<scene>/``.

No network is used. All paths are local, and every write happens in a staging
directory that is only moved into place once the delivery is complete.
"""
from contextlib import contextmanager
from fractions import Fraction
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time

import yaml

RELEASE_SCHEMA = 'worldwindow.release/v1'
REVIEW_SCHEMA = 'worldwindow.review/v1'
PROVENANCE_SCHEMA = 'listening-hub.scene/v1'
DELIVERY = 'delivery.mp4'
POSTER = 'poster.png'
STILL = 'still.png'
PROVENANCE = 'provenance.json'
LOCK = '.scene-import.lock'
STALE_SECONDS = 60 * 60
WIDTH, HEIGHT = 1440, 810

_SAFE_SCENE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
_SHA256 = re.compile(r'[0-9a-fA-F]{64}')
_HASH_CACHE = {}


class SceneImportError(ValueError):
    """A release, master or delivery that cannot be used, in words a listener can act on."""


def _line(text):
    """One plain line, safe to print as a command's only diagnostic."""
    return ' '.join(str(text).replace('\x00', ' ').split())[:400]


def data_home():
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')


def scenes_root():
    return data_home() / 'listening-hub' / 'scenes'


def bundled_scenes_root():
    """The read-only scenes installed with the app, or the dev tree's src/bundled_scenes."""
    override = os.environ.get('LISTENING_HUB_BUNDLED_SCENES')
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parent / 'bundled_scenes'


def _scene_roots():
    """(root, source) pairs; imported scenes come first so they win over a bundled scene of the same name."""
    return ((scenes_root(), 'imported'), (bundled_scenes_root(), 'bundled'))


def _scene_dir(scene):
    return scenes_root() / scene


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _sha256_cached(path):
    """The file's digest, rehashed only when its stat changes (views are built often)."""
    try:
        info = path.stat()
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
    except OSError:
        return None
    cached = _HASH_CACHE.get(str(path))
    if cached and cached[0] == key:
        return cached[1]
    try:
        digest = _sha256_file(path)
    except OSError:
        return None
    _HASH_CACHE[str(path)] = (key, digest)
    return digest


def _master_identity(path):
    """The file's identity, so a swap or rewrite after hashing is noticed."""
    try:
        info = Path(path).stat()
    except OSError as error:
        raise SceneImportError('Cannot read the master %s: %s' % (path, error)) from None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _require_same_master(path, expected, when):
    if _master_identity(path) != expected:
        raise SceneImportError('The master changed %s; refusing an import whose verified bytes were not used' % when)


def _media_path(path):
    """An absolute path, so a name starting with '-' is never read as an ffmpeg option."""
    return str(Path(path).expanduser().resolve())


# ---- serializing imports and sweeping crashed attempts -------------------------------------

@contextmanager
def _import_lock():
    """One import at a time, through a lock file in the listening-hub data directory."""
    directory = data_home() / 'listening-hub'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(directory / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _reap(parent, wanted, now):
    try:
        children = list(parent.iterdir())
    except OSError:
        return
    for path in children:
        try:
            if path.is_symlink() or not path.is_dir() or not wanted(path.name):
                continue
            if now - path.stat().st_mtime > STALE_SECONDS:
                _discard(path)
        except OSError:
            continue


def _reap_stale():
    """Remove staging and old-copy folders left by a crashed import more than an hour ago."""
    now = time.time()
    _reap(data_home() / 'listening-hub', lambda name: name.startswith('.scene-import-'), now)
    _reap(scenes_root(), lambda name: name.startswith('.') and '.old-' in name, now)


# ---- YAML records ---------------------------------------------------------------------------

class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses a repeated key instead of silently keeping the last one."""

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError:
                raise yaml.constructor.ConstructorError(
                    'while constructing a mapping', node.start_mark,
                    'found an unhashable key', key_node.start_mark) from None
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    'while constructing a mapping', node.start_mark,
                    'found duplicate key %r' % key, key_node.start_mark)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


# A date such as `promoted: 2026-12-01` stays the text the release wrote, not a date object.
_UniqueKeyLoader.add_constructor('tag:yaml.org,2002:timestamp',
                                 lambda loader, node: loader.construct_scalar(node))


def _read_yaml(path):
    """Read a YAML mapping; unknown keys (including nested ones) are ignored by the caller."""
    try:
        text = path.read_text(encoding='utf-8')
    except OSError as error:
        raise SceneImportError('Cannot read %s: %s' % (path, error)) from None
    except UnicodeDecodeError:
        raise SceneImportError('%s is not UTF-8 text' % path) from None
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as error:
        detail = ' '.join(str(error).split())[:300]
        raise SceneImportError('%s is not valid YAML: %s' % (path, detail)) from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SceneImportError('%s is not a YAML mapping' % path)
    return data


def _text(data, key, where):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SceneImportError('%s has no %s' % (where, key))
    return value.strip()


def _digest(data, key, where):
    value = _text(data, key, where)
    if not _SHA256.fullmatch(value):
        raise SceneImportError('%s %s is not a SHA-256 hex digest' % (where, key))
    return value.lower()


def _release_record(release_path):
    """Parse and validate the release and the review record it names."""
    release_path = Path(release_path).expanduser()
    if not release_path.is_file():
        raise SceneImportError('Release not found: %s' % release_path)
    release = _read_yaml(release_path)
    if release.get('schema') != RELEASE_SCHEMA:
        raise SceneImportError('Release schema is %r, not %s' % (release.get('schema'), RELEASE_SCHEMA))
    scene = _text(release, 'scene', 'Release')
    if not _SAFE_SCENE.fullmatch(scene):
        raise SceneImportError('Release scene %r is not a safe folder name' % scene)
    scene_digest = _text(release, 'scene_digest', 'Release')
    master_sha = _digest(release, 'master_sha256', 'Release')
    record_value = _text(release, 'record', 'Release')
    promoted = _text(release, 'promoted', 'Release')

    root = release_path.resolve().parent
    if root.name == 'releases':
        root = root.parent
    record_path = _record_path(root, record_value)
    review = _read_yaml(record_path)
    if review.get('schema') != REVIEW_SCHEMA:
        raise SceneImportError('Review schema is %r, not %s' % (review.get('schema'), REVIEW_SCHEMA))
    decision = _text(review, 'decision', 'Review')
    if decision != 'promote':
        raise SceneImportError('Review decision is %r, not promote' % decision)
    for key, expected in (('scene', scene), ('scene_digest', scene_digest),
                          ('master_sha256', master_sha)):
        value = _text(review, key, 'Review')
        if key == 'master_sha256':
            value = value.lower()
        if value != expected:
            raise SceneImportError('Review %s %r does not match the release %r' % (key, value, expected))
    return {
        'path': release_path,
        'release': release,
        'scene': scene,
        'scene_digest': scene_digest,
        'master_sha256': master_sha,
        'record': record_value,
        'record_path': record_path,
        'review': review,
        'promoted': promoted,
    }


def _record_path(root, value):
    """The record path, refused if it is absolute or leaves the checkout."""
    if '\\' in value:
        raise SceneImportError('Record path uses a backslash, not a path inside the checkout: %s' % value)
    relative = PurePosixPath(value)
    if relative.is_absolute():
        raise SceneImportError('Record path is absolute, not inside the checkout: %s' % value)
    if any(part == '..' for part in relative.parts):
        raise SceneImportError('Record path leaves the checkout: %s' % value)
    root = root.resolve()
    candidate = (root / Path(*relative.parts)).resolve()
    try:
        inside = os.path.commonpath((str(root), str(candidate))) == str(root)
    except ValueError:
        inside = False
    if not inside:
        raise SceneImportError('Record path leaves the checkout: %s' % value)
    if not candidate.is_file():
        raise SceneImportError('Record not found inside the checkout: %s' % value)
    return candidate


def _frame_rate(value):
    try:
        rate = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None
    if rate <= 0:
        return None
    return rate


def _rate_text(rate):
    """A frame rate in ffprobe's fraction form, so a reader can compare it exactly."""
    return '%d/%d' % (rate.numerator, rate.denominator)


def _probe(path, count_frames=False):
    """Width, height, frame rate and frame count for the first video stream."""
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        raise SceneImportError('ffprobe is required to read a scene master')
    command = [ffprobe, '-v', 'error', '-select_streams', 'v:0']
    if count_frames:
        command += ['-count_frames', '-show_entries', 'stream=width,height,avg_frame_rate,r_frame_rate,nb_read_frames']
    else:
        command += ['-show_entries', 'stream=width,height,avg_frame_rate,r_frame_rate,nb_frames']
    command += ['-of', 'json', _media_path(path)]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as error:
        raise SceneImportError('Cannot read %s: %s' % (path, error)) from None
    if result.returncode:
        raise SceneImportError('Cannot read %s as a video: %s' % (path, _line(result.stderr) or 'ffprobe failed'))
    try:
        streams = json.loads(result.stdout).get('streams') or []
    except ValueError:
        streams = []
    if not streams:
        raise SceneImportError('%s has no video stream' % path)
    stream = streams[0]
    try:
        width, height = int(stream['width']), int(stream['height'])
    except (KeyError, TypeError, ValueError):
        raise SceneImportError('%s has no readable picture size' % path) from None
    if width < 1 or height < 1:
        raise SceneImportError('%s has an empty picture size' % path)
    rate = _frame_rate(stream.get('avg_frame_rate')) or _frame_rate(stream.get('r_frame_rate'))
    if not rate:
        raise SceneImportError('%s has no readable frame rate' % path)
    frames = stream.get('nb_read_frames') if count_frames else stream.get('nb_frames')
    try:
        frames = int(frames)
    except (TypeError, ValueError):
        frames = None
    return {'width': width, 'height': height, 'rate': rate, 'frames': frames}


def _count_frames(path):
    """The exact number of video frames, counted by ffprobe."""
    info = _probe(path, count_frames=True)
    if not info['frames'] or info['frames'] < 1:
        raise SceneImportError('Cannot count the video frames in %s' % path)
    return info


def _ffmpeg_version(ffmpeg):
    try:
        result = subprocess.run([ffmpeg, '-version'], capture_output=True, text=True)
    except OSError as error:
        raise SceneImportError('ffmpeg is unavailable: %s' % error) from None
    first = result.stdout.splitlines()[0].strip() if result.stdout else 'ffmpeg'
    return first or 'ffmpeg'


def _filter(width, height, target_width=WIDTH, target_height=HEIGHT):
    """Keep the whole painting and fill any extra frame with a blurred enlargement, never black bars."""
    target = Fraction(target_width, target_height)
    if Fraction(width, height) == target:
        return '[0:v:0]scale=%d:%d:flags=lanczos,setsar=1,format=yuv420p[out]' % (target_width, target_height)
    return ('[0:v:0]split=2[bg][fg];'
            '[bg]scale=%d:%d:force_original_aspect_ratio=increase:flags=lanczos,'
            'crop=%d:%d,setsar=1,boxblur=24:2[bg2];'
            '[fg]scale=%d:%d:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg2];'
            '[bg2][fg2]overlay=(W-w)/2:(H-h)/2,format=yuv420p[out]'
            % (target_width, target_height, target_width, target_height, target_width, target_height))


def _transcode(ffmpeg, master, destination, width, height):
    command = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-i', _media_path(master),
               '-filter_complex', _filter(width, height),
               '-map', '[out]', '-an', '-sn', '-dn', '-c:v', 'libx264', '-preset', 'medium',
               '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
               '-fps_mode', 'passthrough', _media_path(destination)]
    _run(command, 'The scene could not be transcoded')
    return command


def _interrupt(_signum, _frame):
    """Turn a service stop into the same cleanup path as Ctrl+C while a scene is being written."""
    raise KeyboardInterrupt


def _run(command, failure):
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as error:
        raise SceneImportError('%s: %s' % (failure, error)) from None
    try:
        _out, err = process.communicate()
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if process.returncode:
        detail = _line(err) or 'exit status %d' % process.returncode
        raise SceneImportError('%s: %s' % (failure, detail))


def _still(ffmpeg, source, destination, source_width, source_height, width=WIDTH, height=HEIGHT):
    """One image of the source's frame 0, composed exactly like the delivery."""
    command = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-i', _media_path(source),
               '-frames:v', '1', '-filter_complex', _filter(source_width, source_height, width, height),
               '-map', '[out]', _media_path(destination)]
    _run(command, 'The scene poster or still could not be made')


def _write_provenance(directory, value):
    temporary = directory / ('.' + PROVENANCE + '.tmp')
    with open(temporary, 'w', encoding='utf-8') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write('\n')
    os.replace(temporary, directory / PROVENANCE)


def _provenance(release, master_info, delivery_sha, command, ffmpeg_version, room_id, local_room):
    record = release['review']
    value = {
        'schema': PROVENANCE_SCHEMA,
        'scene': release['scene'],
        'scene_digest': release['scene_digest'],
        'promoted': release['promoted'],
        'release': release['release'],
        'review': record,
        'record': {'path': release['record'], 'decision': record.get('decision')},
        'master': {
            'sha256': release['master_sha256'],
            'width': master_info['width'],
            'height': master_info['height'],
            'frames': master_info['frames'],
            'frame_rate': _rate_text(master_info['rate']),
        },
        'delivery': {
            'file': DELIVERY,
            'sha256': delivery_sha,
            'width': WIDTH,
            'height': HEIGHT,
            'frames': master_info['frames'],
            'frame_rate': _rate_text(master_info['rate']),
        },
        'transcode': {'command': command, 'ffmpeg_version': ffmpeg_version},
        'imported_at': time.time(),
    }
    if room_id:
        value['room_id'] = room_id
    if local_room:
        value['local_room'] = local_room
    return value


def _rename_exchange(first, second):
    """Atomically swap two directories on Linux, so a replacement has no missing moment."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, 'renameat2', None)
    if renameat2 is None:
        raise OSError('renameat2 is unavailable')
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    at_fdcwd = -100
    rename_exchange = 2
    if renameat2(at_fdcwd, os.fsencode(str(first)), at_fdcwd, os.fsencode(str(second)), rename_exchange) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _discard(path):
    """Remove a file or directory left in a staging or replacement step; never raise."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _shielded_cleanup(paths):
    """Discard leftovers while ignoring a second Ctrl+C or service stop."""
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGINT, signal.SIGTERM):
            try:
                previous[number] = signal.signal(number, signal.SIG_IGN)
            except (OSError, ValueError):
                pass
    try:
        for path in paths:
            _discard(path)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _move_into_place(staging, final):
    """Put a complete staging directory at `final`, replacing an old one without exposing a half scene."""
    if not final.exists():
        os.replace(staging, final)
        return
    try:
        _rename_exchange(staging, final)
    except OSError:
        old = final.with_name('.%s.old-%s' % (final.name, os.urandom(6).hex()))
        os.replace(final, old)
        try:
            os.replace(staging, final)
        except BaseException:
            os.replace(old, final)
            raise
        _shielded_cleanup([old])
    else:
        _shielded_cleanup([staging])


def _read_provenance(directory):
    try:
        value = json.loads((directory / PROVENANCE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _installed(directory, scene, delivery_sha):
    """True when this exact delivery's provenance is already the visible scene."""
    provenance = _read_provenance(directory)
    if not isinstance(provenance, dict) or provenance.get('scene') != scene:
        return False
    delivery = provenance.get('delivery') if isinstance(provenance.get('delivery'), dict) else {}
    return (isinstance(delivery.get('sha256'), str)
            and delivery['sha256'].lower() == delivery_sha.lower())


def _verify(directory, fresh=False):
    """(is usable, plain reason, provenance) for one scene folder. Never raises."""
    provenance = _read_provenance(directory)
    if not isinstance(provenance, dict):
        return False, 'provenance.json is missing or unreadable', None
    if provenance.get('scene') != directory.name:
        return False, 'provenance.json names a different scene', provenance
    delivery = provenance.get('delivery') if isinstance(provenance.get('delivery'), dict) else {}
    expected = delivery.get('sha256')
    if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
        return False, 'provenance.json has no delivery SHA-256', provenance
    path = directory / DELIVERY
    try:
        if not path.is_file():
            return False, 'delivery.mp4 is missing', provenance
        actual = _sha256_file(path) if fresh else _sha256_cached(path)
    except OSError:
        actual = None
    if actual is None:
        return False, 'delivery.mp4 could not be read; it may have been removed or changed', provenance
    if actual.lower() != expected.lower():
        return False, 'delivery.mp4 no longer matches its recorded SHA-256', provenance
    for name in (POSTER, STILL):
        try:
            present = (directory / name).is_file()
        except OSError:
            present = False
        if not present:
            return False, '%s is missing' % name, provenance
    return True, None, provenance


def _scene_name(provenance, directory):
    if isinstance(provenance, dict) and isinstance(provenance.get('scene'), str):
        return provenance['scene']
    return directory.name


def _display_name(scene):
    words = re.sub(r'[-_]+', ' ', scene).strip()
    return (words[:1].upper() + words[1:]) if words else scene


def release_description(provenance):
    """The release's optional `description` as recorded with the scene: text, or None (missing, blank, not text)."""
    release = provenance.get('release') if isinstance(provenance, dict) else None
    value = release.get('description') if isinstance(release, dict) else None
    return value[:20000] if isinstance(value, str) and value.strip() else None


def _view(directory, scene, bundled=False, provenance=None):
    return {
        'id': 'scene-' + scene,
        'name': _display_name(scene) + ' · WorldWindow loop',
        'url': str(directory / DELIVERY),
        'poster_path': str(directory / POSTER),
        'still_url': str(directory / STILL),
        'kind': 'local',
        'description': ('A WorldWindow loop bundled with Listening Room.' if bundled
                        else 'An imported WorldWindow loop for your listening room.'),
        'motion': 'The bundled scene loop.' if bundled else 'The imported scene loop.',
        'audio_tone': '',
        'accent': '#c79b68',
        'available': True,
        'imported': not bundled,
        'bundled': bundled,
        'scene': scene,
        'release_description': None if bundled else release_description(provenance),
    }


def _entry(directory, fresh=False):
    usable, reason, provenance = _verify(directory, fresh=fresh)
    return {
        'scene': _scene_name(provenance, directory),
        'path': str(directory),
        'verified': usable,
        'state': 'ready' if usable else 'unavailable',
        'reason': reason,
        'provenance': provenance,
        'files': {'delivery': str(directory / DELIVERY), 'poster': str(directory / POSTER),
                  'still': str(directory / STILL), 'provenance': str(directory / PROVENANCE)},
    }


def _directories(root):
    try:
        found = sorted(path for path in root.iterdir()
                       if path.is_dir() and not path.is_symlink() and not path.name.startswith('.'))
    except OSError:
        return []
    return found


def list_scenes(fresh=True):
    """Scene folders from both roots with provenance and verification state.

    A user import wins over a bundled scene of the same name; the bundled entry is then
    not repeated. A damaged bundled scene is still listed, with its reason, so `scene-list`
    can say why it is not offered.
    """
    entries, seen = [], set()
    for root, source in _scene_roots():
        for directory in _directories(root):
            entry = _entry(directory, fresh=fresh)
            if entry['scene'] in seen:
                continue
            seen.add(entry['scene'])
            entry['source'] = source
            entry['bundled'] = source == 'bundled'
            entries.append(entry)
    return entries


def _verified_scenes():
    """(directory, provenance, bundled) for each verified scene.

    A usable user import shadows a bundled scene of the same name; a damaged one does not, so
    the room keeps the bundled loop (scene-list still names the damaged import and its reason).
    """
    seen = set()
    for root, source in _scene_roots():
        for directory in _directories(root):
            usable, _reason, provenance = _verify(directory)
            scene = _scene_name(provenance, directory)
            if scene in seen or not usable or not isinstance(provenance, dict):
                continue
            seen.add(scene)
            yield directory, provenance, source == 'bundled'


def scene_views():
    """View presets for usable scenes from both roots, appended to `ambience.presets()`."""
    result = []
    for directory, provenance, bundled in _verified_scenes():
        result.append(_view(directory, _scene_name(provenance, directory), bundled=bundled, provenance=provenance))
    return result


def room_overrides():
    """{built-in room id: imported view id} for rooms asked to use a scene."""
    chosen = {}
    for directory, provenance, bundled in _verified_scenes():
        if bundled or not isinstance(provenance.get('room_id'), str):
            continue
        scene = _scene_name(provenance, directory)
        stamp = provenance.get('imported_at')
        stamp = stamp if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) else 0
        previous = chosen.get(provenance['room_id'])
        if previous is None or stamp >= previous[0]:
            chosen[provenance['room_id']] = (stamp, 'scene-' + scene)
    return {room: view for room, (_stamp, view) in chosen.items()}


def local_rooms():
    """Room recipes added by imports that asked for a new room, after the built-in rooms."""
    result = []
    for directory, provenance, bundled in _verified_scenes():
        if bundled:
            continue
        local = provenance.get('local_room')
        if not isinstance(local, dict) or not isinstance(local.get('name'), str) or not isinstance(local.get('source_id'), str):
            continue
        scene = _scene_name(provenance, directory)
        result.append({
            'id': 'local-' + scene,
            'name': local['name'],
            'subtitle': 'Imported scene',
            'source_id': local['source_id'],
            'view_ids': ('scene-' + scene,),
            'description': 'A local room with an imported WorldWindow scene.',
            'tags': ['imported', 'scene'],
            'local': True,
            'scene': scene,
        })
    return result


def _validate_options(room, new_room, source):
    if room and new_room:
        raise SceneImportError('Choose either --room or --new-room, not both')
    if source and not new_room:
        raise SceneImportError('--source is used with --new-room')
    if new_room and not source:
        raise SceneImportError('--new-room needs an existing --source')
    if room:
        import room_catalogue
        if room not in {recipe['id'] for recipe in room_catalogue.RECIPES}:
            raise SceneImportError('Room %r is not one of the built-in rooms' % room)
        return room, None
    if new_room:
        name = ' '.join(new_room.split())
        if not name:
            raise SceneImportError('The new room needs a name')
        if len(name) > 80 or any(ord(character) < 32 for character in name):
            raise SceneImportError('The new room name must be one line of at most 80 characters')
        try:
            sources = _sources()
        except Exception as error:
            raise SceneImportError('Cannot read the sound sources: %s' % error) from None
        selected = sources.get(source)
        if not selected:
            raise SceneImportError('Source %r is not in Listen' % source)
        if selected.get('kind') != 'radio':
            raise SceneImportError('Choose a direct radio source for the new room')
        return None, {'name': name, 'source_id': source}
    return None, None


def _sources():
    import listening_hub as hub
    return {item['id']: item for item in hub.sources() if isinstance(item, dict) and isinstance(item.get('id'), str)}


def _same_release(provenance, release):
    if not isinstance(provenance, dict):
        return False
    master = provenance.get('master') if isinstance(provenance.get('master'), dict) else {}
    record = provenance.get('record') if isinstance(provenance.get('record'), dict) else {}
    return (provenance.get('scene_digest') == release['scene_digest']
            and str(master.get('sha256', '')).lower() == release['master_sha256']
            and record.get('path') == release['record'])


def import_scene(release_path, master_path, room=None, new_room=None, source=None):
    """Verify, transcode and install one release. Raises SceneImportError with one plain line."""
    release = _release_record(release_path)
    room_id, local_room = _validate_options(room, new_room, source)
    if master_path is None:
        raise SceneImportError('Choose the master video with --master')
    master_path = Path(master_path).expanduser().resolve()
    if not master_path.is_file():
        raise SceneImportError('Master not found: %s' % master_path)
    before_hash = _master_identity(master_path)
    try:
        actual_master_sha = _sha256_file(master_path)
    except OSError as error:
        raise SceneImportError('Cannot read the master %s: %s' % (master_path, error)) from None
    _require_same_master(master_path, before_hash, 'while it was being read')
    master_identity = _master_identity(master_path)
    if actual_master_sha != release['master_sha256']:
        raise SceneImportError('Master SHA-256 is %s, not the release\'s %s' % (
            actual_master_sha, release['master_sha256']))

    # Everything above is read-only: nothing has been written for this import yet.
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise SceneImportError('ffmpeg is required to transcode a scene master')
    ffmpeg_version = _ffmpeg_version(ffmpeg)
    master_info = _probe(master_path, count_frames=False)
    master_info['frames'] = _count_frames(master_path)['frames']
    if master_info['frames'] < 1:
        raise SceneImportError('The master has no video frames')

    final = _scene_dir(release['scene'])
    delivery_sha = None
    installed = False
    previous_sigterm = None
    if threading.current_thread() is threading.main_thread():
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _interrupt)
    try:
        try:
            with _import_lock():
                _reap_stale()
                old_provenance = _read_provenance(final)
                if old_provenance is not None:
                    old_usable, _old_reason, _provenance_value = _verify(final, fresh=True)
                    if _same_release(old_provenance, release) and old_usable:
                        changed = False
                        if room_id is not None and old_provenance.get('room_id') != room_id:
                            old_provenance['room_id'] = room_id
                            old_provenance.pop('local_room', None)
                            changed = True
                        if local_room is not None and old_provenance.get('local_room') != local_room:
                            old_provenance['local_room'] = local_room
                            old_provenance.pop('room_id', None)
                            changed = True
                        if changed:
                            _write_provenance(final, old_provenance)
                            return {'status': 'updated', 'scene': release['scene'], 'path': str(final),
                                    'message': 'Scene %s is already imported; its room was updated.' % release['scene']}
                        return {'status': 'unchanged', 'scene': release['scene'], 'path': str(final),
                                'message': 'Scene %s is already imported; nothing changed.' % release['scene']}
                    # A different release: keep the room choice unless this import makes a new one.
                    if room_id is None and local_room is None:
                        if isinstance(old_provenance, dict):
                            room_id = old_provenance.get('room_id') if isinstance(old_provenance.get('room_id'), str) else None
                            local_room = old_provenance.get('local_room') if isinstance(old_provenance.get('local_room'), dict) else None

                # The staging folder lives beside `scenes/`; the visible scene folder is
                # created only when a complete scene is about to move into it.
                root = scenes_root()
                root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                staging = Path(tempfile.mkdtemp(dir=str(root.parent), prefix='.scene-import-'))
                try:
                    delivery_path = staging / DELIVERY
                    command = _transcode(ffmpeg, master_path, delivery_path,
                                         master_info['width'], master_info['height'])
                    delivery_info = _count_frames(delivery_path)
                    if delivery_info['frames'] != master_info['frames']:
                        raise SceneImportError('The delivery has %d frames, not the master\'s %d' % (
                            delivery_info['frames'], master_info['frames']))
                    if delivery_info['rate'] != master_info['rate']:
                        raise SceneImportError('The delivery runs at %s fps, not the master\'s %s fps' % (
                            delivery_info['rate'], master_info['rate']))
                    delivery_sha = _sha256_file(delivery_path)
                    # Both images come from the master's frame 0, so reduced motion does
                    # not inherit the delivery's loss, and they use the delivery's fill.
                    _still(ffmpeg, master_path, staging / STILL,
                           master_info['width'], master_info['height'])
                    _still(ffmpeg, master_path, staging / POSTER,
                           master_info['width'], master_info['height'], WIDTH // 2, HEIGHT // 2)
                    _require_same_master(master_path, master_identity, 'during the import')
                    provenance = _provenance(release, master_info, delivery_sha, command, ffmpeg_version,
                                             room_id, local_room)
                    _write_provenance(staging, provenance)
                    root.mkdir(mode=0o700, exist_ok=True)
                    _move_into_place(staging, final)
                    installed = True
                except BaseException:
                    committed = installed or (delivery_sha is not None
                                              and _installed(final, release['scene'], delivery_sha))
                    _shielded_cleanup([staging])
                    if not committed:
                        raise
                    installed = True
        finally:
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)
    except KeyboardInterrupt:
        # A signal after the swap must not report a completed import as cancelled.
        if not installed and not (delivery_sha is not None and _installed(final, release['scene'], delivery_sha)):
            raise
    return {'status': 'imported', 'scene': release['scene'], 'path': str(final),
            'message': 'Imported scene %s into %s.' % (release['scene'], final)}


def remove_scene(scene):
    """Remove one imported scene (and therefore its local room and room choice).

    A bundled scene is read-only: it is never deleted, and removing only a user import of
    the same name leaves the bundled scene in place.
    """
    if not isinstance(scene, str) or not _SAFE_SCENE.fullmatch(scene):
        raise SceneImportError('Scene name %r is not a safe folder name' % scene)
    directory = _scene_dir(scene)
    with _import_lock():
        _reap_stale()
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)
            return {'scene': scene, 'removed': True, 'message': 'Removed scene %s.' % scene}
        bundled = bundled_scenes_root() / scene
        if bundled.is_dir() and not bundled.is_symlink():
            raise SceneImportError('Scene %r is bundled with Listening Room and cannot be removed' % scene)
        raise SceneImportError('Scene %r is not imported' % scene)
