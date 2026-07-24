#!/usr/bin/env python3
"""Turn MIDI-LLM scores into expressive eight-bar, sample-based lo-fi renders."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pretty_midi
import soundfile as sf
from pedalboard import (
    Chorus,
    Compressor,
    Distortion,
    Gain,
    HighpassFilter,
    Limiter,
    LowpassFilter,
    Pedalboard,
    Reverb,
)


ROOT = Path(__file__).resolve().parents[2]
RATE = 48_000
BARS = 8
SFIZZ = Path.home() / ".cache/lofi-tools/sfizz/build/library/bin/sfizz_render"
SAMPLES = Path.home() / ".cache/lofi-tools"
SFZ = {
    "bass": SAMPLES / "VSCO-2-CE/ContrabassPizz.sfz",
    "drums": SAMPLES / "Salamander-Drumkit/ALL.sfz",
    "flute": SAMPLES / "VSCO-2-CE/FluteSusVib.sfz",
    "organ": SAMPLES / "VSCO-2-CE/OrganQuiet.sfz",
    "piano": SAMPLES / "VSCO-2-CE/UprightPiano.sfz",
    "rhodes": SAMPLES / "jRhodes3c/jRhodes3c-looped-flac-sfz/_jRhodes-stereo-looped.sfz",
    "trumpet": SAMPLES / "VSCO-2-CE/TrumpetStraightMuteSus.sfz",
    "vibes": SAMPLES / "VSCO-2-CE/Marimba.sfz",
}
LEAD_SOUND = {
    "blue-stairwell": "piano",
    "flute-and-dust": "flute",
    "nylon-morning": "piano",
    "soulful-polaroid": "trumpet",
    "smoke-room-horn": "trumpet",
    "tape-organ": "organ",
    "vibraphone-walk": "vibes",
}
KEYS_SOUND = {
    "blue-stairwell": "piano",
    "nylon-morning": "piano",
    "tape-organ": "organ",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fit_audio(audio: np.ndarray, frames: int) -> np.ndarray:
    if audio.ndim == 1:
        audio = np.column_stack((audio, audio))
    if len(audio) < frames:
        audio = np.pad(audio, ((0, frames - len(audio)), (0, 0)))
    return audio[:frames, :2].astype(np.float32, copy=False)


def read_audio(path: Path, frames: int) -> np.ndarray:
    audio, rate = sf.read(path, always_2d=True, dtype="float32")
    if rate != RATE:
        raise ValueError(f"unexpected sample rate {rate} in {path}")
    return fit_audio(audio, frames)


def render_sfz(sfz: Path, midi: Path, wav: Path) -> None:
    if not SFIZZ.is_file() or not sfz.is_file():
        raise FileNotFoundError(f"missing sampler dependency: {SFIZZ if not SFIZZ.is_file() else sfz}")
    subprocess.run(
        [str(SFIZZ), "--sfz", str(sfz), "--midi", str(midi), "--wav", str(wav),
         "-s", str(RATE), "-q", "3", "-p", "128"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def polyphony_score(instrument: pretty_midi.Instrument) -> float:
    starts: dict[int, int] = {}
    for note in instrument.notes:
        bucket = round(note.start / 0.025)
        starts[bucket] = starts.get(bucket, 0) + 1
    if not starts:
        return 0
    return sum(max(0, count - 1) for count in starts.values()) / len(instrument.notes)


def role_for(instrument: pretty_midi.Instrument) -> str:
    if instrument.is_drum:
        return "drums"
    median = float(np.median([note.pitch for note in instrument.notes]))
    if 32 <= instrument.program <= 39 or median < 45:
        return "bass"
    if 8 <= instrument.program <= 15 or instrument.program >= 40:
        return "lead"
    if polyphony_score(instrument) >= 0.18:
        return "keys"
    return "lead"


def thin_lead(notes: list[pretty_midi.Note], bpm: int) -> list[pretty_midi.Note]:
    """Collapse accidental lead chords and bound density without quantizing time."""
    groups: dict[int, list[pretty_midi.Note]] = {}
    for note in notes:
        groups.setdefault(round(note.start / 0.025), []).append(note)
    minimum_gap = (60 / bpm) / 3
    selected: list[pretty_midi.Note] = []
    last_start = -minimum_gap
    for bucket in sorted(groups):
        note = max(groups[bucket], key=lambda item: (item.pitch, item.velocity))
        if note.start - last_start < minimum_gap:
            continue
        selected.append(note)
        last_start = note.start
    return selected


def expressive_score(source_path: Path, output: Path, bpm: int, seed: int) -> dict[str, Path]:
    source = pretty_midi.PrettyMIDI(str(source_path))
    target_seconds = BARS * 4 * 60 / bpm
    source_end = max((note.end for instrument in source.instruments for note in instrument.notes), default=0)
    if source_end <= 0:
        raise ValueError(f"empty source MIDI: {source_path}")
    # The model uses absolute 10 ms event time. Preserve it: rescaling note time
    # would move the symbolic parts off the renderer's tempo-locked drum grid.
    scale = 1.0
    rng = random.Random(seed)
    roles: dict[str, list[pretty_midi.Note]] = {"drums": [], "bass": [], "keys": [], "lead": []}

    tonal = [instrument for instrument in source.instruments if instrument.notes and not instrument.is_drum]
    by_role = {
        role: [instrument for instrument in tonal if role_for(instrument) == role]
        for role in ("bass", "keys", "lead")
    }
    selected: set[int] = set()
    if by_role["bass"]:
        bass = max(by_role["bass"], key=lambda item: (32 <= item.program <= 39, len(item.notes)))
        selected.add(id(bass))
    if by_role["keys"]:
        keys = max(by_role["keys"], key=lambda item: (polyphony_score(item), len(item.notes)))
        selected.add(id(keys))
    if by_role["lead"]:
        lead = max(
            by_role["lead"],
            key=lambda item: (
                len(item.notes) >= 24,
                float(np.median([note.pitch for note in item.notes])),
                len(item.notes),
            ),
        )
        selected.add(id(lead))

    for source_instrument in source.instruments:
        if not source_instrument.notes:
            continue
        role = role_for(source_instrument)
        # MIDI-LLM serializes percussion first and often spends hundreds of
        # events on unstable fills. The score supplies harmony, bass, and lead;
        # the renderer supplies a repeatable pocket at the requested tempo.
        if role == "drums":
            continue
        if id(source_instrument) not in selected:
            continue
        ordered = sorted(source_instrument.notes, key=lambda item: (item.start, item.pitch))
        group_start = -1.0
        group_index = 0
        for note in ordered:
            start = note.start * scale
            end = note.end * scale
            if abs(start - group_start) <= 0.018:
                group_index += 1
            else:
                group_start = start
                group_index = 0
            if role == "drums":
                raise AssertionError("source percussion should be replaced before expression")
            elif role == "bass":
                timing = 0.018 + rng.uniform(-0.004, 0.008)
                duration = max(0.12, (end - start) * rng.uniform(0.78, 0.92))
                velocity = 69 + round((note.velocity - 72) * 0.3) + rng.randint(-6, 6)
            elif role == "keys":
                timing = 0.014 + group_index * rng.uniform(0.004, 0.009) + rng.uniform(-0.004, 0.006)
                duration = max(0.11, (end - start) * rng.uniform(0.86, 1.02))
                velocity = 48 + round((note.velocity - 72) * 0.25) + group_index * 2 + rng.randint(-4, 4)
            else:
                timing = 0.012 + rng.uniform(-0.008, 0.012)
                duration = max(0.12, (end - start) * rng.uniform(0.82, 1.04))
                phrase = 5 * math.sin(start / max(target_seconds, 1) * math.tau)
                velocity = 58 + round(phrase) + round((note.velocity - 72) * 0.25) + rng.randint(-5, 5)
            performed_start = max(0, min(target_seconds - 0.08, start + timing))
            performed_end = max(performed_start + 0.04, min(target_seconds - 0.015, performed_start + duration))
            roles[role].append(pretty_midi.Note(max(1, min(127, velocity)), note.pitch, performed_start, performed_end))

    roles["lead"] = thin_lead(roles["lead"], bpm)

    if source_end < target_seconds * 0.85:
        four_bars = 16 * 60 / bpm
        for role in ("bass", "keys", "lead"):
            window_start = 0.0
            if (
                role == "lead"
                and sum(note.start < four_bars for note in roles[role]) < 12
            ):
                bar_seconds = 4 * 60 / bpm
                window_count = math.floor(max(0.0, source_end - four_bars) / bar_seconds) + 1
                starts = [index * bar_seconds for index in range(max(1, window_count))]
                window_start = max(
                    starts,
                    key=lambda start: sum(start <= note.start < start + four_bars for note in roles[role]),
                )
            first_pass = [
                pretty_midi.Note(
                    note.velocity,
                    note.pitch,
                    note.start - window_start,
                    max(note.start - window_start + 0.04, min(note.end - window_start, four_bars - 0.015)),
                )
                for note in roles[role]
                if window_start <= note.start < window_start + four_bars - 0.055
            ]
            reprise = []
            for note in first_pass:
                start = note.start + four_bars
                end = min(target_seconds - 0.015, note.end + four_bars)
                if start < end:
                    reprise.append(pretty_midi.Note(note.velocity, note.pitch, start, end))
            roles[role] = first_pass + reprise

    roles["drums"] = fallback_drums(bpm, seed)

    output.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for role, notes in roles.items():
        if not notes:
            continue
        midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
        instrument = pretty_midi.Instrument(0, is_drum=role == "drums", name=role)
        instrument.notes.extend(notes)
        if role == "keys":
            for beat in range(0, BARS * 4, 4):
                start = beat * 60 / bpm
                end = min(target_seconds - 0.02, (beat + 3.75) * 60 / bpm)
                instrument.control_changes.extend([
                    pretty_midi.ControlChange(64, 82, start),
                    pretty_midi.ControlChange(64, 0, end),
                ])
        midi.instruments.append(instrument)
        path = output / f"{role}.mid"
        midi.write(str(path))
        paths[role] = path
    return paths


def fallback_drums(bpm: int, seed: int) -> list[pretty_midi.Note]:
    rng = random.Random(seed ^ 0xD05A)
    notes: list[pretty_midi.Note] = []
    kick_patterns = ((0, 2.75), (0, 1.75, 3.5), (0, 2.5), (0, 2.75, 3.25))
    for bar in range(BARS):
        base = bar * 4
        for beat in kick_patterns[(bar + seed) % len(kick_patterns)]:
            notes.append(drum_note(base + beat, bpm, 36, 74 + rng.randint(-5, 5), 0.014))
        for beat in (1, 3):
            notes.append(drum_note(base + beat, bpm, 38, 60 + rng.randint(-5, 5), 0.032))
        for step in range(8):
            if step % 2 and rng.random() < 0.18:
                continue
            notes.append(drum_note(
                base + step * 0.5,
                bpm,
                42,
                33 + rng.randint(-5, 4),
                0.012 + (0.042 if step % 2 else 0),
            ))
    return notes


def combine_performance(role_midis: dict[str, Path], bpm: int, path: Path) -> None:
    performance = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    for role in ("drums", "bass", "keys", "lead"):
        role_path = role_midis.get(role)
        if not role_path:
            continue
        rendered = pretty_midi.PrettyMIDI(str(role_path))
        performance.instruments.extend(rendered.instruments)
    performance.write(str(path))


def drum_note(beat: float, bpm: int, pitch: int, velocity: int, delay: float) -> pretty_midi.Note:
    start = beat * 60 / bpm + delay
    return pretty_midi.Note(velocity, pitch, start, start + 0.09)


def process(role: str, audio: np.ndarray) -> np.ndarray:
    boards = {
        "drums": Pedalboard([HighpassFilter(34), LowpassFilter(9_000), Compressor(-26, 2.1, 8, 120), Distortion(0.45), Gain(1.5)]),
        "bass": Pedalboard([HighpassFilter(29), LowpassFilter(1_050), Compressor(-30, 2.8, 18, 170), Distortion(0.25), Gain(15)]),
        "keys": Pedalboard([HighpassFilter(105), LowpassFilter(5_600), Compressor(-27, 1.8, 14, 160), Distortion(0.45), Chorus(0.12, 0.12, 6, 0.01, 0.12), Reverb(0.14, 0.68, 0.08, 0.91, 0.7), Gain(2.5)]),
        "lead": Pedalboard([HighpassFilter(135), LowpassFilter(6_200), Compressor(-25, 1.8, 12, 150), Chorus(0.08, 0.1, 5, 0.01, 0.08), Reverb(0.16, 0.64, 0.09, 0.9, 0.7), Gain(4)]),
    }
    return boards[role](audio, RATE).astype(np.float32)


def texture(frames: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed ^ 0x7A9E)
    noise = rng.normal(0, 1, (frames, 2)).astype(np.float32)
    noise = Pedalboard([HighpassFilter(350), LowpassFilter(6_500)])(noise, RATE)
    drift = 0.65 + 0.35 * np.sin(np.arange(frames) * math.tau * 2 / frames + 0.7)
    return noise * drift[:, None] * 0.0028


def render_candidate(record: dict[str, object], source_root: Path, work_root: Path, public_root: Path) -> dict[str, object]:
    candidate_id = str(record["id"])
    bpm = int(record["bpm"])
    seed = int(record["seed"])
    duration = BARS * 4 * 60 / bpm
    frames = round(duration * RATE)
    source_path = source_root / str(record["midi"])
    work = work_root / candidate_id
    midi_dir = work / "midi"
    raw_dir = work / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    role_midis = expressive_score(source_path, midi_dir, bpm, seed)
    performance_midi = work / "performance.mid"
    combine_performance(role_midis, bpm, performance_midi)
    mix = texture(frames, seed)
    stems: dict[str, dict[str, object]] = {}
    for role, midi_path in role_midis.items():
        sound = "drums" if role == "drums" else "bass" if role == "bass" else KEYS_SOUND.get(candidate_id, "rhodes")
        if role == "lead":
            sound = LEAD_SOUND.get(candidate_id, "rhodes")
        wav = raw_dir / f"{role}.wav"
        render_sfz(SFZ[sound], midi_path, wav)
        audio = process(role, read_audio(wav, frames))
        gain = {"drums": 0.83, "bass": 0.9, "keys": 0.72, "lead": 0.68}[role]
        if role == "lead":
            audio[:, 0] *= 0.86
        elif role == "keys":
            audio[:, 1] *= 0.9
        mix += audio * gain
        stems[role] = {"notes": len(pretty_midi.PrettyMIDI(str(midi_path)).instruments[0].notes), "sample": sound}
    mix = Pedalboard([Gain(5.0), Compressor(-20, 1.7, 25, 220), LowpassFilter(10_500), Limiter(-1.2, 120)])(mix, RATE)
    peak = float(np.max(np.abs(mix)))
    # Lossy Vorbis encoding can overshoot the PCM peak. Leave enough true-peak
    # margin that the published OGG remains below -1 dBFS.
    if peak > 0.82:
        mix *= 0.82 / peak
    fade = round(0.025 * RATE)
    mix[:fade] *= np.linspace(0, 1, fade)[:, None]
    mix[-fade:] *= np.linspace(1, 0, fade)[:, None]

    audio_dir = public_root / "audio"
    midi_public_dir = public_root / "midi"
    audio_dir.mkdir(parents=True, exist_ok=True)
    midi_public_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / f"{candidate_id}.ogg"
    midi_path = midi_public_dir / f"{candidate_id}.mid"
    sf.write(audio_path, mix, RATE, format="OGG", subtype="VORBIS")
    shutil.copy2(performance_midi, midi_path)
    return {
        "audioFile": f"/midi-study/audio/{candidate_id}.ogg",
        "audioSha256": sha256(audio_path),
        "bpm": bpm,
        "durationMs": round(duration * 1_000),
        "id": candidate_id,
        "key": record["key"],
        "midiFile": f"/midi-study/midi/{candidate_id}.mid",
        "midiSha256": sha256(midi_path),
        "seed": seed,
        "promptSha256": hashlib.sha256(str(record["prompt"]).encode()).hexdigest(),
        "sourceMidiSha256": record["midiSha256"],
        "stems": stems,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=ROOT / "target/midi-study/generated")
    parser.add_argument("--work", type=Path, default=ROOT / "target/midi-study/rendered")
    parser.add_argument("--public", type=Path, default=ROOT / "apps/mesh-lab/public/midi-study")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    source_manifest = json.loads((args.source / "manifest.json").read_text())
    source_records = source_manifest["candidates"]
    if args.limit is not None:
        source_records = source_records[:args.limit]
    rendered = [render_candidate(record, args.source, args.work, args.public) for record in source_records]
    if args.limit is None and len(rendered) != 10:
        raise ValueError(f"expected ten generated candidates, found {len(rendered)}")
    manifest = {
        "schemaVersion": 1,
        "corpusId": "midi-llm-lofi-v1",
        "generator": source_manifest["generator"],
        "rendering": "Expressive timing and dynamics through velocity-layered SFZ instruments",
        "sampleRate": RATE,
        "candidates": rendered,
    }
    args.public.mkdir(parents=True, exist_ok=True)
    if args.limit is None:
        (args.public / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (args.work / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
