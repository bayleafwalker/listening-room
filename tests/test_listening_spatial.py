"""O16S implementation checks: the Headphones preference, the two presentations' files and the cache rules.
The audio itself is measured by the independent oracles (test_listening_o16s_oracles.py)."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import hashlib
import atmosphere_catalogue as catalogue
import audio_layers
import audio_devices
import render_atmospheres as beds
import room_score


class Isolated(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'XDG_CONFIG_HOME': self.directory.name + '/config',
                                                   'XDG_CACHE_HOME': self.directory.name + '/cache',
                                                   'XDG_DATA_HOME': self.directory.name + '/data',
                                                   'LISTENING_HUB_ASSETS': self.directory.name + '/assets'})
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.directory.cleanup()


class Preference(Isolated):
    def test_off_until_chosen_and_persisted_without_touching_other_settings(self):
        self.assertEqual(audio_devices.spatial_profile(), 'speakers')
        audio_devices.configure(duck_on_call=True)
        audio_devices.configure(headphones=True)
        self.assertEqual(audio_devices.spatial_profile(), 'headphones')
        self.assertTrue(audio_devices.settings()['duck_on_call'])
        self.assertIsNone(audio_devices.settings()['preferred_output'])
        audio_devices.configure(headphones=False)
        self.assertEqual(audio_devices.spatial_profile(), 'speakers')
        with self.assertRaises(audio_devices.DeviceError):
            audio_devices.configure(headphones='yes')

    def test_beds_and_scores_follow_the_preference_at_the_time_they_start(self):
        assets = Path(self.directory.name) / 'assets' / 'atmospheres'
        (assets / 'headphones').mkdir(parents=True)
        for folder in (assets, assets / 'headphones'):
            (folder / 'rain-glass.wav').write_bytes(b'x')
        self.assertTrue(catalogue.find('rain-glass')['url'].endswith('atmospheres/rain-glass.wav'))
        self.assertTrue(catalogue.find('score-night-drive')['url'].endswith('night-drive-v2.' + room_score._extension()))
        audio_devices.configure(headphones=True)
        self.assertTrue(catalogue.find('rain-glass')['url'].endswith('atmospheres/headphones/rain-glass.wav'))
        self.assertTrue(catalogue.find('score-night-drive')['url'].endswith(
            'night-drive-v2-headphones.' + room_score._extension()))
        self.assertTrue(catalogue.find('rain-glass', 'speakers')['url'].endswith('atmospheres/rain-glass.wav'))

    def test_a_build_without_headphone_beds_plays_the_speaker_bed(self):
        assets = Path(self.directory.name) / 'assets' / 'atmospheres'
        assets.mkdir(parents=True)
        (assets / 'rain-glass.wav').write_bytes(b'x')
        audio_devices.configure(headphones=True)
        self.assertTrue(catalogue.find('rain-glass')['url'].endswith('atmospheres/rain-glass.wav'))

    def test_a_score_render_stops_when_the_preference_changes_and_the_other_one_is_made(self):
        made = []

        def ensure(room, cancel, spatial=None):
            made.append(spatial)
            if spatial == 'speakers':
                audio_devices.configure(headphones=True)      # the switch is turned during the first render
                self.assertTrue(cancel.is_set())              # and the render is told to stop
                raise ValueError('Room score cancelled')
            return Path('/x/' + spatial)
        with patch.object(room_score, 'ensure', ensure):
            self.assertEqual(Path(catalogue.source('score-night-drive')['url']), Path('/x/headphones'))
        self.assertEqual(made, ['speakers', 'headphones'])


class FollowingTheSwitch(Isolated):
    def run_follow(self, saved, live, url='/new/rain-glass.wav'):
        path = Path(self.directory.name) / 'overlay-source.json'
        path.write_text(__import__('json').dumps(saved))
        with patch.object(audio_layers, '_source_path', return_value=path), \
                patch.object(audio_layers, 'state', return_value=live), \
                patch.object(audio_layers, '_settings', return_value={'volume': 40, 'muted': False}), \
                patch.object(catalogue, 'source', return_value={'url': url}), \
                patch.object(audio_layers, 'start_local') as start, patch.object(audio_layers, 'control') as control:
            return audio_layers.follow_presentation(), start, control

    SAVED = {'kind': 'local', 'source_id': 'rain-glass', 'url': '/old/rain-glass.wav', 'window_open': 35}

    def test_a_playing_bed_is_replaced_by_the_other_file_with_its_level_and_window(self):
        moved, start, control = self.run_follow(self.SAVED, {'status': 'Playing', 'muted': False})
        self.assertTrue(moved)
        start.assert_called_once()
        self.assertEqual((start.call_args.args, start.call_args.kwargs['volume'], start.call_args.kwargs['window_open']),
                         (('rain-glass',), 40, 35))
        control.assert_not_called()

    def test_a_paused_bed_stays_paused(self):
        moved, start, control = self.run_follow(self.SAVED, {'status': 'Paused', 'muted': False})
        self.assertTrue(moved)
        self.assertEqual(start.call_args.kwargs['volume'], 0)           # never audible while it is being paused
        self.assertEqual([c.args for c in control.call_args_list], [('pause',), ('volume', 40)])

    def test_nothing_moves_when_nothing_plays_the_file_is_already_right_or_it_is_not_a_bed(self):
        self.assertFalse(self.run_follow(self.SAVED, None)[0])
        self.assertFalse(self.run_follow(self.SAVED, {'status': 'Playing'}, url='/old/rain-glass.wav')[0])
        self.assertFalse(self.run_follow(dict(self.SAVED, kind='radio'), {'status': 'Playing'})[0])


class Presentations(Isolated):
    def test_asset_build_writes_both_presentations_in_stereo(self):
        manifest = beds.write_assets(self.directory.name, rate=8000, seconds=4)
        self.assertEqual(manifest['channels'], 2)
        for item in beds.SOUNDS:
            for relative in (item['id'] + '.wav', 'headphones/' + item['id'] + '.wav'):
                with wave.open(str(Path(self.directory.name) / 'atmospheres' / relative)) as source:
                    self.assertEqual((source.getnchannels(), source.getsampwidth(), source.getframerate(),
                                      source.getnframes()), (2, 2, 8000, 32000))
        self.assertTrue(all('headphones' in sound['other_profiles'] for sound in manifest['sounds']))

    def test_one_presentation_goes_to_atmospheres(self):
        beds.write_assets(self.directory.name, rate=8000, seconds=4, spatial='headphones')
        self.assertTrue((Path(self.directory.name) / 'atmospheres' / 'rain-glass.wav').is_file())
        self.assertFalse((Path(self.directory.name) / 'atmospheres' / 'headphones').exists())
        with self.assertRaises(ValueError):
            beds.write_assets(self.directory.name, spatial='surround')

    def test_the_fold_down_keeps_the_level_in_both_presentations(self):
        for profile in beds.PROFILES:
            data = np.frombuffer(beds.render_spatial('fireplace', profile, 8000, 6).tobytes(), '<i2').astype(float)
            left, right = data[0::2], data[1::2]
            fold = (left + right) / np.sqrt(2)
            self.assertGreater(np.mean(fold ** 2), .8 * (np.mean(left ** 2) + np.mean(right ** 2)) / 2, profile)

    def test_layers_add_up_to_the_mono_bed(self):
        for item in beds.SOUNDS:
            layers = beds.layers_of(item['id'], 8000, 4)
            self.assertEqual(len(beds.flatten(layers)), 32000)
            self.assertEqual(beds.render(item['id'], 8000, 4), beds.normalise(beds.flatten(layers)))


class ScoreFiles(Isolated):
    def test_each_presentation_has_its_own_file_and_the_speaker_file_keeps_the_2_9_name(self):
        extension = room_score._extension()
        speakers, headphones = room_score.path_for('night-drive'), room_score.path_for('night-drive', 'headphones')
        self.assertEqual(speakers, room_score.path_for('night-drive', 'speakers'))
        self.assertEqual(speakers.name, 'night-drive-v2.' + extension)
        self.assertEqual(headphones.name, 'night-drive-v2-headphones.' + extension)
        with self.assertRaises(ValueError):
            room_score.path_for('night-drive', 'surround')

    def test_tidying_one_presentation_leaves_the_other_alone(self):
        directory = room_score.cache_directory()
        directory.mkdir(parents=True)
        names = ['night-drive-v1.ogg', 'night-drive-v1-headphones.ogg', 'night-drive-v2.ogg', 'night-drive-v2-headphones.ogg']
        for name in names:
            (directory / name).write_bytes(b'x')
        room_score._tidy('night-drive', directory / 'night-drive-v2-headphones.ogg', 'headphones')
        self.assertEqual(sorted(p.name for p in directory.iterdir()),
                         ['night-drive-v1.ogg', 'night-drive-v2-headphones.ogg', 'night-drive-v2.ogg'])

    def test_only_a_stereo_file_of_the_right_rate_and_length_is_used(self):
        folder = Path(self.directory.name)
        good = folder / 'good.wav'
        with wave.open(str(good), 'wb') as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(room_score.RATE)
            output.writeframes(bytes(4 * room_score.RATE * room_score.SECONDS))
        self.assertTrue(room_score._valid(good))
        (folder / 'empty.wav').write_bytes(b'')
        (folder / 'garbage.wav').write_bytes(b'not audio' * 500)
        mono = folder / 'mono.wav'
        with wave.open(str(mono), 'wb') as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(room_score.RATE)
            output.writeframes(bytes(2 * room_score.RATE * room_score.SECONDS))
        for name in ('empty.wav', 'garbage.wav', 'mono.wav'):
            self.assertFalse(room_score._valid(folder / name), name)
        self.assertFalse(room_score._valid(folder / 'missing.wav'))

    def test_a_good_cached_file_is_returned_without_a_render(self):
        path = room_score.path_for('night-drive', 'headphones')
        path.parent.mkdir(parents=True)
        with patch.object(room_score, '_valid', return_value=True):
            path.write_bytes(b'x')
            with patch('subprocess.Popen', side_effect=AssertionError('rendered')):
                self.assertEqual(room_score.ensure('night-drive', spatial='headphones'), path)

    # Frozen from the 2.9.2 render (af185b9): sha256 of the 16-bit samples of an 8 s, 16 kHz render. The speaker
    # presentation must stay this sound; if it has to change, bump room_score.VERSION so no old cache is served.
    FROZEN = {'midnight-library': '3c6b4b49a66f337a5a13110babc3fe3b309f1627de69c070c0518ca1a2f80d2d',
              'long-chant': '69cbb7f238540cd4b321174126a9636756d9b228c8139632d314d7fe89789325'}

    def test_the_speaker_score_is_pinned_to_the_2_9_render(self):
        self.assertEqual(room_score.VERSION, 2)
        for room, digest in self.FROZEN.items():
            samples = room_score.render(room, seconds=8, rate=16000, spatial='speakers')
            pcm = np.round(np.asarray(samples, float) * 32767).astype('<i2')
            self.assertEqual(hashlib.sha256(pcm.tobytes()).hexdigest(), digest, room)

    def test_the_speaker_score_is_what_2_9_made_and_the_headphone_score_is_not(self):
        old = room_score.render('midnight-library', seconds=10, rate=16000)
        self.assertTrue(np.array_equal(old, room_score.render('midnight-library', seconds=10, rate=16000, spatial='speakers')))
        wide = room_score.render('midnight-library', seconds=10, rate=16000, spatial='headphones')
        self.assertFalse(np.array_equal(old, wide))
        for samples in (old, wide):
            mid, side = (samples[:, 0] + samples[:, 1]) / np.sqrt(2), samples
            self.assertGreater(np.mean(mid ** 2), .9 * np.mean(side ** 2))


class MatchCharacter(unittest.TestCase):
    def band_db(self, x, rate):
        f = np.fft.rfftfreq(len(x), 1 / rate)
        p = np.abs(np.fft.rfft(x)) ** 2
        edges = 20 * 2 ** (np.arange(0, 30) / 3)
        edges = edges[edges < rate / 2]
        return np.array([10 * np.log10(p[(f >= a) & (f < b)].sum()) for a, b in zip(edges[:-1], edges[1:])])

    def test_a_gentle_tilt_is_matched(self):
        rate, n = 24000, 24000 * 8
        rng = np.random.default_rng(3)
        white = rng.standard_normal(n)
        tilt = np.fft.rfftfreq(n, 1 / rate)
        shaped = lambda db_per_octave: np.fft.irfft(np.fft.rfft(white) * 10 ** (db_per_octave * np.log2(np.maximum(tilt, 20) / 1000) / 20), n)
        stereo = np.stack([shaped(0), shaped(0)], axis=1)
        for slope, bound in ((0.0, 0.3), (1.0, 0.7)):    # a gentle tilt is matched (a steeper one is clamped at 6 dB)
            fixed = beds.match_character(np, stereo, shaped(slope), rate)
            leftover = self.band_db(fixed.mean(axis=1), rate) - self.band_db(shaped(slope), rate)
            leftover -= np.median(leftover)
            self.assertLess(np.abs(leftover).max(), bound, slope)

    def test_a_placed_bed_keeps_its_speakers_spectrum(self):
        rate = beds.RATE
        placed = beds.spatialise('fireplace', 'headphones')
        reference = beds.spatialise('fireplace', 'speakers').mean(axis=1)
        leftover = self.band_db(placed.mean(axis=1), rate) - self.band_db(reference, rate)
        leftover -= np.median(leftover)
        self.assertLess(np.abs(leftover).max(), 1.5)


if __name__ == '__main__':
    unittest.main()
