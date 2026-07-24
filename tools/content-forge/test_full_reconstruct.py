import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("full_reconstruct.py")
SPEC = importlib.util.spec_from_file_location("content_forge_full_reconstruct", MODULE_PATH)
assert SPEC and SPEC.loader
full = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = full
SPEC.loader.exec_module(full)


class FullReconstructTests(unittest.TestCase):
    def test_melody_collapses_octave_duplicate_and_rejects_long_chromatic_note(self):
        raw = [
            {"start_seconds": 0.0, "end_seconds": 0.5, "midi": 55, "amplitude": 0.8},
            {"start_seconds": 0.0, "end_seconds": 0.4, "midi": 67, "amplitude": 0.3},
            {"start_seconds": 0.7, "end_seconds": 1.2, "midi": 58, "amplitude": 0.9},
            {"start_seconds": 1.4, "end_seconds": 1.8, "midi": 59, "amplitude": 0.8},
        ]
        melody = full.clean_melody(raw, full.PITCH_CLASSES["G"], "Major", 2.0)
        self.assertEqual([note.midi for note in melody], [55, 59])

    def test_theory_voicings_use_four_ordered_notes_with_bounded_motion(self):
        chords = [
            full.Chord(0.0, 3.0, 7, "maj7", 0.5),
            full.Chord(3.0, 3.0, 4, "min7", 0.5),
        ]
        voiced = full.voice_chords(chords)
        self.assertEqual(len(voiced[0].voicing), 4)
        self.assertEqual(tuple(sorted(voiced[0].voicing)), voiced[0].voicing)
        self.assertLessEqual(sum(abs(a - b) for a, b in zip(voiced[0].voicing, voiced[1].voicing)), 18)


if __name__ == "__main__":
    unittest.main()
