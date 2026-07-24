#!/usr/bin/env python3
"""Render synchronized, switchable lo-fi stems from a fixed lead sheet."""

from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
from pathlib import Path

import numpy as np
import pretty_midi
from pedalboard import (
    Chorus,
    Compressor,
    Distortion,
    Gain,
    HighpassFilter,
    LowpassFilter,
    Pedalboard,
    Reverb,
)

from standard_proof import (
    RATE,
    ROOT,
    Chart,
    add_note,
    audio_metrics,
    fit_audio,
    load_chart,
    pan_mono,
    parse_chord,
    read_audio,
    run_board,
    tape_warp,
    voice_chord,
    write_audio,
)


DEFAULT_OUTPUT = ROOT / "target" / "motif-lab" / "variant-proof"
DEFAULT_PUBLIC = ROOT / "apps" / "mesh-lab" / "public" / "motif-lab"
DEFAULT_SFIZZ = Path.home() / ".cache/lofi-tools/sfizz/build/library/bin/sfizz_render"
DEFAULT_RHODES = Path.home() / ".cache/lofi-tools/jRhodes3c/jRhodes3c-looped-flac-sfz/_jRhodes-stereo-looped.sfz"
DEFAULT_BASS = Path.home() / ".cache/lofi-tools/VSCO-2-CE/ContrabassPizz.sfz"
DEFAULT_DRUMS = Path.home() / ".cache/lofi-tools/Salamander-Drumkit/ALL.sfz"
DEFAULT_CHART = Path(__file__).parent / "standards" / "after-youve-gone.json"

BARS = 8
BEATS = BARS * 4

VARIANTS = {
    "melody": (
        ("head", "Straight head", "The complete written melody, played late and softly."),
        ("space", "Leave space", "A reduced head with longer answers and deliberate rests."),
        ("turns", "Little turns", "The head with restrained grace notes and octave replies."),
    ),
    "keys": (
        ("velvet", "Velvet voicings", "Rolled ninth voicings with long, overlapping tails."),
        ("pocket", "Pocket stabs", "Short syncopated comping that stays out of the lead."),
        ("broken", "Broken chords", "Quiet arpeggiated voicings moving through the changes."),
    ),
    "bass": (
        ("anchor", "Root anchor", "Sparse roots and fifths with a deep center."),
        ("walk", "Walking line", "Chord tones and chromatic approaches on each quarter."),
        ("bounce", "Bass bounce", "Syncopated roots, octaves, and short pickups."),
    ),
    "drums": (
        ("late", "Late pocket", "Soft snare, swung hats, and kicks behind the grid."),
        ("rim", "Rim and dust", "Sparse rim clicks, foot hats, and a restrained kick."),
        ("broken", "Broken beat", "Busier ghost notes and an offset kick conversation."),
    ),
    "texture": (
        ("tape", "Tape air", "Filtered tape hiss with slow level drift."),
        ("vinyl", "Vinyl floor", "Low surface noise with infrequent quiet ticks."),
        ("room", "Night room", "A dark, barely moving stereo room bed."),
    ),
}

THEMES = (
    ("after-hours", "After hours", "head", "velvet", "anchor", "late", "tape"),
    ("corner-table", "Corner table", "space", "pocket", "walk", "rim", "room"),
    ("loose-leaf", "Loose leaf", "turns", "broken", "bounce", "broken", "vinyl"),
)


def make_midi(bpm: float, name: str, *, drums: bool = False) -> tuple[pretty_midi.PrettyMIDI, pretty_midi.Instrument]:
    midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    instrument = pretty_midi.Instrument(0, is_drum=drums, name=name)
    midi.instruments.append(instrument)
    return midi, instrument


def active_chords(chart: Chart):
    return tuple(event for event in chart.chords if event.beat < BEATS)


def write_melody(chart: Chart, bpm: float, variant: str, path: Path, seed: int) -> None:
    midi, instrument = make_midi(bpm, f"melody-{variant}")
    rng = random.Random(seed ^ {"head": 11, "space": 23, "turns": 37}[variant])
    events = [event for event in chart.melody if event.beat < BEATS]
    for index, event in enumerate(events):
        bar = int(event.beat // 4)
        if variant == "space" and index not in (0, len(events) - 1):
            weak = event.beat % 2 not in (0, 1)
            repeated = index > 0 and events[index - 1].pitch == event.pitch
            if (weak or repeated) and rng.random() < 0.7:
                continue
        pitch = event.pitch
        if variant == "space" and bar >= 4 and pitch > 67:
            pitch -= 12
        if variant == "turns" and bar >= 4 and index % 7 in (1, 2):
            pitch += 12 if pitch < 70 else 0
        delay = 0.020 + rng.uniform(-0.006, 0.012)
        velocity = 61 + (5 if event.beat % 4 == 0 else 0) + rng.randint(-4, 5)
        duration = event.duration * (1.06 if variant == "space" else 0.9)
        if variant == "turns" and index % 8 == 3 and event.beat >= 0.25:
            grace_pitch = pitch - (1 if index % 16 == 3 else 2)
            add_note(instrument, bpm, event.beat - 0.18, 0.13, grace_pitch, max(42, velocity - 17), offset_seconds=delay)
        add_note(instrument, bpm, event.beat, duration, pitch, velocity, offset_seconds=delay)
    midi.write(str(path))


def write_keys(chart: Chart, bpm: float, variant: str, path: Path, seed: int) -> None:
    midi, instrument = make_midi(bpm, f"keys-{variant}")
    rng = random.Random(seed ^ {"velvet": 101, "pocket": 211, "broken": 307}[variant])
    previous = None
    for event in active_chords(chart):
        voicing = voice_chord(event.symbol, previous)
        previous = voicing
        if variant == "velvet":
            for index, pitch in enumerate(voicing):
                add_note(instrument, bpm, event.beat, max(0.35, event.duration * 0.94), pitch,
                         44 + index * 2 + rng.randint(-2, 2), offset_seconds=0.014 + index * 0.011)
        elif variant == "pocket":
            attacks = (0.0, 2.5) if event.duration >= 4 else (0.0,)
            for attack in attacks:
                for index, pitch in enumerate(voicing[1:]):
                    add_note(instrument, bpm, event.beat + attack, min(0.52, event.duration - attack), pitch,
                             48 + index * 3 + rng.randint(-3, 3), offset_seconds=0.024 + index * 0.008)
        else:
            offsets = (0.0, 0.75, 1.5, 2.5) if event.duration >= 4 else (0.0, 0.75)
            order = (0, 2, 1, 3)
            for index, offset in enumerate(offsets):
                add_note(instrument, bpm, event.beat + offset, min(0.66, event.duration - offset), voicing[order[index]],
                         43 + index * 3 + rng.randint(-2, 2), offset_seconds=0.018)
    midi.write(str(path))


def bass_pitch(root_pc: int) -> int:
    pitch = 36 + root_pc
    return pitch - 12 if pitch > 47 else pitch


def write_bass(chart: Chart, bpm: float, variant: str, path: Path, seed: int) -> None:
    midi, instrument = make_midi(bpm, f"bass-{variant}")
    rng = random.Random(seed ^ {"anchor": 401, "walk": 503, "bounce": 607}[variant])
    chords = active_chords(chart)
    for index, event in enumerate(chords):
        root_pc, intervals = parse_chord(event.symbol)
        root = bass_pitch(root_pc)
        next_root = bass_pitch(parse_chord(chords[(index + 1) % len(chords)].symbol)[0])
        if variant == "anchor":
            notes = [(0.0, root, 1.45, 76)]
            if event.duration >= 3:
                notes.append((2.0, root + 7, 0.82, 62))
        elif variant == "walk":
            chord_tones = [root, root + intervals[0], root + 7]
            notes = []
            for step in range(int(event.duration)):
                pitch = chord_tones[step % len(chord_tones)]
                if step == int(event.duration) - 1:
                    pitch = next_root + (-1 if next_root >= root else 1)
                notes.append((float(step), pitch, 0.72, 68 - step * 2))
        else:
            notes = [(0.0, root, 0.68, 78), (1.5, root + 12, 0.42, 61)]
            if event.duration >= 4:
                notes.extend(((2.75, root + 7, 0.46, 67), (3.5, next_root, 0.34, 58)))
        for offset, pitch, duration, velocity in notes:
            add_note(instrument, bpm, event.beat + offset, duration, pitch, velocity + rng.randint(-3, 3),
                     offset_seconds=0.022 + rng.uniform(-0.003, 0.006))
    midi.write(str(path))


def write_drums(bpm: float, variant: str, path: Path, seed: int) -> None:
    midi, instrument = make_midi(bpm, f"drums-{variant}", drums=True)
    rng = random.Random(seed ^ {"late": 701, "rim": 809, "broken": 907}[variant])

    def hit(beat: float, pitch: int, velocity: int, late: float = 0.0) -> None:
        add_note(instrument, bpm, beat, 0.1, pitch, max(1, min(127, velocity + rng.randint(-3, 3))),
                 offset_seconds=late)

    for bar in range(BARS):
        base = bar * 4
        if variant == "late":
            for offset, velocity in ((0.0, 78), (2.75, 64), (3.5, 48) if bar % 4 == 3 else (2.75, 0)):
                if velocity:
                    hit(base + offset, 36, velocity, 0.014)
            for offset in (1.0, 3.0):
                hit(base + offset, 40, 68, 0.034)
            for step in range(8):
                hit(base + step * 0.5, 42, 39 if step % 2 == 0 else 30, 0.012)
        elif variant == "rim":
            hit(base, 35, 62, 0.018)
            if bar % 2:
                hit(base + 2.5, 35, 48, 0.018)
            for offset in (1.0, 3.0):
                hit(base + offset, 37, 57, 0.028)
            for offset in (0.0, 1.5, 2.0, 3.5):
                hit(base + offset, 44, 35, 0.014)
        else:
            for offset, velocity in ((0.0, 79), (1.75, 55), (2.5, 67), (3.25, 51)):
                hit(base + offset, 36, velocity, 0.012)
            for offset in (1.0, 3.0):
                hit(base + offset, 38, 64, 0.031)
            for offset in (2.75, 3.5):
                hit(base + offset, 40, 25, 0.026)
            for step in range(8):
                if step not in (3, 7) or bar % 2:
                    hit(base + step * 0.5, 42, 36 if step % 2 == 0 else 27, 0.01)
            if bar in (3, 7):
                hit(base + 3.5, 46, 42, 0.012)
    midi.write(str(path))


def render_sfz(sfizz: Path, sfz: Path, midi: Path, wav: Path) -> None:
    if not sfizz.exists() or not sfz.exists():
        raise FileNotFoundError(f"missing sampler dependency: {sfizz if not sfizz.exists() else sfz}")
    subprocess.run(
        [str(sfizz), "--sfz", str(sfz), "--midi", str(midi), "--wav", str(wav), "-s", str(RATE), "-q", "3", "-p", "128"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def loop_frames(bpm: float) -> int:
    return round(BEATS * 60 / bpm * RATE)


def trim_loop(audio: np.ndarray, frames: int) -> np.ndarray:
    audio = fit_audio(audio, frames)
    fade = round(0.012 * RATE)
    audio[:fade] *= np.linspace(0, 1, fade)[:, None]
    audio[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return audio


def process_stem(channel: str, variant: str, audio: np.ndarray, frames: int) -> np.ndarray:
    audio = fit_audio(audio, frames)
    if channel == "melody":
        board = Pedalboard([HighpassFilter(145), LowpassFilter(6200), Compressor(-25, 2.0, 10, 140),
                            Chorus(0.24, 0.12, 7, 0.02, 0.11), Reverb(0.16, 0.6, 0.08, 0.86, 0.7), Gain(9.0)])
        audio = pan_mono(run_board(tape_warp(audio, 0.7), board), 0.11)
    elif channel == "keys":
        board = Pedalboard([HighpassFilter(105), LowpassFilter(5400), Compressor(-27, 2.0, 14, 170),
                            Distortion(1.0), Chorus(0.18, 0.15, 8, 0.01, 0.18),
                            Reverb(0.2, 0.66, 0.09, 0.9, 0.72), Gain(3.5)])
        audio = run_board(tape_warp(audio, 1.0), board)
    elif channel == "bass":
        board = Pedalboard([HighpassFilter(30), LowpassFilter(1450), Compressor(-33, 3.0, 18, 180),
                            Distortion(0.55), Gain(21.0)])
        audio = pan_mono(run_board(audio, board), 0.0)
    else:
        board = Pedalboard([HighpassFilter(36), LowpassFilter(8200), Compressor(-27, 2.4, 7, 110),
                            Distortion(0.6), Reverb(0.07, 0.7, 0.02, 0.97, 0.55), Gain(4.5)])
        audio = run_board(audio, board)
    peak = float(np.max(np.abs(audio)))
    if peak > 0.88:
        audio *= 0.88 / peak
    return trim_loop(audio, frames)


def texture(variant: str, frames: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed ^ {"tape": 1009, "vinyl": 1103, "room": 1201}[variant])
    white = rng.normal(0, 1, (frames, 2)).astype(np.float32)
    if variant == "tape":
        audio = run_board(white, Pedalboard([HighpassFilter(240), LowpassFilter(6700)])) * 0.0045
        drift = 0.72 + 0.28 * np.sin(np.arange(frames) * 2 * np.pi / frames * 2.0)
        audio *= drift[:, None]
    elif variant == "vinyl":
        audio = run_board(white, Pedalboard([HighpassFilter(500), LowpassFilter(7600)])) * 0.0036
        for _ in range(12):
            start = int(rng.integers(0, frames - 220))
            length = int(rng.integers(35, 180))
            tick = rng.normal(0, 0.006, (length, 1)).astype(np.float32) * np.linspace(1, 0, length)[:, None]
            audio[start:start + length] += np.repeat(tick, 2, axis=1)
    else:
        audio = run_board(white, Pedalboard([HighpassFilter(90), LowpassFilter(1100)])) * 0.0032
        audio[:, 1] = np.roll(audio[:, 1], 613)
    return trim_loop(audio, frames)


def render(chart: Chart, output: Path, public: Path, bpm: float, seed: int,
           sfizz: Path, rhodes: Path, bass_sfz: Path, drums_sfz: Path) -> dict[str, object]:
    midi_dir = output / "midi"
    raw_dir = output / "raw"
    stem_dir = public / "stems"
    for directory in (midi_dir, raw_dir, stem_dir):
        directory.mkdir(parents=True, exist_ok=True)
    frames = loop_frames(bpm)
    channels: dict[str, list[dict[str, object]]] = {}
    for channel, variants in VARIANTS.items():
        channel_items = []
        for variant_id, label, description in variants:
            filename = f"{channel}-{variant_id}.ogg"
            if channel == "texture":
                audio = texture(variant_id, frames, seed)
            else:
                midi_path = midi_dir / f"{channel}-{variant_id}.mid"
                if channel == "melody":
                    write_melody(chart, bpm, variant_id, midi_path, seed)
                    sfz = rhodes
                elif channel == "keys":
                    write_keys(chart, bpm, variant_id, midi_path, seed)
                    sfz = rhodes
                elif channel == "bass":
                    write_bass(chart, bpm, variant_id, midi_path, seed)
                    sfz = bass_sfz
                else:
                    write_drums(bpm, variant_id, midi_path, seed)
                    sfz = drums_sfz
                wav_path = raw_dir / f"{channel}-{variant_id}.wav"
                render_sfz(sfizz, sfz, midi_path, wav_path)
                audio = process_stem(channel, variant_id, read_audio(wav_path), frames)
            path = stem_dir / filename
            write_audio(path, audio)
            channel_items.append({
                "id": variant_id,
                "label": label,
                "description": description,
                "file": f"stems/{filename}",
                "metrics": audio_metrics(audio),
            })
        channels[channel] = channel_items

    themes = [{
        "id": values[0],
        "label": values[1],
        "selections": dict(zip(VARIANTS, values[2:])),
    } for values in THEMES]
    manifest: dict[str, object] = {
        "schemaVersion": 2,
        "title": chart.title,
        "composers": chart.composers,
        "year": chart.year,
        "sourceUrl": chart.source_url,
        "bpm": bpm,
        "bars": BARS,
        "beats": BEATS,
        "sampleRate": RATE,
        "loopFrames": frames,
        "durationSeconds": frames / RATE,
        "seed": seed,
        "channels": channels,
        "themes": themes,
        "defaultTheme": themes[0]["id"],
        "changes": [{"beat": event.beat, "duration": event.duration, "symbol": event.symbol}
                    for event in active_chords(chart)],
        "sampleLibraries": [
            "jRhodes3c · 1977 Rhodes Mark I · five velocity layers",
            "VSCO 2 CE · upright bass pizzicato · velocity and round-robin samples",
            "Salamander Drumkit · 500+ acoustic hits · velocity and random round robins",
        ],
    }
    (public / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chart", type=Path, default=DEFAULT_CHART)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--public", type=Path, default=DEFAULT_PUBLIC)
    parser.add_argument("--bpm", type=float, default=74.0)
    parser.add_argument("--seed", type=int, default=20260717)
    parser.add_argument("--sfizz", type=Path, default=DEFAULT_SFIZZ)
    parser.add_argument("--rhodes", type=Path, default=DEFAULT_RHODES)
    parser.add_argument("--bass-sfz", type=Path, default=DEFAULT_BASS)
    parser.add_argument("--drums-sfz", type=Path, default=DEFAULT_DRUMS)
    args = parser.parse_args()
    result = render(load_chart(args.chart), args.output, args.public, args.bpm, args.seed,
                    args.sfizz, args.rhodes, args.bass_sfz, args.drums_sfz)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
