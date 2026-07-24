"""Seeded MIDI arrangements around an immutable source motif."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import pretty_midi


@dataclass(frozen=True)
class MotifEvent:
    beat: float
    duration: float
    pitch: int
    velocity: int


@dataclass(frozen=True)
class Chord:
    root: int
    quality: str


@dataclass(frozen=True)
class Vibe:
    name: str
    motif_programs: tuple[int, ...]
    bass_programs: tuple[int, ...]
    bpm: tuple[int, int]
    kick_patterns: tuple[tuple[float, ...], ...]
    hat_step: float
    bass_style: str
    lowpass_hz: int
    drive: float
    noise: float
    wow: float


VIBES = (
    Vibe("dusty-rhodes", (4, 5), (32, 33), (72, 78), ((0, 2.75), (0, 1.75, 3.25)), 0.5, "pickup", 7200, 1.8, 0.0010, 2.3),
    Vibe("midnight-vibes", (11,), (32, 43), (68, 74), ((0,), (0, 2.5)), 1.0, "walk", 8500, 1.35, 0.0005, 1.2),
    Vibe("nylon-cafe", (24, 25), (33, 35), (76, 82), ((0, 2.5), (0, 1.5, 3.0)), 0.5, "fifth", 9000, 1.25, 0.0004, 0.8),
    Vibe("rainy-piano", (0, 1), (32,), (66, 72), ((0,), (0, 3.0)), 1.0, "sparse", 6500, 1.55, 0.0013, 2.8),
    Vibe("cassette-soul", (4, 5), (33, 36), (74, 80), ((0, 1.75, 2.75), (0, 2.5, 3.5)), 0.5, "pickup", 7600, 2.0, 0.0009, 2.0),
)


def load_motif(path: Path) -> tuple[list[MotifEvent], int]:
    midi = pretty_midi.PrettyMIDI(str(path))
    tempos = midi.get_tempo_changes()[1]
    bpm = round(float(tempos[0])) if len(tempos) else 120
    seconds_per_beat = 60.0 / bpm
    events = []
    for instrument in midi.instruments:
        if instrument.is_drum:
            continue
        for note in instrument.notes:
            events.append(
                MotifEvent(
                    beat=round(note.start / seconds_per_beat, 4),
                    duration=max(0.125, round((note.end - note.start) / seconds_per_beat, 4)),
                    pitch=note.pitch,
                    velocity=note.velocity,
                )
            )
    if not events:
        raise ValueError(f"no pitched notes in {path}")
    return sorted(events, key=lambda event: (event.beat, event.pitch)), bpm


def motif_signature(events: list[MotifEvent]) -> tuple[tuple[float, float, int], ...]:
    return tuple((event.beat, event.duration, event.pitch) for event in events)


def infer_chords(events: list[MotifEvent], bars: int) -> list[Chord]:
    templates = {
        "maj9": {0, 2, 4, 7, 11},
        "min9": {0, 2, 3, 7, 10},
        "dom9": {0, 2, 4, 7, 10},
    }
    chords = []
    for bar in range(bars):
        pcs = [
            event.pitch % 12
            for event in events
            if bar * 4 <= round(event.beat * 2) / 2 < (bar + 1) * 4
        ]
        if not pcs:
            chords.append(chords[-1] if chords else Chord(0, "min9"))
            continue
        best = None
        for root in range(12):
            for quality, intervals in templates.items():
                chord_pcs = {(root + interval) % 12 for interval in intervals}
                score = sum(1.0 if pc in chord_pcs else -0.7 for pc in pcs)
                score += pcs.count(root) * 0.15
                candidate = (score, Chord(root, quality))
                if best is None or candidate[0] > best[0]:
                    best = candidate
        assert best is not None
        chords.append(best[1])
    return chords


def _seconds(beat: float, bpm: int) -> float:
    return beat * 60.0 / bpm


def _add_note(instrument: pretty_midi.Instrument, bpm: int, beat: float, duration: float, pitch: int, velocity: int) -> None:
    instrument.notes.append(
        pretty_midi.Note(
            velocity=max(1, min(127, velocity)),
            pitch=max(0, min(127, pitch)),
            start=_seconds(beat, bpm),
            end=_seconds(beat + duration, bpm),
        )
    )


def motif_midi(events: list[MotifEvent], bpm: int = 76, program: int = 0) -> pretty_midi.PrettyMIDI:
    midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    motif = pretty_midi.Instrument(program, name="FIXED MOTIF")
    for event in events:
        _add_note(motif, bpm, event.beat, event.duration, event.pitch, event.velocity)
    midi.instruments.append(motif)
    return midi


def _bass_notes(style: str, chord: Chord) -> tuple[tuple[float, int, float], ...]:
    root = 36 + chord.root
    while root > 43:
        root -= 12
    fifth = root + 7
    if style == "sparse":
        return ((0, root, 2.8),)
    if style == "fifth":
        return ((0, root, 1.35), (2.5, fifth, 0.75))
    if style == "walk":
        third = root + (3 if chord.quality == "min9" else 4)
        return ((0, root, 1.2), (2, third, 0.7), (3, fifth, 0.6))
    return ((0, root, 1.3), (2.5, fifth, 0.65))


def arrange(events: list[MotifEvent], vibe: Vibe, seed: int) -> tuple[pretty_midi.PrettyMIDI, dict[str, object]]:
    rng = random.Random(seed)
    bars = max(1, int(max(event.beat for event in events)) // 4 + 1)
    chords = infer_chords(events, bars)
    bpm = rng.randint(*vibe.bpm)
    midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    motif = pretty_midi.Instrument(rng.choice(vibe.motif_programs), name="FIXED MOTIF")
    bass = pretty_midi.Instrument(rng.choice(vibe.bass_programs), name="GENERATED BASS")
    drums = pretty_midi.Instrument(0, is_drum=True, name="GENERATED DRUMS")

    for event in events:
        _add_note(motif, bpm, event.beat, event.duration, event.pitch, event.velocity)

    for bar, chord in enumerate(chords):
        for offset, pitch, duration in _bass_notes(vibe.bass_style, chord):
            _add_note(bass, bpm, bar * 4 + offset, duration, pitch, rng.randint(66, 88))
        kicks = rng.choice(vibe.kick_patterns)
        for offset in kicks:
            _add_note(drums, bpm, bar * 4 + offset, 0.12, 36, rng.randint(88, 112))
        for offset in (1.0, 3.0):
            _add_note(drums, bpm, bar * 4 + offset, 0.12, 38, rng.randint(78, 99))
        hat = 0.0
        while hat < 4:
            swing = 0.08 if vibe.hat_step == 0.5 and int(hat * 2) % 2 else 0.0
            if rng.random() > 0.12:
                _add_note(drums, bpm, bar * 4 + hat + swing, 0.08, 42, rng.randint(39, 64))
            hat += vibe.hat_step

    midi.instruments.extend((motif, bass, drums))
    metadata = {
        "seed": seed,
        "vibe": vibe.name,
        "bpm": bpm,
        "motif_program": motif.program,
        "bass_program": bass.program,
        "chords": [{"root": chord.root, "quality": chord.quality} for chord in chords],
        "motif_signature": motif_signature(events),
    }
    return midi, metadata
