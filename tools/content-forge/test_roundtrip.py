import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np


MODULE_PATH = Path(__file__).with_name("roundtrip.py")
SPEC = importlib.util.spec_from_file_location("content_forge_roundtrip", MODULE_PATH)
assert SPEC and SPEC.loader
roundtrip = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = roundtrip
SPEC.loader.exec_module(roundtrip)


class RoundtripTests(unittest.TestCase):
    def test_decodes_compact_timing_without_scale_resnapping(self):
        report = {
            "bpm": 60,
            "sequences": [
                {
                    "phrase": 0,
                    "bars": 4,
                    "events": [
                        {
                            "step": 4,
                            "offset_ticks": 12,
                            "duration_ticks": 48,
                            "source_midi": 61,
                            "velocity": 90,
                        }
                    ],
                }
            ],
        }
        [note] = roundtrip.notes_from_report(report)
        self.assertAlmostEqual(note.start, 1.125)
        self.assertAlmostEqual(note.end, 1.625)
        self.assertEqual(note.midi, 61)

    def test_identical_synthesis_has_perfect_core_similarity(self):
        notes = [roundtrip.RenderNote(0.1, 0.5, 60, 100), roundtrip.RenderNote(0.8, 1.3, 64, 90)]
        audio = roundtrip.synthesize_neutral(notes, 2.0, roundtrip.TARGET_RATE)
        metrics = roundtrip.similarity(audio, audio.copy(), roundtrip.TARGET_RATE)
        self.assertGreater(metrics["frame_chroma_cosine"], 0.999)
        self.assertGreater(metrics["global_chroma_cosine"], 0.999)
        self.assertGreater(metrics["onset_f1_85ms"], 0.999)


if __name__ == "__main__":
    unittest.main()
