#!/usr/bin/env python3
"""Reconstruct a generated lo-fi scene using symbols and the device sample pack only."""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

sys.path.insert(0, str(Path(__file__).parent))
import roundtrip  # noqa: E402
import transcribe  # noqa: E402


RATE = roundtrip.TARGET_RATE
ROOT = Path(__file__).resolve().parents[2]
PITCH_CLASSES = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4,
                 "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8,
                 "A": 9, "A#": 10, "Bb": 10, "B": 11}
PC_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
CHORD_INTERVALS = {
    "maj7": (0, 4, 7, 11),
    "min7": (0, 3, 7, 10),
    "7": (0, 4, 7, 10),
    "dim7": (0, 3, 6, 9),
    "maj": (0, 4, 7),
    "min": (0, 3, 7),
}


@dataclass(frozen=True)
class Note:
    start: float
    end: float
    midi: int
    velocity: int


@dataclass(frozen=True)
class DrumHit:
    start: float
    kind: str
    velocity: int


@dataclass(frozen=True)
class Chord:
    start: float
    duration: float
    root: int
    quality: str
    confidence: float
    voicing: tuple[int, ...] = ()

    @property
    def name(self) -> str:
        suffix = {"maj7": "maj7", "min7": "m7", "7": "7", "dim7": "dim7", "maj": "", "min": "m"}[self.quality]
        return f"{PC_NAMES[self.root]}{suffix}"


def mono(path: Path) -> np.ndarray:
    return roundtrip.load_audio(path, RATE).mean(axis=1)


def detect_key(audio: np.ndarray) -> tuple[int, str, list[dict[str, object]]]:
    harmonic = librosa.effects.harmonic(audio)
    chroma = librosa.feature.chroma_cqt(y=harmonic, sr=RATE).mean(axis=1)
    chroma /= max(float(np.linalg.norm(chroma)), 1e-9)
    results = []
    for tonic in range(12):
        for mode, profile in (("Major", MAJOR_PROFILE), ("Minor", MINOR_PROFILE)):
            template = np.roll(profile, tonic)
            score = float(np.dot(chroma, template) / np.linalg.norm(template))
            results.append({"tonic": tonic, "key": PC_NAMES[tonic], "mode": mode, "score": round(score, 5)})
    results.sort(key=lambda item: item["score"], reverse=True)
    best = results[0]
    return int(best["tonic"]), str(best["mode"]), results[:6]


def chord_vocabulary(tonic: int, mode: str) -> list[tuple[int, str]]:
    if mode == "Minor":
        degrees = ((0, "min7"), (2, "dim7"), (3, "maj7"), (5, "min7"),
                   (7, "7"), (8, "maj7"), (10, "maj7"))
    else:
        degrees = ((0, "maj7"), (2, "min7"), (4, "min7"), (5, "maj7"),
                   (7, "7"), (9, "min7"), (11, "dim7"))
    vocabulary = [((tonic + interval) % 12, quality) for interval, quality in degrees]
    # Common borrowed colors in jazzy lo-fi: minor iv and flat-VII major.
    vocabulary.extend([((tonic + 5) % 12, "min7"), ((tonic + 10) % 12, "maj7")])
    return list(dict.fromkeys(vocabulary))


def detect_chords(
    harmonic_audio: np.ndarray,
    bass_audio: np.ndarray,
    tonic: int,
    mode: str,
    bars: int,
    beat_seconds: float,
) -> list[Chord]:
    hop = 256
    harmonic_chroma = librosa.feature.chroma_cqt(y=librosa.effects.harmonic(harmonic_audio), sr=RATE, hop_length=hop)
    bass_chroma = librosa.feature.chroma_cqt(
        y=librosa.effects.harmonic(bass_audio), sr=RATE, hop_length=hop, fmin=librosa.note_to_hz("C1"), n_octaves=4
    )
    vocabulary = chord_vocabulary(tonic, mode)
    emissions = np.zeros((bars, len(vocabulary)), dtype=np.float32)
    for bar in range(bars):
        start = round(bar * 4 * beat_seconds * RATE / hop)
        end = round((bar + 1) * 4 * beat_seconds * RATE / hop)
        hc = harmonic_chroma[:, start:end].mean(axis=1)
        bc = bass_chroma[:, start:end].mean(axis=1)
        hc /= max(float(hc.sum()), 1e-9)
        bc /= max(float(bc.sum()), 1e-9)
        for index, (root, quality) in enumerate(vocabulary):
            pcs = {(root + interval) % 12 for interval in CHORD_INTERVALS[quality]}
            chord_energy = sum(float(hc[pc]) for pc in pcs)
            outside = 1.0 - chord_energy
            third = (root + CHORD_INTERVALS[quality][1]) % 12
            defining = float(hc[root] + hc[third])
            emissions[bar, index] = chord_energy - 0.22 * outside + 0.28 * float(bc[root]) + 0.08 * defining

    scores = np.full_like(emissions, -1e9)
    back = np.zeros_like(emissions, dtype=np.int16)
    scores[0] = emissions[0]
    for bar in range(1, bars):
        for current, (root, quality) in enumerate(vocabulary):
            current_pcs = {(root + value) % 12 for value in CHORD_INTERVALS[quality]}
            options = []
            for previous, (old_root, old_quality) in enumerate(vocabulary):
                old_pcs = {(old_root + value) % 12 for value in CHORD_INTERVALS[old_quality]}
                common = len(current_pcs & old_pcs)
                root_motion = min((root - old_root) % 12, (old_root - root) % 12)
                transition = common * 0.018 + (0.035 if root_motion in (5, 7) else 0.0)
                transition += 0.025 if current == previous else 0.0
                options.append(float(scores[bar - 1, previous]) + transition)
            best = int(np.argmax(options))
            scores[bar, current] = emissions[bar, current] + options[best]
            back[bar, current] = best
    path = [int(np.argmax(scores[-1]))]
    for bar in range(bars - 1, 0, -1):
        path.append(int(back[bar, path[-1]]))
    path.reverse()
    chords = []
    for bar, index in enumerate(path):
        ordered = np.sort(emissions[bar])
        confidence = float(ordered[-1] - ordered[-2]) if len(ordered) > 1 else 0.0
        root, quality = vocabulary[index]
        chords.append(Chord(bar * 4 * beat_seconds, 4 * beat_seconds, root, quality, confidence))
    return chords


def choose_voicing(chord: Chord, previous: tuple[int, ...] | None) -> tuple[int, ...]:
    intervals = list(CHORD_INTERVALS[chord.quality])
    if chord.quality in ("maj7", "min7", "7"):
        intervals = [intervals[0], intervals[1], intervals[3], 14]
    pitch_options = []
    for interval in intervals[:4]:
        pc = (chord.root + interval) % 12
        pitch_options.append(tuple(note for note in range(48, 77) if note % 12 == pc))
    best: tuple[float, tuple[int, ...]] | None = None
    for notes in itertools.product(*pitch_options):
        voiced = tuple(sorted(notes))
        if len(set(voiced)) < len(voiced) or max(np.diff(voiced), default=0) > 12:
            continue
        if previous is None:
            targets = (52, 57, 62, 67)
            cost = sum(abs(note - targets[index]) for index, note in enumerate(voiced))
        else:
            cost = sum(abs(note - previous[index]) for index, note in enumerate(voiced))
            cost += max(0, abs(voiced[-1] - previous[-1]) - 5) * 1.5
        if voiced[0] < 50 and voiced[1] - voiced[0] < 5:
            cost += 8
        if best is None or cost < best[0]:
            best = (float(cost), voiced)
    assert best is not None
    return best[1]


def voice_chords(chords: list[Chord]) -> list[Chord]:
    voiced = []
    previous = None
    for chord in chords:
        voicing = choose_voicing(chord, previous)
        voiced.append(Chord(chord.start, chord.duration, chord.root, chord.quality, chord.confidence, voicing))
        previous = voicing
    return voiced


def merge_raw_notes(raw: list[dict[str, object]]) -> list[Note]:
    notes = sorted(
        [Note(float(item["start_seconds"]), float(item["end_seconds"]), int(item["midi"]),
              max(1, min(127, round(math.sqrt(float(item["amplitude"])) * 127)))) for item in raw],
        key=lambda note: (note.start, note.midi),
    )
    merged = []
    for note in notes:
        if merged and note.midi == merged[-1].midi and note.start - merged[-1].end <= 0.07:
            old = merged[-1]
            merged[-1] = Note(old.start, max(old.end, note.end), old.midi, max(old.velocity, note.velocity))
        else:
            merged.append(note)
    return merged


def clean_melody(raw: list[dict[str, object]], tonic: int, mode: str, duration: float) -> list[Note]:
    notes = [note for note in merge_raw_notes(raw) if note.start < duration and note.end - note.start >= 0.09]
    scale = ({0, 2, 3, 5, 7, 8, 10} if mode == "Minor" else {0, 2, 4, 5, 7, 9, 11})
    scale = {(tonic + interval) % 12 for interval in scale}
    groups: list[list[Note]] = []
    for note in notes:
        if groups and note.start - groups[-1][0].start <= 0.045:
            groups[-1].append(note)
        else:
            groups.append([note])

    line = []
    previous_midi: int | None = None
    for group in groups:
        in_key = [note for note in group if note.midi % 12 in scale]
        choices = in_key or group
        # Fundamental detections usually carry more amplitude than their octave harmonics.
        chosen = max(choices, key=lambda note: note.velocity + min(note.end - note.start, 0.8) * 18)
        candidates = [chosen.midi + shift for shift in (-24, -12, 0, 12, 24) if 52 <= chosen.midi + shift <= 72]
        if previous_midi is not None and candidates:
            midi = min(
                candidates,
                key=lambda value: abs(value - previous_midi) + 0.8 * abs(value - 60),
            )
        else:
            midi = min(candidates or [chosen.midi], key=lambda value: abs(value - 60))
        chosen = Note(chosen.start, chosen.end, midi, chosen.velocity)
        if line and chosen.start < line[-1].end - 0.035:
            old = line[-1]
            if chosen.midi == old.midi:
                line[-1] = Note(old.start, max(old.end, chosen.end), old.midi, max(old.velocity, chosen.velocity))
                continue
            line[-1] = Note(old.start, max(old.start + 0.08, chosen.start), old.midi, old.velocity)
        line.append(chosen)
        previous_midi = midi

    cleaned = []
    for index, note in enumerate(line):
        if note.midi % 12 in scale:
            cleaned.append(note)
            continue
        next_note = line[index + 1] if index + 1 < len(line) else None
        resolves = next_note is not None and abs(next_note.midi - note.midi) == 1 and next_note.start - note.end < 0.18
        if note.end - note.start <= 0.24 and resolves:
            cleaned.append(note)
    merged = []
    for note in cleaned:
        if merged and note.midi == merged[-1].midi and note.start - merged[-1].end <= 0.09:
            old = merged[-1]
            merged[-1] = Note(old.start, max(old.end, note.end), old.midi, max(old.velocity, note.velocity))
        elif merged and note.start - merged[-1].start < 0.13 and note.end - note.start < 0.18 and note.velocity <= merged[-1].velocity:
            continue
        else:
            merged.append(note)
    return merged


def clean_bass(raw_notes: list[transcribe.RawNote], chords: list[Chord], duration: float) -> list[Note]:
    by_pitch: dict[int, list[Note]] = {}
    for raw in sorted(raw_notes, key=lambda item: (item.midi, item.start_seconds)):
        note = Note(
            raw.start_seconds,
            raw.end_seconds,
            raw.midi,
            max(1, min(127, round(math.sqrt(raw.amplitude) * 120))),
        )
        items = by_pitch.setdefault(raw.midi, [])
        if items and note.start - items[-1].end <= 0.13:
            old = items[-1]
            items[-1] = Note(old.start, max(old.end, note.end), old.midi, max(old.velocity, note.velocity))
        else:
            items.append(note)

    notes = []
    merged_raw = sorted(itertools.chain.from_iterable(by_pitch.values()), key=lambda item: item.start)
    for raw in merged_raw:
        if raw.start >= duration or raw.end - raw.start < 0.16 or raw.velocity < 68:
            continue
        chord = chords[min(len(chords) - 1, int(raw.start / chords[0].duration))]
        allowed = {(chord.root + interval) % 12 for interval in CHORD_INTERVALS[chord.quality][:3]}
        if raw.midi % 12 not in allowed:
            continue
        candidates = [raw.midi + shift for shift in (-24, -12, 0, 12, 24) if 30 <= raw.midi + shift <= 50]
        midi = min(candidates or [raw.midi], key=lambda value: abs(value - (36 + chord.root % 12)))
        note = Note(raw.start, min(raw.end, duration), midi, raw.velocity)
        if notes and note.start - notes[-1].start < 0.14:
            if note.velocity > notes[-1].velocity:
                notes[-1] = note
            continue
        notes.append(note)
    for chord in chords:
        if not any(abs(note.start - chord.start) < 0.28 for note in notes):
            root = 36 + chord.root
            while root > 47:
                root -= 12
            notes.append(Note(chord.start, chord.start + min(1.15, chord.duration), root, 102))
    return sorted(notes, key=lambda note: note.start)


def extract_drums(audio: np.ndarray, duration: float, bpm: float) -> list[DrumHit]:
    hop = 128
    envelope = librosa.onset.onset_strength(y=audio, sr=RATE, hop_length=hop)
    frames = librosa.onset.onset_detect(onset_envelope=envelope, sr=RATE, hop_length=hop, backtrack=True)
    strengths = np.array(
        [float(np.max(envelope[frame : min(len(envelope), frame + 10)])) for frame in frames],
        dtype=np.float32,
    )
    scale = float(np.percentile(strengths, 90)) if len(strengths) else 1.0
    hits_by_slot: dict[tuple[str, int], tuple[float, DrumHit]] = {}
    step_seconds = 60.0 / bpm / 4.0
    for frame, strength in zip(frames, strengths):
        start = float(librosa.frames_to_time(frame, sr=RATE, hop_length=hop))
        if start >= duration:
            continue
        sample = round(start * RATE)
        window = audio[sample : sample + round(0.12 * RATE)]
        if len(window) < 256:
            continue
        spectrum = np.abs(np.fft.rfft(window * np.hanning(len(window)))) ** 2
        frequencies = np.fft.rfftfreq(len(window), 1.0 / RATE)
        total = float(spectrum.sum()) + 1e-12
        low = float(spectrum[frequencies < 180].sum()) / total
        high = float(spectrum[frequencies > 3500].sum()) / total
        kind = "kick" if low > 0.43 else "hat" if high > 0.24 else "snare"
        velocity = max(40, min(118, round(48 + 65 * float(strength) / max(scale, 1e-9))))
        slot = round(start / step_seconds)
        snapped = slot * step_seconds
        timing = snapped if abs(snapped - start) <= 0.065 else start
        hit = DrumHit(timing, kind, velocity)
        key = kind, slot
        if key not in hits_by_slot or strength > hits_by_slot[key][0]:
            hits_by_slot[key] = (strength, hit)
    ordered = sorted((item[1] for item in hits_by_slot.values()), key=lambda hit: hit.start)
    deduped = []
    minimum_gap = {"kick": 0.16, "snare": 0.11, "hat": 0.075}
    for hit in ordered:
        previous = next((item for item in reversed(deduped) if item.kind == hit.kind), None)
        if previous is not None and hit.start - previous.start < minimum_gap[hit.kind]:
            continue
        deduped.append(hit)
    return deduped


def add_pitched(output: np.ndarray, note: Note, catalog: roundtrip.PackedCatalog, root_kind: int, gain: float, variant: int = 0) -> None:
    selected = catalog.pitched_sample(root_kind, note.midi, variant)
    if selected is None:
        return
    sample, root, sample_gain = selected
    ratio = 2.0 ** ((note.midi - root) / 12.0)
    start = max(0, round(note.start * RATE))
    available = len(sample) / catalog.sample_rate / max(ratio, 0.01)
    length = min(len(output) - start, round(min(available, note.end - note.start + 0.16) * RATE))
    if length <= 0:
        return
    positions = np.arange(length) * catalog.sample_rate * ratio / RATE
    voice = np.interp(positions, np.arange(len(sample)), sample).astype(np.float32)
    release = max(1, round(min(0.1, (note.end - note.start) / 3) * RATE))
    level = sample_gain * (note.velocity / 127.0) ** 1.5 * gain
    output[start : start + length] += voice * roundtrip.envelope(length, RATE, release) * level


def add_drum(output: np.ndarray, hit: DrumHit, catalog: roundtrip.PackedCatalog) -> None:
    kind_index = {"kick": 0, "snare": 1, "hat": 2}[hit.kind]
    selectors = {"kick": 3, "snare": 7, "hat": 5}
    selected = catalog.one_shot(kind_index, selectors[hit.kind])
    if selected is None:
        return
    sample, sample_gain = selected
    start = max(0, round(hit.start * RATE))
    length = min(len(sample), len(output) - start)
    level = sample_gain * (hit.velocity / 127.0) ** 1.4 * {"kick": 0.72, "snare": 0.56, "hat": 0.34}[hit.kind]
    output[start : start + length] += sample[:length] * level


def pan(audio: np.ndarray, position: float) -> np.ndarray:
    angle = (position + 1.0) * math.pi / 4.0
    return np.column_stack((audio * math.cos(angle), audio * math.sin(angle)))


def render(
    duration: float,
    chords: list[Chord],
    melody: list[Note],
    bass: list[Note],
    drums: list[DrumHit],
    catalog: roundtrip.PackedCatalog,
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    frames = round(duration * RATE)
    lanes = {name: np.zeros(frames, dtype=np.float32) for name in ("kick", "snare", "hat", "bass", "keys", "lead")}
    for hit in drums:
        add_drum(lanes[hit.kind], hit, catalog)
    for note in bass:
        add_pitched(lanes["bass"], note, catalog, 0, 0.62, 0)
    for chord in chords:
        for index, midi in enumerate(chord.voicing):
            add_pitched(lanes["keys"], Note(chord.start + 0.018, chord.start + min(2.3, chord.duration - 0.08), midi, 76 - index * 3), catalog, 2, 0.16, 0)
        # A quiet syncopated upper response keeps sustained chords from feeling blocky.
        add_pitched(lanes["keys"], Note(chord.start + 2.5, chord.start + 3.05, chord.voicing[-1], 52), catalog, 2, 0.10, 0)
    for note in melody:
        add_pitched(lanes["lead"], note, catalog, 1, 0.42, 0)

    tonal = lanes["bass"] + lanes["keys"] + lanes["lead"]
    kick_onsets = [hit.start for hit in drums if hit.kind == "kick"]
    duck = np.ones(frames, dtype=np.float32)
    for onset in kick_onsets:
        start = round(onset * RATE)
        length = min(frames - start, round(0.22 * RATE))
        if length > 0:
            time = np.arange(length) / RATE
            duck[start : start + length] *= 1.0 - 0.32 * np.exp(-time / 0.075)
    lanes["bass"] *= duck
    lanes["keys"] *= duck
    lanes["lead"] *= duck
    lanes["keys"] = sosfilt(butter(2, 5_600, btype="low", fs=RATE, output="sos"), lanes["keys"]).astype(np.float32)
    lanes["lead"] = sosfilt(butter(2, 6_400, btype="low", fs=RATE, output="sos"), lanes["lead"]).astype(np.float32)

    # The packed gains preserve source headroom, not mix balance. Establish a
    # restrained lo-fi hierarchy before the final bus: rhythm and bass anchor,
    # chords form a bed, and the lead remains a foreground accent.
    lanes["kick"] *= 1.15
    lanes["snare"] *= 2.2
    lanes["hat"] *= 5.5
    lanes["bass"] *= 2.8
    lanes["keys"] *= 10.0
    lanes["lead"] *= 0.9

    mix = pan(lanes["kick"], 0.0) + pan(lanes["snare"], -0.05) + pan(lanes["hat"], 0.22)
    delay = round(0.013 * RATE)
    delayed_keys = np.pad(lanes["keys"][:-delay], (delay, 0))
    mix += pan(lanes["bass"], 0.0)
    mix += pan(lanes["keys"] * 0.72, -0.38) + pan(delayed_keys * 0.58, 0.38)
    mix += pan(lanes["lead"], 0.16)
    rng = np.random.default_rng(0x10F1)
    noise = rng.normal(0.0, 1.0, frames).astype(np.float32)
    noise = sosfilt(butter(2, (180, 7_500), btype="band", fs=RATE, output="sos"), noise).astype(np.float32)
    mix += pan(noise * 0.0012, 0.0)
    mix = np.tanh(mix * 2.2)
    peak = float(np.max(np.abs(mix)))
    if peak > 0:
        mix *= 0.88 / peak
    return mix.astype(np.float32), lanes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--bars", type=int, default=8)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    source = json.loads((args.run / "source.json").read_text())
    bpm = float(source["bpm"])
    beat_seconds = 60.0 / bpm
    duration = args.bars * 4 * beat_seconds
    output = args.output or args.run / "full-reconstruction"
    output.mkdir(parents=True, exist_ok=True)

    guitar = mono(args.run / "stems/guitar.wav")
    other = mono(args.run / "stems/other.wav")
    piano = mono(args.run / "stems/piano.wav")
    bass_audio = mono(args.run / "stems/bass.wav")
    drums_audio = mono(args.run / "stems/drums.wav")
    detected_tonic, detected_mode, key_candidates = detect_key(guitar + other + piano + bass_audio * 0.35)
    declared_tonic = PITCH_CLASSES[str(source["key"])]
    # Generated metadata is a useful prior, but only retain it when audio analysis
    # places it among the plausible keys.
    plausible = {(int(item["tonic"]), str(item["mode"])) for item in key_candidates[:3]}
    tonic, mode = ((declared_tonic, str(source["mode"]))
                   if (declared_tonic, str(source["mode"])) in plausible
                   else (detected_tonic, detected_mode))
    chords = voice_chords(detect_chords(guitar + other + piano, bass_audio, tonic, mode, args.bars, beat_seconds))

    melody_report = json.loads((args.run / "melody-sequences.json").read_text())
    melody = clean_melody(melody_report["raw_notes"], tonic, mode, duration)
    bass_cache = args.run / "bass-transcription.json"
    if bass_cache.exists():
        raw_bass = [transcribe.RawNote(**item) for item in json.loads(bass_cache.read_text())["raw_notes"]]
    else:
        print("Transcribing bass...", file=sys.stderr)
        raw_bass, _midi = transcribe.predict_notes(
            args.run / "stems/bass.wav", bpm,
            onset_threshold=0.42, frame_threshold=0.25, minimum_note_length_ms=90,
            minimum_frequency=36.7, maximum_frequency=261.7, melodia_trick=True,
        )
        bass_cache.write_text(json.dumps({"raw_notes": [asdict(note) for note in raw_bass]}, indent=2) + "\n")
    bass = clean_bass(raw_bass, chords, duration)
    drums = extract_drums(drums_audio, duration, bpm)
    catalog = roundtrip.PackedCatalog(ROOT / "assets/content/catalog.pack")
    mix, lanes = render(duration, chords, melody, bass, drums, catalog)
    sf.write(output / "full-symbolic.wav", mix, RATE, subtype="PCM_16")
    original = roundtrip.load_audio(args.run / "mix.wav", RATE)[: len(mix)]
    sf.write(output / "original-trimmed.wav", original, RATE, subtype="PCM_16")
    roundtrip.write_ab(output / "original-vs-symbolic.wav", [original, mix], RATE)
    for name, lane in lanes.items():
        sf.write(output / f"stem-{name}.wav", lane, RATE, subtype="PCM_16")

    report = {
        "schema_version": 1,
        "source_id": source["id"],
        "contains_source_track_audio": False,
        "render_material": "compact events, short catalog.pack one-shots, and procedural noise",
        "duration_seconds": duration,
        "bpm": bpm,
        "declared_key": f"{source['key']} {source['mode']}",
        "detected_key": f"{PC_NAMES[detected_tonic]} {detected_mode}",
        "selected_key": f"{PC_NAMES[tonic]} {mode}",
        "key_candidates": key_candidates,
        "chords": [asdict(chord) | {"name": chord.name} for chord in chords],
        "event_counts": {
            "drums": len(drums), "bass": len(bass), "harmony_notes": sum(len(chord.voicing) + 1 for chord in chords), "melody": len(melody)
        },
        "melody": [asdict(note) for note in melody],
        "bass": [asdict(note) for note in bass],
        "drums": [asdict(hit) for hit in drums],
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"selected_key": report["selected_key"], "chords": [chord.name for chord in chords], "event_counts": report["event_counts"]}, indent=2))


if __name__ == "__main__":
    main()
