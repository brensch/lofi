import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("transcribe.py")
SPEC = importlib.util.spec_from_file_location("content_forge_transcribe", MODULE_PATH)
assert SPEC and SPEC.loader
transcribe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = transcribe
SPEC.loader.exec_module(transcribe)


class TranscribeTests(unittest.TestCase):
    def test_quantizes_timing_duration_velocity_and_scale_degree(self):
        notes = [
            transcribe.RawNote(0.01, 0.40, 60, 0.25),
            transcribe.RawNote(0.76, 1.10, 64, 1.0),
            transcribe.RawNote(1.51, 1.90, 67, 0.64),
            transcribe.RawNote(2.26, 2.50, 72, 0.49),
        ]
        [sequence] = transcribe.quantize_sequences(
            notes, bpm=80, key="C", mode="Major"
        )
        self.assertTrue(sequence["accepted"])
        self.assertEqual([0, 4, 8, 12], [event["step"] for event in sequence["events"]])
        self.assertEqual([0, 2, 4, 7], [event["degree"] for event in sequence["events"]])
        self.assertGreater(sequence["events"][0]["duration_ticks"], 1)
        self.assertEqual(sequence["packed_size_bytes"], 28)

    def test_keeps_polyphony_and_deduplicates_only_the_same_note(self):
        notes = [
            transcribe.RawNote(0.0, 0.3, 60, 0.4),
            transcribe.RawNote(0.01, 0.3, 67, 0.9),
            transcribe.RawNote(0.02, 0.3, 67, 0.2),
            transcribe.RawNote(0.75, 1.0, 64, 0.8),
            transcribe.RawNote(1.5, 1.8, 65, 0.8),
            transcribe.RawNote(2.25, 2.5, 67, 0.8),
        ]
        [sequence] = transcribe.quantize_sequences(
            notes, bpm=80, key="C", mode="Major"
        )
        self.assertEqual(sequence["duplicate_note_conflicts"], 1)
        self.assertEqual(
            [event["source_midi"] for event in sequence["events"][:2]], [60, 67]
        )

    def test_keeps_chromatic_notes_as_metadata_not_rejections(self):
        notes = [
            transcribe.RawNote(0.0, 0.3, 60, 0.8),
            transcribe.RawNote(0.75, 1.0, 61, 0.8),
            transcribe.RawNote(1.5, 1.8, 64, 0.8),
            transcribe.RawNote(2.25, 2.5, 67, 0.8),
        ]
        [sequence] = transcribe.quantize_sequences(
            notes, bpm=80, key="C", mode="Major"
        )
        self.assertTrue(sequence["accepted"])
        self.assertEqual(sequence["event_count"], 4)
        self.assertEqual(sequence["chromatic_event_count"], 1)


if __name__ == "__main__":
    unittest.main()
