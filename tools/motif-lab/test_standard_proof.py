from pathlib import Path

import pretty_midi

from standard_proof import (
    DEFAULT_CHART,
    build_midis,
    drum_pattern,
    load_chart,
    parse_chord,
    voice_chord,
)


def test_public_domain_chart_has_complete_source_material() -> None:
    chart = load_chart(DEFAULT_CHART)
    assert chart.title == "After You've Gone"
    assert chart.year == 1918
    assert chart.bars == 20
    assert len(chart.melody) == 82
    assert len(chart.chords) == 31
    assert [(note.beat, note.pitch) for note in chart.melody[:4]] == [
        (0, 69),
        (0.5, 72),
        (1, 74),
        (1.5, 76),
    ]


def test_voicings_keep_chord_pitch_classes_and_move_smoothly() -> None:
    previous = None
    for symbol in ("F6/9", "Fm9", "Cmaj9", "Em7", "A7b9", "D9", "G13", "C6/9"):
        root, intervals = parse_chord(symbol)
        voicing = voice_chord(symbol, previous)
        expected = {(root + interval) % 12 for interval in intervals}
        assert {pitch % 12 for pitch in voicing} == expected
        if previous is not None:
            assert sum(abs(current - prior) for current, prior in zip(voicing, previous)) <= 22
        previous = voicing


def test_arrangement_midi_preserves_the_source_melody(tmp_path: Path) -> None:
    chart = load_chart(DEFAULT_CHART)
    _, stems, _ = build_midis(chart, tmp_path, 74, 20260717)
    rendered = pretty_midi.PrettyMIDI(str(stems["melody"]))
    assert [note.pitch for note in rendered.instruments[0].notes] == [note.pitch for note in chart.melody]
    assert len(rendered.instruments[0].notes) == len(chart.melody)


def test_drum_arrangement_is_seeded_and_changes_density() -> None:
    first = drum_pattern(20, 42)
    assert first == drum_pattern(20, 42)
    assert first != drum_pattern(20, 43)
    opening_hats = sum(hit.kind == "hat" and hit.beat < 16 for hit in first)
    middle_hats = sum(hit.kind == "hat" and 16 <= hit.beat < 32 for hit in first)
    assert middle_hats > opening_hats
