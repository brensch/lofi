#!/usr/bin/env python3
"""Transcribe a separated tonal stem into reviewable compact note sequences."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path


KEY_CLASSES = {
    "C": 0,
    "C#": 1,
    "Db": 1,
    "D": 2,
    "D#": 3,
    "Eb": 3,
    "E": 4,
    "F": 5,
    "F#": 6,
    "Gb": 6,
    "G": 7,
    "G#": 8,
    "Ab": 8,
    "A": 9,
    "A#": 10,
    "Bb": 10,
    "B": 11,
}
MODE_INTERVALS = {
    "Major": (0, 2, 4, 5, 7, 9, 11),
    "Minor": (0, 2, 3, 5, 7, 8, 10),
    "Dorian": (0, 2, 3, 5, 7, 9, 10),
}


@dataclass(frozen=True)
class RawNote:
    start_seconds: float
    end_seconds: float
    midi: int
    amplitude: float


@dataclass(frozen=True)
class SequenceEvent:
    step: int
    degree: int
    duration_ticks: int
    velocity: int
    offset_ticks: int
    source_midi: int
    pitch_error_semitones: int


def scale_note(key_class: int, intervals: tuple[int, ...], degree: int) -> int:
    index = degree % 7
    octave = degree // 7
    return 60 + key_class + intervals[index] + octave * 12


def nearest_degree(midi: int, key_class: int, mode: str) -> tuple[int, int]:
    intervals = MODE_INTERVALS[mode]
    candidates = ((degree, scale_note(key_class, intervals, degree)) for degree in range(-14, 15))
    degree, snapped = min(candidates, key=lambda candidate: abs(candidate[1] - midi))
    return degree, midi - snapped


def quantize_sequences(
    notes: list[RawNote], *, bpm: float, key: str, mode: str, bars: int = 4
) -> list[dict[str, object]]:
    if bpm <= 0:
        raise ValueError("bpm must be positive")
    if key not in KEY_CLASSES:
        raise ValueError(f"unsupported key: {key}")
    if mode not in MODE_INTERVALS:
        raise ValueError(f"unsupported mode: {mode}")

    step_seconds = 60.0 / bpm / 4.0
    tick_seconds = 60.0 / bpm / 96.0
    phrase_steps = bars * 16
    phrase_seconds = phrase_steps * step_seconds
    duration = max((note.end_seconds for note in notes), default=0.0)
    phrase_count = max(1, math.ceil(duration / phrase_seconds))
    sequences = []

    for phrase_index in range(phrase_count):
        phrase_start = phrase_index * phrase_seconds
        selected: dict[tuple[int, int], tuple[SequenceEvent, float]] = {}
        conflicts = 0

        for note in notes:
            local_start = note.start_seconds - phrase_start
            if not 0.0 <= local_start < phrase_seconds:
                continue
            step_float = local_start / step_seconds
            step = min(phrase_steps - 1, max(0, round(step_float)))
            degree, pitch_error = nearest_degree(note.midi, KEY_CLASSES[key], mode)
            duration_ticks = round((note.end_seconds - note.start_seconds) / tick_seconds)
            velocity = round(math.sqrt(max(0.0, min(1.0, note.amplitude))) * 127.0)
            event = SequenceEvent(
                step=step,
                degree=degree,
                duration_ticks=max(1, min(255, duration_ticks)),
                velocity=max(1, min(127, velocity)),
                offset_ticks=max(-12, min(12, round((step_float - step) * 24.0))),
                source_midi=note.midi,
                pitch_error_semitones=pitch_error,
            )
            event_key = (step, note.midi)
            previous = selected.get(event_key)
            if previous is not None:
                conflicts += 1
            if previous is None or note.amplitude > previous[1]:
                selected[event_key] = (event, note.amplitude)

        events = [
            asdict(item[0])
            for item in sorted(
                selected.values(), key=lambda item: (item[0].step, item[0].source_midi)
            )
        ]
        reasons = []
        if len(events) < 4:
            reasons.append("too_few_notes")
        if len(events) > 64:
            reasons.append("too_many_notes")
        if events:
            pitch_range = max(event["source_midi"] for event in events) - min(
                event["source_midi"] for event in events
            )
            if pitch_range > 24:
                reasons.append("range_over_two_octaves")
        else:
            pitch_range = 0

        sequences.append(
            {
                "phrase": phrase_index,
                "bars": bars,
                "accepted": not reasons,
                "reasons": reasons,
                "event_count": len(events),
                "packed_size_bytes": 8 + len(events) * 5,
                "duplicate_note_conflicts": conflicts,
                "chromatic_event_count": sum(
                    abs(event["pitch_error_semitones"]) > 0 for event in events
                ),
                "source_pitch_range": pitch_range,
                "events": events,
            }
        )
    return sequences


def predict_notes(
    path: Path,
    bpm: float,
    *,
    onset_threshold: float = 0.5,
    frame_threshold: float = 0.3,
    minimum_note_length_ms: float = 127.7,
    minimum_frequency: float | None = None,
    maximum_frequency: float | None = None,
    melodia_trick: bool = True,
    multiple_pitch_bends: bool = False,
) -> tuple[list[RawNote], object]:
    from basic_pitch.inference import predict

    _, midi_data, events = predict(
        path,
        midi_tempo=bpm,
        onset_threshold=onset_threshold,
        frame_threshold=frame_threshold,
        minimum_note_length=minimum_note_length_ms,
        minimum_frequency=minimum_frequency,
        maximum_frequency=maximum_frequency,
        melodia_trick=melodia_trick,
        multiple_pitch_bends=multiple_pitch_bends,
    )
    notes = [
        RawNote(float(start), float(end), int(midi), float(amplitude))
        for start, end, midi, amplitude, _pitch_bends in events
        if end > start and 21 <= midi <= 108
    ]
    return notes, midi_data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path, help="separated monophonic melody stem")
    parser.add_argument("--bpm", type=float, required=True)
    parser.add_argument("--key", choices=tuple(KEY_CLASSES), required=True)
    parser.add_argument("--mode", choices=tuple(MODE_INTERVALS), required=True)
    parser.add_argument("--bars", type=int, default=4)
    parser.add_argument("--source-id", default="unknown")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--midi-output", type=Path)
    parser.add_argument("--onset-threshold", type=float, default=0.5)
    parser.add_argument("--frame-threshold", type=float, default=0.3)
    parser.add_argument("--minimum-note-length-ms", type=float, default=127.7)
    parser.add_argument("--minimum-frequency", type=float)
    parser.add_argument("--maximum-frequency", type=float)
    parser.add_argument("--no-melodia", action="store_true")
    parser.add_argument("--multiple-pitch-bends", action="store_true")
    args = parser.parse_args()

    notes, midi_data = predict_notes(
        args.audio,
        args.bpm,
        onset_threshold=args.onset_threshold,
        frame_threshold=args.frame_threshold,
        minimum_note_length_ms=args.minimum_note_length_ms,
        minimum_frequency=args.minimum_frequency,
        maximum_frequency=args.maximum_frequency,
        melodia_trick=not args.no_melodia,
        multiple_pitch_bends=args.multiple_pitch_bends,
    )
    midi_output = args.midi_output or args.output.with_suffix(".mid")
    midi_output.parent.mkdir(parents=True, exist_ok=True)
    midi_data.write(str(midi_output))
    report = {
        "schema_version": 2,
        "source_id": args.source_id,
        "source_audio": str(args.audio),
        "source_sha256": hashlib.sha256(args.audio.read_bytes()).hexdigest(),
        "transcriber": "basic-pitch",
        "transcriber_settings": {
            "onset_threshold": args.onset_threshold,
            "frame_threshold": args.frame_threshold,
            "minimum_note_length_ms": args.minimum_note_length_ms,
            "minimum_frequency": args.minimum_frequency,
            "maximum_frequency": args.maximum_frequency,
            "melodia_trick": not args.no_melodia,
            "multiple_pitch_bends": args.multiple_pitch_bends,
        },
        "midi_file": str(midi_output),
        "bpm": args.bpm,
        "key": args.key,
        "mode": args.mode,
        "sequence_encoding": {
            "header_bytes": 8,
            "event_bytes": 5,
            "timing_grid": "sixteenth note with signed 1/96-beat offset",
            "packed_fields": "step, absolute MIDI, duration in 1/96-beat ticks, velocity, onset offset",
            "pitch_policy": "absolute MIDI retained; scale degree is unpacked analysis metadata",
        },
        "raw_note_count": len(notes),
        "raw_notes": [asdict(note) for note in notes],
        "sequences": quantize_sequences(
            notes, bpm=args.bpm, key=args.key, mode=args.mode, bars=args.bars
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
