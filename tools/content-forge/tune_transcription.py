#!/usr/bin/env python3
"""Tune Basic Pitch decoding by audio round-trip similarity."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import roundtrip  # noqa: E402
import transcribe  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def decode(
    model_output: dict[str, np.ndarray], bpm: float, settings: dict[str, object]
) -> tuple[list[transcribe.RawNote], object]:
    from basic_pitch import inference
    from basic_pitch.note_creation import model_output_to_notes

    minimum_frames = int(
        round(
            float(settings["minimum_note_length_ms"])
            / 1_000.0
            * inference.AUDIO_SAMPLE_RATE
            / inference.FFT_HOP
        )
    )
    midi, events = model_output_to_notes(
        model_output,
        onset_thresh=float(settings["onset_threshold"]),
        frame_thresh=float(settings["frame_threshold"]),
        min_note_len=max(1, minimum_frames),
        min_freq=float(settings["minimum_frequency"]),
        max_freq=float(settings["maximum_frequency"]),
        include_pitch_bends=True,
        multiple_pitch_bends=False,
        melodia_trick=bool(settings["melodia_trick"]),
        midi_tempo=bpm,
    )
    notes = [
        transcribe.RawNote(float(start), float(end), int(pitch), float(amplitude))
        for start, end, pitch, amplitude, _bends in events
        if end > start and 21 <= pitch <= 108
    ]
    return notes, midi


def make_report(
    audio: Path,
    source_id: str,
    bpm: float,
    key: str,
    mode: str,
    bars: int,
    notes: list[transcribe.RawNote],
    settings: dict[str, object],
) -> dict[str, object]:
    return {
        "schema_version": 2,
        "source_id": source_id,
        "source_audio": str(audio),
        "source_sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
        "transcriber": "basic-pitch",
        "transcriber_settings": settings,
        "bpm": bpm,
        "key": key,
        "mode": mode,
        "sequence_encoding": {
            "header_bytes": 8,
            "event_bytes": 5,
            "timing_grid": "sixteenth note with signed 1/96-beat offset",
            "packed_fields": "step, absolute MIDI, duration in 1/96-beat ticks, velocity, onset offset",
            "pitch_policy": "absolute MIDI retained; scale degree is unpacked analysis metadata",
        },
        "raw_note_count": len(notes),
        "raw_notes": [asdict(note) for note in notes],
        "sequences": transcribe.quantize_sequences(
            notes, bpm=bpm, key=key, mode=mode, bars=bars
        ),
    }


def candidate_score(metrics: dict[str, float], notes_per_second: float) -> float:
    similarity = (
        metrics["frame_chroma_cosine"] * 0.45
        + metrics["global_chroma_cosine"] * 0.25
        + metrics["onset_f1_85ms"] * 0.30
    )
    density_penalty = max(0.0, notes_per_second - 4.0) * 0.035
    sparse_penalty = max(0.0, 0.18 - notes_per_second) * 0.5
    return similarity - density_penalty - sparse_penalty


def tune(
    run: Path,
    stem_name: str,
    bpm: float,
    key: str,
    mode: str,
    source_id: str,
    bars: int,
) -> dict[str, object]:
    from basic_pitch.inference import ICASSP_2022_MODEL_PATH, Model, run_inference

    audio_path = run / "stems" / f"{stem_name}.wav"
    print(f"Running Basic Pitch inference once for {audio_path}...", file=sys.stderr)
    model_output = run_inference(audio_path, Model(ICASSP_2022_MODEL_PATH))
    reference = roundtrip.load_audio(audio_path).mean(axis=1)
    duration = len(reference) / roundtrip.TARGET_RATE

    settings_grid = [
        {
            "onset_threshold": onset,
            "frame_threshold": frame,
            "minimum_note_length_ms": length,
            "minimum_frequency": 73.42,
            "maximum_frequency": 2093.0,
            "melodia_trick": melodia,
            "multiple_pitch_bends": False,
        }
        for onset, frame, length, melodia in itertools.product(
            (0.35, 0.50, 0.65), (0.20, 0.30), (65.0, 127.7, 220.0), (True, False)
        )
    ]
    candidates = []
    winner: tuple[float, dict[str, object], object, dict[str, object]] | None = None
    for index, settings in enumerate(settings_grid, start=1):
        notes, midi = decode(model_output, bpm, settings)
        report = make_report(audio_path, source_id, bpm, key, mode, bars, notes, settings)
        compact_notes = roundtrip.notes_from_report(report)
        reconstruction = roundtrip.match_rms(
            reference,
            roundtrip.synthesize_neutral(
                compact_notes, duration, roundtrip.TARGET_RATE
            ),
        )
        metrics = roundtrip.similarity(reference, reconstruction, roundtrip.TARGET_RATE)
        notes_per_second = len(compact_notes) / max(duration, 1e-9)
        score = candidate_score(metrics, notes_per_second)
        candidate = {
            "index": index,
            "settings": settings,
            "note_count": len(compact_notes),
            "notes_per_second": round(notes_per_second, 3),
            "metrics": metrics,
            "score": round(score, 5),
        }
        candidates.append(candidate)
        if winner is None or score > winner[0]:
            winner = (score, report, midi, candidate)
        print(
            f"[{index:02d}/{len(settings_grid)}] score={score:.4f} "
            f"notes={len(compact_notes)} onset={metrics['onset_f1_85ms']:.3f}",
            file=sys.stderr,
        )

    assert winner is not None
    _score, best_report, best_midi, best_candidate = winner
    transcription_path = run / "melody-sequences.json"
    transcription_path.write_text(json.dumps(best_report, indent=2) + "\n")
    best_midi.write(str(run / "melody.mid"))
    result = {
        "schema_version": 1,
        "source_id": source_id,
        "stem": stem_name,
        "search_space_size": len(candidates),
        "objective": "0.45 frame chroma + 0.25 global chroma + 0.30 onset F1 - density penalties",
        "winner": best_candidate,
        "baseline": next(
            candidate
            for candidate in candidates
            if candidate["settings"]["onset_threshold"] == 0.50
            and candidate["settings"]["frame_threshold"] == 0.30
            and candidate["settings"]["minimum_note_length_ms"] == 127.7
            and candidate["settings"]["melodia_trick"] is True
        ),
        "candidates": sorted(candidates, key=lambda item: item["score"], reverse=True),
    }
    (run / "transcription-tuning.json").write_text(json.dumps(result, indent=2) + "\n")
    result["roundtrip"] = roundtrip.run_roundtrip(
        run, transcription_path, ROOT / "assets/content/catalog.pack", stem_name
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--stem", default="guitar")
    parser.add_argument("--bars", type=int, default=4)
    args = parser.parse_args()
    source = json.loads((args.run / "source.json").read_text())
    result = tune(
        args.run,
        args.stem,
        float(source["bpm"]),
        str(source["key"]),
        str(source["mode"]),
        str(source["id"]),
        args.bars,
    )
    print(json.dumps({"winner": result["winner"], "baseline": result["baseline"], "roundtrip": result["roundtrip"]}, indent=2))
    if result["roundtrip"]["verdict"] != "PASS":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
