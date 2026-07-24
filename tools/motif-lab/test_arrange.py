from pathlib import Path

import pretty_midi

from arrange import VIBES, MotifEvent, arrange, infer_chords, load_motif, motif_signature


def fixture(path: Path) -> None:
    midi = pretty_midi.PrettyMIDI(initial_tempo=80)
    instrument = pretty_midi.Instrument(0)
    for beat, pitch in ((0, 60), (1.5, 63), (4, 67), (6.5, 70)):
        instrument.notes.append(pretty_midi.Note(80, pitch, beat * 0.75, (beat + 0.5) * 0.75))
    midi.instruments.append(instrument)
    midi.write(str(path))


def test_arrangements_preserve_the_motif(tmp_path: Path) -> None:
    source = tmp_path / "motif.mid"
    fixture(source)
    events, _ = load_motif(source)
    expected = motif_signature(events)
    for index, vibe in enumerate(VIBES):
        _, metadata = arrange(events, vibe, 100 + index)
        assert tuple(tuple(item) for item in metadata["motif_signature"]) == expected


def test_seed_is_reproducible(tmp_path: Path) -> None:
    source = tmp_path / "motif.mid"
    fixture(source)
    events, _ = load_motif(source)
    _, first = arrange(events, VIBES[0], 42)
    _, second = arrange(events, VIBES[0], 42)
    assert first == second


def test_chord_analysis_assigns_anticipated_attacks_to_the_next_bar() -> None:
    events = [
        MotifEvent(0, 2, 63, 80),
        MotifEvent(0.5, 2, 70, 80),
        MotifEvent(1, 2, 74, 80),
        MotifEvent(1.5, 2, 77, 80),
        MotifEvent(3.96, 2, 60, 80),
        MotifEvent(4.5, 2, 67, 80),
        MotifEvent(5, 2, 70, 80),
        MotifEvent(5.5, 2, 74, 80),
    ]
    chords = infer_chords(events, 2)
    assert [(chord.root, chord.quality) for chord in chords] == [(3, "maj9"), (0, "min9")]
