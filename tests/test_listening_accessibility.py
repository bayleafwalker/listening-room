"""Unit checks of src/accessibility.py: descriptions, hostile text, the captions rule (O16A implementation tests)."""
import unittest
from unittest import mock

import accessibility
import room_catalogue

SEASONAL = [r['id'] for r in room_catalogue.RECIPES if 'season' in r]


class Descriptions(unittest.TestCase):
    def test_every_authored_text_is_plain_and_distinct(self):
        texts = list(accessibility.AUTHORED.values())
        self.assertEqual(len(texts), 9 + len(SEASONAL))      # XMAS: the year-round nine and the seasonal rooms
        self.assertEqual(len(set(texts)), len(texts))     # XMAS: distinct, whatever the count
        for text in texts:
            self.assertTrue(80 <= len(text) <= 500, len(text))
            self.assertEqual(text, accessibility.clean(text))
            self.assertFalse(set('<>') & set(text))

    def test_clean_long_text_is_cut_after_a_whole_word(self):
        text = accessibility.clean('lamp ' * 1000)
        self.assertLessEqual(len(text), 600)
        self.assertTrue(text.endswith('lamp…'))

    def test_clean_hostile_and_non_text(self):
        self.assertEqual(accessibility.clean('a\tb\nc\x07d e'), 'a b c d e')
        for value in ('', '  \t ', ['a'], None, 5):
            self.assertIsNone(accessibility.clean(value))

    def test_release_text_replaces_authored_text_of_an_imported_view(self):
        room = {'id': 'night-drive', 'name': 'Night drive', 'view_imported': True, 'release_description': 'A frozen lake.'}
        self.assertEqual(accessibility.describe(room)['source'], 'release')
        room['release_description'] = None
        found = accessibility.describe(room)
        self.assertEqual(found['source'], 'fallback')
        self.assertIn('Night drive', found['description'])
        self.assertEqual(accessibility.describe({'id': 'night-drive', 'name': 'Night drive'})['source'], 'authored')

    def test_fallback_length_is_bounded_for_any_name(self):
        for name in ('x', 'n' * 5000, None):
            self.assertTrue(20 <= len(accessibility.fallback(name)) <= 200)


class Captions(unittest.TestCase):
    def test_choice_wins_over_the_system(self):
        for system in (False, True):
            with mock.patch.object(accessibility, 'screen_reader_enabled', return_value=system):
                self.assertEqual(accessibility.captions_state(None, 'x', 'r')['enabled'], system)
                on, off = accessibility.captions_state(True, 'x', 'r'), accessibility.captions_state(False, 'x', 'r')
                self.assertEqual((on['enabled'], on['choice'], on['text']), (True, 'on', 'x'))
                self.assertEqual((off['enabled'], off['choice'], off['text']), (False, 'off', None))
                self.assertEqual(accessibility.captions_state('maybe')['choice'], 'default')


if __name__ == '__main__':
    unittest.main()
