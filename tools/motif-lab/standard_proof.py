#!/usr/bin/env python3
"""Render a fixed jazz lead sheet through a sampled lo-fi production chain."""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pretty_midi
import soundfile as sf
from pedalboard import (
    Chorus,
    Compressor,
    Delay,
    Distortion,
    Gain,
    HighpassFilter,
    Limiter,
    LowpassFilter,
    Pedalboard,
    Reverb,
)
from scipy.signal import resample_poly


RATE = 48_000
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHART = Path(__file__).parent / "standards" / "after-youve-gone.json"
DEFAULT_OUTPUT = ROOT / "target" / "motif-lab" / "standard-proof"
DEFAULT_PUBLIC = ROOT / "apps" / "mesh-lab" / "public" / "motif-lab"
DEFAULT_SYNTH = Path.home() / ".cache/lofi-tools/fluidsynth/root/usr/bin/fluidsynth"
DEFAULT_SYNTH_LIBS = Path.home() / ".cache/lofi-tools/fluidsynth/root/usr/lib/x86_64-linux-gnu"
DEFAULT_SOUNDFONT = Path.home() / ".cache/lofi-tools/soundfonts/MuseScore_General.sf3"
DEFAULT_SAMPLE_ROOT = Path.home() / ".cache/lofi-tools/sample-pi/drums/one-shots"
DEFAULT_FFMPEG = Path.home() / ".cache/lofi-tools/audio-analysis/.venv/bin/ffmpeg"

NOTE_PCS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
CHORD_INTERVALS = {
    "6/9": (4, 7, 9, 14),
    "maj9": (4, 7, 11, 14),
    "m9": (3, 7, 10, 14),
    "m7": (3, 7, 10, 14),
    "7b9": (4, 7, 10, 13),
    "7#9": (4, 7, 10, 15),
    "13": (4, 10, 14, 21),
    "9": (4, 7, 10, 14),
    "7": (4, 7, 10, 14),
}
CHORD_RE = re.compile(r"^([A-G])([b#]?)(.*)$")


@dataclass(frozen=True)
class ChordEvent:
    beat: float
    duration: float
    symbol: str


@dataclass(frozen=True)
class NoteEvent:
    beat: float
    duration: float
    pitch: int


@dataclass(frozen=True)
class DrumHit:
    beat: float
    kind: str
    gain: float
    pan: float = 0.0


@dataclass(frozen=True)
class Chart:
    title: str
    composers: tuple[str, ...]
    year: int
    source: str
    source_url: str
    bars: int
    chords: tuple[ChordEvent, ...]
    melody: tuple[NoteEvent, ...]


def note_number(name: str) -> int:
    match = re.fullmatch(r"([A-G])([b#]?)(-?\d+)", name)
    if not match:
        raise ValueError(f"invalid note name: {name}")
    letter, accidental, octave_text = match.groups()
    accidental_offset = {"": 0, "b": -1, "#": 1}[accidental]
    return 12 * (int(octave_text) + 1) + NOTE_PCS[letter] + accidental_offset


def load_chart(path: Path) -> Chart:
    data = json.loads(path.read_text())
    if data["schema_version"] != 1 or data["meter"] != [4, 4]:
        raise ValueError("standard proof currently requires schema 1 in 4/4")
    chart = Chart(
        title=data["title"],
        composers=tuple(data["composers"]),
        year=int(data["year"]),
        source=data["source"],
        source_url=data["source_url"],
        bars=int(data["bars"]),
        chords=tuple(ChordEvent(**event) for event in data["chords"]),
        melody=tuple(
            NoteEvent(event["beat"], event["duration"], note_number(event["note"]))
            for event in data["melody"]
        ),
    )
    total_beats = chart.bars * 4
    if not chart.chords or chart.chords[0].beat != 0:
        raise ValueError("chart must start with a chord")
    for event in (*chart.chords, *chart.melody):
        if event.beat < 0 or event.duration <= 0 or event.beat + event.duration > total_beats + 1:
            raise ValueError(f"event outside chart: {event}")
    return chart


def parse_chord(symbol: str) -> tuple[int, tuple[int, ...]]:
    match = CHORD_RE.match(symbol)
    if not match:
        raise ValueError(f"invalid chord symbol: {symbol}")
    letter, accidental, quality = match.groups()
    root = (NOTE_PCS[letter] + {"": 0, "b": -1, "#": 1}[accidental]) % 12
    for name in sorted(CHORD_INTERVALS, key=len, reverse=True):
        if quality == name:
            return root, CHORD_INTERVALS[name]
    raise ValueError(f"unsupported chord quality: {symbol}")


def voice_chord(symbol: str, previous: tuple[int, ...] | None) -> tuple[int, ...]:
    root, intervals = parse_chord(symbol)
    pitch_classes = tuple((root + interval) % 12 for interval in intervals)
    choices = [tuple(pitch for pitch in range(48, 77) if pitch % 12 == pc) for pc in pitch_classes]
    candidates = set()
    for pitches in itertools.product(*choices):
        candidate = tuple(sorted(pitches))
        if len(set(candidate)) != 4 or candidate[-1] - candidate[0] > 19:
            continue
        candidates.add(candidate)
    if not candidates:
        raise ValueError(f"no playable voicing for {symbol}")

    def score(candidate: tuple[int, ...]) -> float:
        center_penalty = abs(sum(candidate) / len(candidate) - 62) * 0.35
        if previous is None:
            return center_penalty + (candidate[-1] - candidate[0]) * 0.05
        motion = sum(abs(current - prior) for current, prior in zip(candidate, previous))
        return motion + center_penalty

    return min(candidates, key=score)


def beat_seconds(beat: float, bpm: float, swing: bool = True) -> float:
    swung = beat
    fraction = beat - math.floor(beat)
    if swing and math.isclose(fraction, 0.5, abs_tol=1e-6):
        swung += 0.11
    return swung * 60.0 / bpm


def add_note(
    instrument: pretty_midi.Instrument,
    bpm: float,
    beat: float,
    duration: float,
    pitch: int,
    velocity: int,
    *,
    swing: bool = True,
    offset_seconds: float = 0.0,
) -> None:
    start = max(0.0, beat_seconds(beat, bpm, swing) + offset_seconds)
    end = max(start + 0.04, beat_seconds(beat + duration, bpm, swing) + offset_seconds)
    instrument.notes.append(pretty_midi.Note(velocity, pitch, start, end))


def drum_pattern(bars: int, seed: int) -> tuple[DrumHit, ...]:
    rng = random.Random(seed)
    hits: list[DrumHit] = []
    kick_patterns = ((0.0, 2.75), (0.0, 1.75, 3.25), (0.0, 2.5), (0.0, 2.75, 3.5))
    for bar in range(bars):
        base = bar * 4
        kicks = kick_patterns[(bar // 2 + (1 if bar >= 12 else 0)) % len(kick_patterns)]
        for index, offset in enumerate(kicks):
            hits.append(DrumHit(base + offset, "kick", (0.92 if index == 0 else 0.72) * rng.uniform(0.94, 1.04)))
        for offset in (1.0, 3.0):
            hits.append(DrumHit(base + offset, "snare", rng.uniform(0.77, 0.9), rng.uniform(-0.04, 0.04)))
        if bar % 4 == 3:
            hits.append(DrumHit(base + 2.75, "ghost", rng.uniform(0.16, 0.22), 0.12))
        for step in range(8):
            if bar < 4 and step % 2:
                continue
            if step in (5, 7) and rng.random() < 0.18:
                continue
            gain = rng.uniform(0.16, 0.27) * (1.15 if step % 2 == 0 else 0.9)
            hits.append(DrumHit(base + step * 0.5, "hat", gain, rng.uniform(-0.28, 0.28)))
        if bar in (7, 15, 19):
            hits.append(DrumHit(base + 3.5, "open_hat", 0.2, 0.2))
    return tuple(hits)


def build_midis(chart: Chart, output: Path, bpm: float, seed: int) -> tuple[Path, dict[str, Path], tuple[DrumHit, ...]]:
    output.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    midis: dict[str, pretty_midi.PrettyMIDI] = {}
    instruments: dict[str, pretty_midi.Instrument] = {}
    settings = {
        "melody": (11, "Vibraphone melody"),
        "harmony": (4, "Sampled electric piano"),
        "bass": (32, "Sampled acoustic bass"),
    }
    for name, (program, label) in settings.items():
        midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
        instrument = pretty_midi.Instrument(program, name=label)
        midi.instruments.append(instrument)
        midis[name] = midi
        instruments[name] = instrument

    for index, event in enumerate(chart.melody):
        bar = int(event.beat // 4)
        phrase_lift = 4 if 8 <= bar < 16 else 0
        velocity = 70 + phrase_lift + rng.randint(-5, 5)
        add_note(
            instruments["melody"], bpm, event.beat, event.duration * 0.94, event.pitch, velocity,
            offset_seconds=rng.uniform(-0.006, 0.009),
        )

    previous_voicing: tuple[int, ...] | None = None
    roots: list[int] = []
    for event in chart.chords:
        root, _ = parse_chord(event.symbol)
        roots.append(root)
        voicing = voice_chord(event.symbol, previous_voicing)
        previous_voicing = voicing
        chord_duration = max(0.35, min(event.duration * 0.9, event.duration - 0.08))
        for pitch_index, pitch in enumerate(voicing):
            add_note(
                instruments["harmony"], bpm, event.beat, chord_duration, pitch,
                48 + pitch_index * 2 + rng.randint(-3, 3), offset_seconds=rng.uniform(0.012, 0.026),
            )

    for index, event in enumerate(chart.chords):
        root = 36 + roots[index]
        if root > 47:
            root -= 12
        next_root = 36 + roots[(index + 1) % len(roots)]
        if next_root > 47:
            next_root -= 12
        add_note(instruments["bass"], bpm, event.beat, min(1.55, event.duration * 0.7), root, rng.randint(66, 75), offset_seconds=0.018)
        if event.duration >= 3:
            fifth = root + 7
            add_note(instruments["bass"], bpm, event.beat + 2, 0.85, fifth, rng.randint(55, 65), offset_seconds=0.025)
            approach = next_root - 1 if next_root >= root else next_root + 1
            add_note(instruments["bass"], bpm, event.beat + event.duration - 0.5, 0.35, approach, rng.randint(50, 59), offset_seconds=0.02)

    stem_paths: dict[str, Path] = {}
    for name, midi in midis.items():
        path = output / f"{name}.mid"
        midi.write(str(path))
        stem_paths[name] = path

    hits = drum_pattern(chart.bars, seed)
    dry = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    for name, (program, label) in settings.items():
        cloned = pretty_midi.Instrument(program, name=label)
        cloned.notes.extend(instruments[name].notes)
        dry.instruments.append(cloned)
    drums = pretty_midi.Instrument(0, is_drum=True, name="GM drums")
    drum_notes = {"kick": 36, "snare": 38, "ghost": 40, "hat": 42, "open_hat": 46}
    for hit in hits:
        add_note(drums, bpm, hit.beat, 0.1, drum_notes[hit.kind], max(1, min(127, round(hit.gain * 110))))
    dry.instruments.append(drums)
    dry_path = output / "dry-arrangement.mid"
    dry.write(str(dry_path))
    return dry_path, stem_paths, hits


def synthesize(midi_path: Path, output: Path, soundfont: Path) -> None:
    synth = Path(os.environ.get("LOFI_FLUIDSYNTH", DEFAULT_SYNTH))
    if not synth.exists() or not soundfont.exists():
        raise FileNotFoundError("FluidSynth or the sampled SoundFont is missing; see tools/motif-lab/README.md")
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = f"{DEFAULT_SYNTH_LIBS}:{env.get('LD_LIBRARY_PATH', '')}"
    subprocess.run(
        [str(synth), "-ni", "-R", "0", "-C", "0", "-g", "0.62", str(soundfont), str(midi_path), "-F", str(output), "-r", str(RATE)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def read_audio(path: Path) -> np.ndarray:
    audio, rate = sf.read(path, always_2d=True, dtype="float32")
    if rate != RATE:
        divisor = math.gcd(rate, RATE)
        audio = resample_poly(audio, RATE // divisor, rate // divisor, axis=0).astype(np.float32)
    return audio


def fit_audio(audio: np.ndarray, frames: int) -> np.ndarray:
    if len(audio) >= frames:
        return audio[:frames].copy()
    return np.pad(audio, ((0, frames - len(audio)), (0, 0)))


def run_board(audio: np.ndarray, board: Pedalboard) -> np.ndarray:
    return np.asarray(board(audio.T, RATE, reset=True).T, dtype=np.float32)


def tape_warp(audio: np.ndarray, depth_samples: float = 1.5) -> np.ndarray:
    frames = len(audio)
    time = np.arange(frames, dtype=np.float64) / RATE
    source = np.arange(frames, dtype=np.float64)
    source += depth_samples * np.sin(2 * np.pi * 0.19 * time)
    source += depth_samples * 0.28 * np.sin(2 * np.pi * 0.53 * time + 1.1)
    warped = np.empty_like(audio)
    positions = np.arange(frames)
    for channel in range(audio.shape[1]):
        warped[:, channel] = np.interp(source, positions, audio[:, channel], left=0, right=0)
    return warped


def pan_mono(audio: np.ndarray, pan: float) -> np.ndarray:
    mono = np.mean(audio, axis=1)
    return pan_sample(mono, pan)


def haas_spread(audio: np.ndarray, delay_ms: float = 8.5) -> np.ndarray:
    mono = np.mean(audio, axis=1)
    delay = max(1, round(delay_ms * RATE / 1_000))
    delayed = np.pad(mono, (delay, 0))[: len(mono)]
    return np.column_stack((mono * 0.92 + delayed * 0.08, delayed * 0.86 + mono * 0.14))


def apply_bar_gains(audio: np.ndarray, bpm: float, sections: tuple[tuple[int, int, float], ...]) -> np.ndarray:
    envelope = np.ones(len(audio), dtype=np.float32)
    fade_frames = round(0.08 * RATE)
    for start_bar, end_bar, gain in sections:
        start = round(beat_seconds(start_bar * 4, bpm, swing=False) * RATE)
        end = min(len(audio), round(beat_seconds(end_bar * 4, bpm, swing=False) * RATE))
        envelope[start:end] = gain
        if start > 0:
            fade_start = max(0, start - fade_frames)
            envelope[fade_start:start] = np.linspace(envelope[fade_start], gain, start - fade_start)
        if end < len(audio):
            fade_end = min(len(audio), end + fade_frames)
            envelope[end:fade_end] = np.linspace(gain, envelope[fade_end - 1], fade_end - end)
    return audio * envelope[:, None]


def load_one_shot(path: Path) -> np.ndarray:
    audio = read_audio(path)
    mono = np.mean(audio, axis=1)
    peak = float(np.max(np.abs(mono)))
    if peak > 0:
        mono = mono / peak
    return mono.astype(np.float32)


def pan_sample(sample: np.ndarray, pan: float) -> np.ndarray:
    angle = (pan + 1) * math.pi / 4
    return np.column_stack((sample * math.cos(angle), sample * math.sin(angle)))


def render_drums(hits: tuple[DrumHit, ...], bpm: float, frames: int, sample_root: Path) -> np.ndarray:
    sample_paths = {
        "kick": sample_root / "kick" / "bd_boom.flac",
        "snare": sample_root / "snare" / "sn_dub.flac",
        "ghost": sample_root / "snare" / "drum_snare_soft.flac",
        "hat": sample_root / "cymbal" / "drum_cymbal_closed.flac",
        "open_hat": sample_root / "cymbal" / "drum_cymbal_open.flac",
    }
    missing = [str(path) for path in sample_paths.values() if not path.exists()]
    if missing:
        raise FileNotFoundError("missing Sample Pi one-shots: " + ", ".join(missing))
    samples = {name: load_one_shot(path) for name, path in sample_paths.items()}
    audio = np.zeros((frames, 2), dtype=np.float32)
    for hit in hits:
        start = round(beat_seconds(hit.beat, bpm) * RATE)
        placed = pan_sample(samples[hit.kind], hit.pan) * hit.gain
        end = min(frames, start + len(placed))
        audio[start:end] += placed[: end - start]
    return audio


def vinyl_bed(frames: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    white = rng.normal(0, 1, frames).astype(np.float32)
    bed = run_board(np.column_stack((white, white)), Pedalboard([HighpassFilter(180), LowpassFilter(7_500)]))
    bed *= 0.0014
    for _ in range(max(8, frames // (RATE * 3))):
        start = int(rng.integers(0, max(1, frames - 180)))
        length = int(rng.integers(30, 150))
        crackle = rng.normal(0, 1, length).astype(np.float32) * np.linspace(1, 0, length)
        pan = float(rng.uniform(-0.8, 0.8))
        bed[start : start + length] += pan_sample(crackle, pan) * float(rng.uniform(0.006, 0.018))
    return bed


def audio_metrics(audio: np.ndarray) -> dict[str, float | int]:
    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
    spectrum = np.abs(np.fft.rfft(np.mean(audio, axis=1))) ** 2
    frequencies = np.fft.rfftfreq(len(audio), 1 / RATE)
    total_energy = float(np.sum(spectrum)) or 1.0
    return {
        "duration_seconds": round(len(audio) / RATE, 3),
        "peak_dbfs": round(20 * math.log10(max(peak, 1e-9)), 3),
        "rms_dbfs": round(20 * math.log10(max(rms, 1e-9)), 3),
        "clipped_samples": int(np.sum(np.abs(audio) >= 1.0)),
        "low_band_ratio": round(float(np.sum(spectrum[frequencies < 250])) / total_energy, 4),
        "high_band_ratio": round(float(np.sum(spectrum[frequencies > 8_000])) / total_energy, 4),
    }


def write_audio(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".ogg":
        encoder = Path(os.environ.get("LOFI_FFMPEG", DEFAULT_FFMPEG))
        if not encoder.exists():
            raise FileNotFoundError("FFmpeg is required for browser audio encoding")
        intermediate = path.with_suffix(".encode.wav")
        sf.write(intermediate, audio, RATE, subtype="PCM_24")
        try:
            subprocess.run(
                [str(encoder), "-y", "-loglevel", "error", "-i", str(intermediate), "-c:a", "libopus", "-b:a", "160k", str(path)],
                check=True,
            )
        finally:
            intermediate.unlink(missing_ok=True)
        return
    sf.write(path, audio, RATE, subtype="PCM_24")


def render_proof(chart: Chart, output: Path, public: Path, bpm: float, seed: int, soundfont: Path, sample_root: Path) -> dict[str, object]:
    dry_midi, stem_midis, hits = build_midis(chart, output, bpm, seed)
    raw_dir = output / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    dry_raw = raw_dir / "dry.wav"
    synthesize(dry_midi, dry_raw, soundfont)
    stem_audio: dict[str, np.ndarray] = {}
    for name, path in stem_midis.items():
        raw_path = raw_dir / f"{name}.wav"
        synthesize(path, raw_path, soundfont)
        stem_audio[name] = read_audio(raw_path)

    duration_seconds = beat_seconds(chart.bars * 4, bpm, swing=False) + 4.0
    frames = math.ceil(duration_seconds * RATE)
    dry = fit_audio(read_audio(dry_raw), frames)
    dry_peak = float(np.max(np.abs(dry)))
    if dry_peak:
        dry *= 0.84 / dry_peak

    melody = fit_audio(stem_audio["melody"], frames)
    harmony = fit_audio(stem_audio["harmony"], frames)
    bass = fit_audio(stem_audio["bass"], frames)
    drums = render_drums(hits, bpm, frames, sample_root)

    melody = run_board(tape_warp(melody, 1.1), Pedalboard([
        HighpassFilter(155), LowpassFilter(6_600), Compressor(-24, 2.2, 8, 120),
        Chorus(0.35, 0.14, 7.0, 0.04, 0.16), Delay(0.235, 0.16, 0.1),
        Reverb(0.24, 0.62, 0.13, 0.83, 0.8), Gain(9.5),
    ]))
    harmony = run_board(tape_warp(harmony, 1.8), Pedalboard([
        HighpassFilter(105), LowpassFilter(5_800), Compressor(-25, 2.4, 12, 180),
        Distortion(2.5), Chorus(0.22, 0.18, 8.0, 0.02, 0.22),
        Reverb(0.3, 0.68, 0.11, 0.89, 0.75), Gain(2.0),
    ]))
    bass = run_board(bass, Pedalboard([
        HighpassFilter(34), LowpassFilter(1_850), Compressor(-28, 3.2, 18, 150),
        Distortion(1.6), Gain(7.5),
    ]))
    drums = run_board(drums, Pedalboard([
        HighpassFilter(38), LowpassFilter(9_200), Compressor(-21, 3.5, 5, 95),
        Distortion(1.8), Reverb(0.12, 0.75, 0.035, 0.96, 0.65), Gain(-9.5),
    ]))

    melody = pan_mono(melody, 0.14)
    harmony = haas_spread(harmony)
    bass = pan_mono(bass, 0.0)
    melody = apply_bar_gains(melody, bpm, ((0, 4, 0.88), (12, 16, 1.06)))
    harmony = apply_bar_gains(harmony, bpm, ((0, 4, 0.72), (12, 16, 0.88)))
    bass = apply_bar_gains(bass, bpm, ((0, 4, 0.82), (12, 16, 0.94)))
    drums = apply_bar_gains(drums, bpm, ((0, 4, 0.68), (12, 16, 0.78)))

    mix = melody + harmony + bass + drums + vinyl_bed(frames, seed ^ 0xA51CE)
    mix = run_board(mix, Pedalboard([
        HighpassFilter(28), LowpassFilter(12_200), Compressor(-18, 1.7, 22, 180),
        Distortion(0.8), Limiter(-1.5, 90),
    ]))
    peak = float(np.max(np.abs(mix)))
    if peak:
        mix *= (10 ** (-1.5 / 20)) / peak

    public.mkdir(parents=True, exist_ok=True)
    outputs = {
        "dry": public / "after-youve-gone-dry.ogg",
        "master": public / "after-youve-gone-lofi.ogg",
        "master_wav": output / "after-youve-gone-lofi.wav",
    }
    write_audio(outputs["dry"], dry)
    write_audio(outputs["master"], mix)
    write_audio(outputs["master_wav"], mix)

    manifest: dict[str, object] = {
        "schemaVersion": 1,
        "title": chart.title,
        "composers": chart.composers,
        "year": chart.year,
        "source": chart.source,
        "sourceUrl": chart.source_url,
        "bpm": bpm,
        "bars": chart.bars,
        "seed": seed,
        "melodyEventCount": len(chart.melody),
        "chordEventCount": len(chart.chords),
        "changes": [
            {"beat": event.beat, "duration": event.duration, "symbol": event.symbol}
            for event in chart.chords
        ],
        "sampledInstruments": ["MuseScore electric piano", "MuseScore vibraphone", "MuseScore acoustic bass"],
        "drumSamples": ["Sample Pi bd_boom", "sn_dub", "drum_snare_soft", "closed/open cymbal"],
        "effects": ["per-stem EQ", "compression", "chorus", "delay", "reverb", "saturation", "tape wow", "vinyl bed", "master limiting"],
        "files": {"dry": outputs["dry"].name, "master": outputs["master"].name},
        "metrics": {"dry": audio_metrics(dry), "master": audio_metrics(mix)},
        "stemLevelsDbfs": {
            name: audio_metrics(stem)["rms_dbfs"]
            for name, stem in (("melody", melody), ("harmony", harmony), ("bass", bass), ("drums", drums))
        },
    }
    (public / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chart", type=Path, default=DEFAULT_CHART)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--public", type=Path, default=DEFAULT_PUBLIC)
    parser.add_argument("--soundfont", type=Path, default=DEFAULT_SOUNDFONT)
    parser.add_argument("--sample-root", type=Path, default=DEFAULT_SAMPLE_ROOT)
    parser.add_argument("--bpm", type=float, default=74.0)
    parser.add_argument("--seed", type=int, default=20260717)
    args = parser.parse_args()
    manifest = render_proof(
        load_chart(args.chart), args.output, args.public, args.bpm, args.seed,
        args.soundfont, args.sample_root,
    )
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
