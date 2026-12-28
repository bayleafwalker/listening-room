"""Opt-in ambience replacements and the offline player's path boundary."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import atmosphere_catalogue as catalogue
import player_core


class LocalBedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, XDG_DATA_HOME=str(home), LISTENING_HUB_ASSETS=str(home / 'assets')))
        self.builtin = catalogue.asset_directory() / 'rain-glass.wav'
        self.builtin.parent.mkdir(parents=True)
        self.builtin.touch()
        self.local = home / 'listening-hub/atmospheres/rain-glass.wav'
        self.local.parent.mkdir(parents=True)

    def write_loop(self, path, width=3, seconds=40):
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((2, width, 24000, 0, 'NONE', 'not compressed'))
            audio.writeframes(bytes(width * 2 * 24000 * seconds))

    def test_local_loop_preserves_controls_and_has_separate_provenance(self):
        self.write_loop(self.local)
        item = catalogue.source('rain-glass', spatial='speakers')
        self.assertEqual(player_core.playback_url(item), str(self.local))
        self.assertTrue(item['outdoor'])
        self.assertEqual(item['license'], 'NOASSERTION')
        self.assertEqual(catalogue.bed_path('rain-glass', 'headphones'), self.local)
        other = self.local.parent / 'headphones' / self.local.name
        other.parent.mkdir()
        self.write_loop(other, width=2)
        self.assertEqual(catalogue.bed_path('rain-glass', 'headphones'), other)
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.local)
        self.assertFalse(catalogue.find('fireplace', 'speakers')['available'])

    def test_bad_header_wrong_length_and_truncation_fall_back(self):
        # A chunk extending past the RIFF container raises RuntimeError in wave.
        self.local.write_bytes(b'RIFF\x0c\0\0\0WAVEJUNK\x18\0\0\0')
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.builtin)
        self.local.write_bytes(b'broken')
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.builtin)
        self.write_loop(self.local, seconds=3)
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.builtin)
        self.write_loop(self.local)
        with self.local.open('r+b') as out:
            out.truncate(100)
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.builtin)
        self.assertEqual(catalogue.find('rain-glass', 'speakers')['provenance'], catalogue.NIGHT_PROVENANCE)

    def test_symlink_and_other_paths_do_not_become_playable(self):
        other = self.local.parent / 'unlisted.wav'
        self.write_loop(other)
        self.local.symlink_to(other)
        self.assertEqual(catalogue.bed_path('rain-glass', 'speakers'), self.builtin)
        for identity in ('rain-glass', 'unlisted', '../unlisted'):
            with self.assertRaises(player_core.HubError):
                player_core.playback_url(dict(source_id=identity, url=str(other)))


if __name__ == '__main__':
    unittest.main()
