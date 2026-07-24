from pathlib import Path

import pretty_midi

from standard_proof import load_chart
from variant_proof import (
    BEATS,
    DEFAULT_CHART,
    VARIANTS,
    write_bass,
    write_drums,
    write_keys,
    write_melody,
)


def note_signature(path: Path):
    midi = pretty_midi.PrettyMIDI(str(path))
    return tuple(
        (note.pitch, round(note.start, 3), round(note.end - note.start, 3), note.velocity)
        for note in midi.instruments[0].notes
    )


def test_each_symbolic_role_has_three_distinct_in_range_variants(tmp_path):
    chart = load_chart(DEFAULT_CHART)
    writers = {
        "melody": lambda variant, path: write_melody(chart, 74, variant, path, 9),
        "keys": lambda variant, path: write_keys(chart, 74, variant, path, 9),
        "bass": lambda variant, path: write_bass(chart, 74, variant, path, 9),
        "drums": lambda variant, path: write_drums(74, variant, path, 9),
    }
    loop_seconds = BEATS * 60 / 74
    for channel, writer in writers.items():
        signatures = []
        for variant, _, _ in VARIANTS[channel]:
            path = tmp_path / f"{channel}-{variant}.mid"
            writer(variant, path)
            signatures.append(note_signature(path))
        assert len(set(signatures)) == 3
        assert all(signature for signature in signatures)
        assert all(note[1] < loop_seconds for signature in signatures for note in signature)


def test_texture_variants_are_declared_without_midi():
    assert [variant[0] for variant in VARIANTS["texture"]] == ["tape", "vinyl", "room"]
