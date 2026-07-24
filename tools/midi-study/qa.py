#!/usr/bin/env python3
"""Validate that the published MIDI study is audible, tonal, and genuinely varied."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pretty_midi
import soundfile as sf


ROOT = Path(__file__).resolve().parents[2]
SEMANTIC_LABELS = (
    "professionally produced lo-fi hip hop",
    "stiff robotic MIDI playback",
    "out of tune clashing music",
    "random disconnected musical notes",
    "natural sampled jazz instruments",
)
KEYS = {
    "C": 0, "C-sharp": 1, "D-flat": 1, "D": 2, "D-sharp": 3, "E-flat": 3,
    "E": 4, "F": 5, "F-sharp": 6, "G-flat": 6, "G": 7, "A-flat": 8,
    "A": 9, "B-flat": 10, "B": 11,
}


def db(value: float) -> float:
    return 20 * math.log10(max(value, 1e-9))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scale_pitch_classes(key: str) -> set[int]:
    tonic_name, quality = key.rsplit(" ", 1)
    tonic = KEYS[tonic_name]
    intervals = (0, 2, 3, 5, 7, 8, 10) if quality == "minor" else (0, 2, 4, 5, 7, 9, 11)
    return {(tonic + interval) % 12 for interval in intervals}


def midi_features(path: Path, key: str) -> dict[str, object]:
    midi = pretty_midi.PrettyMIDI(str(path))
    tonal = [instrument for instrument in midi.instruments if instrument.notes and not instrument.is_drum]
    notes = [note for instrument in tonal for note in instrument.notes]
    allowed = scale_pitch_classes(key)
    pitch_classes = np.bincount([note.pitch % 12 for note in notes], minlength=12).astype(float)
    pitch_classes /= max(1, pitch_classes.sum())
    starts = sorted({round(note.start, 2) for note in notes})
    lead_candidates = [
        instrument for instrument in tonal
        if not 32 <= instrument.program <= 39 and len(instrument.notes) >= 12
    ]
    lead = max(
        lead_candidates or tonal,
        key=lambda instrument: (
            len(instrument.notes) >= 24,
            float(np.median([note.pitch for note in instrument.notes])),
        ),
    )
    top_by_onset: dict[int, pretty_midi.Note] = {}
    for note in lead.notes:
        bucket = round(note.start / 0.025)
        if bucket not in top_by_onset or note.pitch > top_by_onset[bucket].pitch:
            top_by_onset[bucket] = note
    top_line = [top_by_onset[bucket] for bucket in sorted(top_by_onset)]
    contour = [
        int(max(-24, min(24, int(right.pitch) - int(left.pitch))))
        for left, right in zip(top_line, top_line[1:])
    ]
    contour_signature = hashlib.sha256(json.dumps(contour, separators=(",", ":")).encode()).hexdigest()
    signature = hashlib.sha256(json.dumps([
        (int(instrument.program), round(float(note.start), 2), round(float(note.end - note.start), 2), int(note.pitch))
        for instrument in tonal for note in instrument.notes
    ], separators=(",", ":")).encode()).hexdigest()
    return {
        "durationSeconds": round(midi.get_end_time(), 3),
        "noteCount": len(notes),
        "onsetCount": len(starts),
        "programs": [int(instrument.program) for instrument in tonal],
        "scaleAdherence": round(sum(note.pitch % 12 in allowed for note in notes) / max(1, len(notes)), 4),
        "contourSignature": contour_signature,
        "signature": signature,
        "pitchClasses": pitch_classes,
    }


def audio_features(path: Path, expected_duration: float) -> dict[str, object]:
    audio, rate = sf.read(path, always_2d=True, dtype="float32")
    mono = audio.mean(axis=1)
    windows = np.sqrt(np.mean(mono[: len(mono) // 1024 * 1024].reshape(-1, 1024) ** 2, axis=1) + 1e-12)
    return {
        "durationSeconds": round(len(audio) / rate, 4),
        "durationErrorMs": round(abs(len(audio) / rate - expected_duration) * 1_000, 2),
        "peakDbfs": round(db(float(np.max(np.abs(audio)))), 2),
        "rmsDbfs": round(db(float(np.sqrt(np.mean(mono * mono)))), 2),
        "silentWindowPercent": round(float(np.mean(windows < 10 ** (-50 / 20))) * 100, 2),
        "clippedSamples": int(np.count_nonzero(np.abs(audio) >= 0.999)),
        "sha256": sha256(path),
    }


def performance_features(path: Path, bpm: int) -> dict[str, object]:
    midi = pretty_midi.PrettyMIDI(str(path))
    notes = [note for instrument in midi.instruments for note in instrument.notes]
    velocities = np.asarray([note.velocity for note in notes], dtype=float)
    sixteenth = (60 / bpm) / 4
    off_grid = [
        abs(note.start / sixteenth - round(note.start / sixteenth)) >= 0.025
        for note in notes
    ]
    return {
        "instrumentCount": sum(bool(instrument.notes) for instrument in midi.instruments),
        "noteCount": len(notes),
        "uniqueVelocities": len(set(int(value) for value in velocities)),
        "velocityStdDev": round(float(np.std(velocities)), 3),
        "offGridPercent": round(sum(off_grid) / max(1, len(off_grid)) * 100, 2),
    }


def semantic_scorer():
    from transformers import pipeline
    return pipeline("zero-shot-audio-classification", model="laion/clap-htsat-unfused", device="cpu")


def semantic_features(path: Path, scorer) -> dict[str, float]:
    audio, _ = sf.read(path, always_2d=True, dtype="float32")
    results = scorer(audio.mean(axis=1), candidate_labels=list(SEMANTIC_LABELS))
    return {str(item["label"]): round(float(item["score"]), 5) for item in results}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--generated", type=Path, default=ROOT / "target/midi-study/generated")
    parser.add_argument("--public", type=Path, default=ROOT / "apps/mesh-lab/public/midi-study")
    parser.add_argument("--output", type=Path, default=ROOT / "target/midi-study/qa.json")
    parser.add_argument("--clap", action="store_true")
    args = parser.parse_args()
    generated = json.loads((args.generated / "manifest.json").read_text())
    published = json.loads((args.public / "manifest.json").read_text())
    source_by_id = {item["id"]: item for item in generated["candidates"]}
    scorer = semantic_scorer() if args.clap else None
    candidates = []
    for item in published["candidates"]:
        source = source_by_id[item["id"]]
        midi = midi_features(args.generated / source["midi"], source["key"])
        audio_path = args.public / item["audioFile"].removeprefix("/midi-study/")
        performance_path = args.public / item["midiFile"].removeprefix("/midi-study/")
        audio = audio_features(audio_path, item["durationMs"] / 1_000)
        performance = performance_features(performance_path, int(item["bpm"]))
        candidate = {"id": item["id"], "midi": midi, "performance": performance, "audio": audio}
        if scorer is not None:
            candidate["semantic"] = semantic_features(audio_path, scorer)
        candidates.append(candidate)

    similarities = []
    for left_index, left in enumerate(candidates):
        for right in candidates[left_index + 1:]:
            a = left["midi"]["pitchClasses"]
            b = right["midi"]["pitchClasses"]
            similarity = float(np.dot(a, b) / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-9))
            similarities.append({"left": left["id"], "right": right["id"], "pitchClassCosine": round(similarity, 4)})

    checks = {
        "candidateCount": len(candidates) == 10,
        "uniqueMidi": len({item["midi"]["signature"] for item in candidates}) == len(candidates),
        "uniqueContours": len({item["midi"]["contourSignature"] for item in candidates}) == len(candidates),
        "uniqueAudio": len({item["audio"]["sha256"] for item in candidates}) == len(candidates),
        # Dominant alterations and chromatic enclosures are intentional in the
        # briefs, so require a clear tonal center without banning jazz color.
        "targetKey": all(item["midi"]["scaleAdherence"] >= 0.74 for item in candidates),
        "audible": all(-25 <= item["audio"]["rmsDbfs"] <= -10 for item in candidates),
        "headroom": all(-12 <= item["audio"]["peakDbfs"] <= -1 for item in candidates),
        "exactDuration": all(item["audio"]["durationErrorMs"] <= 2 for item in candidates),
        "noClipping": all(item["audio"]["clippedSamples"] == 0 for item in candidates),
        "noDropouts": all(item["audio"]["silentWindowPercent"] <= 8 for item in candidates),
        "expressiveMidi": all(
            item["performance"]["instrumentCount"] >= 3
            and item["performance"]["uniqueVelocities"] >= 12
            and item["performance"]["velocityStdDev"] >= 5
            and item["performance"]["offGridPercent"] >= 30
            for item in candidates
        ),
    }
    if scorer is not None:
        checks["lofiSemantic"] = all(
            item["semantic"]["professionally produced lo-fi hip hop"]
            + item["semantic"]["natural sampled jazz instruments"] >= 0.55
            and item["semantic"]["stiff robotic MIDI playback"] <= 0.3
            and item["semantic"]["out of tune clashing music"] <= 0.1
            for item in candidates
        )
    report = {
        "checks": checks,
        "passed": all(checks.values()),
        "candidates": [{**item, "midi": {**item["midi"], "pitchClasses": item["midi"]["pitchClasses"].tolist()}} for item in candidates],
        "mostSimilarPairs": sorted(similarities, key=lambda item: item["pitchClassCosine"], reverse=True)[:5],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
