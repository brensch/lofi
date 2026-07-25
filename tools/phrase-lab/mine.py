#!/usr/bin/env python3
"""Mine symbolic performance phrases from generated lo-fi audio.

Implements the loop described in tools/content-forge/PHRASE_MINING_BRIEF.md:

    generate (ACE, known chord chart) -> demucs 6-stem -> per-lane transcribe
    -> conform to grid -> quantize to 16th grid (keep offset_us groove)
    -> transpose tonic -> pitch-class 0 -> gate against the chart
    -> append one JSON phrase per line to assets/phrases/mined.jsonl

The chord chart, key, mode, tempo, and seed are chosen here and recorded in the
metadata, so canonicalization always knows the ground-truth harmony each bar was
played over. Transcription errors are survivable because we mine for *patterns*
and the ingest gates reject anything that disagrees with the chart.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
FORGE_DIR = ROOT / "tools" / "content-forge"
sys.path.insert(0, str(FORGE_DIR))

# Reuse the proven ACE / Demucs / Basic-Pitch / grid code from content-forge.
import forge as forge_mod  # noqa: E402
from harvest import (  # noqa: E402
    TARGET_RATE,
    align_one_shot,
    classify_drum,
    dbfs_rms,
    estimate_root,
    fade_one_shot,
    load_mono,
)
from transcribe import predict_notes  # noqa: E402

import render as render_mod  # noqa: E402  (tools/phrase-lab/render.py)
import fidelity as fidelity_mod  # noqa: E402  (tools/phrase-lab/fidelity.py)

# ---------------------------------------------------------------------------
# Musical vocabulary (matches the runtime `music::score` engine).
# ---------------------------------------------------------------------------

# Keep the newest N passages in the A/B listening gallery (page + disk bound).
MAX_GALLERY = 150

TICKS_PER_BEAT = 96
TICKS_PER_BAR = TICKS_PER_BEAT * 4  # 384
STEPS_PER_BAR = 16
TICKS_PER_STEP = TICKS_PER_BAR // STEPS_PER_BAR  # 24

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

# Scale pitch-classes relative to the tonic.
SCALES: dict[str, tuple[int, ...]] = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "aeolian": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}

# Chord tones per quality, relative to the chord root pitch-class.
CHORD_TONES: dict[str, tuple[int, ...]] = {
    "min9": (0, 3, 7, 10, 2),
    "min7": (0, 3, 7, 10),
    "maj7": (0, 4, 7, 11),
    "maj9": (0, 4, 7, 11, 2),
    "dom9": (0, 4, 7, 10, 2),
    "half_dim": (0, 3, 6, 10),
}

# Human-readable chord suffix for the ACE prompt.
QUALITY_SUFFIX = {
    "min9": "m9",
    "min7": "m7",
    "maj7": "maj7",
    "maj9": "maj9",
    "dom9": "9",
    "half_dim": "m7b5",
}

# Chart templates: (root_pc relative to tonic, quality) per bar. Roots and
# qualities are drawn from the runtime vocabulary; charts are 2 or 4 bars and
# repeat across the generation.
CHART_TEMPLATES: dict[str, tuple[tuple[tuple[int, str], ...], ...]] = {
    "dorian": (
        ((0, "min9"), (5, "dom9")),
        ((0, "min9"), (2, "min7"), (5, "dom9"), (0, "min9")),
        ((0, "min9"), (10, "maj7"), (5, "dom9"), (0, "min9")),
    ),
    "aeolian": (
        ((0, "min9"), (8, "maj7"), (3, "maj9"), (10, "dom9")),
        ((0, "min9"), (5, "min9"), (0, "min9"), (7, "dom9")),
    ),
    "major": (
        ((0, "maj9"), (5, "maj7"), (9, "min7"), (7, "dom9")),
        ((0, "maj9"), (9, "min7"), (2, "min7"), (7, "dom9")),
    ),
    "harmonic_minor": (
        ((0, "min9"), (5, "min7"), (8, "maj7"), (7, "dom9")),
    ),
}

PALETTES = (
    "sparse warm Rhodes comping, round fingered electric bass, dry boom-bap drums, one quiet guitar melody",
    "soft felt piano stabs, subby upright bass, brushed hip-hop drums, sparse muted guitar answer",
    "mellow Wurlitzer chords, woody fingered bass, dusty acoustic kit, one tender nylon-guitar line",
)
MOODS = ("late-night", "rainy", "wistful", "sleepy", "tender")


@dataclass
class Chart:
    tonic_pc: int
    key_mode: str
    tempo_bpm: int
    slots: tuple[tuple[int, str], ...]  # (root_pc relative to tonic, quality)
    seed: int
    mood: str
    palette: str

    def chord_for_bar(self, bar: int) -> tuple[int, str]:
        return self.slots[bar % len(self.slots)]

    def prompt(self) -> str:
        names = []
        for rel, quality in self.slots:
            root = NOTE_NAMES[(self.tonic_pc + rel) % 12]
            names.append(f"{root}{QUALITY_SUFFIX[quality]}")
        chart_text = " - ".join(names)
        key_name = NOTE_NAMES[self.tonic_pc]
        mode_word = {
            "major": "Major",
            "aeolian": "Minor",
            "dorian": "Dorian",
            "harmonic_minor": "Harmonic Minor",
        }[self.key_mode]
        return (
            f"Instrumental {self.mood} lo-fi hip-hop at {self.tempo_bpm} BPM in "
            f"{key_name} {mode_word}, 4/4. Exact repeating chord loop: {chart_text}. "
            f"{self.palette}. Keep every lane sparse and distinct with clear rests. "
            "Bass simple on the roots with occasional passing tones. Keys comp softly, "
            "two to four notes. One memorable short guitar melody with long rests. "
            "Keep each instrument spectrally separate, dry, centered, easy to isolate "
            "into stems. Repeat phrases exactly. No voice, speech, vocal chops, singing, "
            "rapping, bright synths, or orchestral sounds."
        )

    def id(self) -> str:
        return f"chart-{int(time.time())}-{self.seed:08x}"


# ---------------------------------------------------------------------------
# Note representation after transcription and quantization.
# ---------------------------------------------------------------------------


@dataclass
class Event:
    tick: int  # 0..383 within a bar (16th quantized)
    midi: int  # transposed frame, tonic pc == 0; drums use 0
    vel: int  # 1..127
    dur_ticks: int
    offset_us: int  # micro-timing vs the quantized grid


@dataclass
class LaneNote:
    """A transcribed note in absolute source time, absolute MIDI pitch."""

    start_s: float
    end_s: float
    midi: int
    amplitude: float


# ---------------------------------------------------------------------------
# Chart generation.
# ---------------------------------------------------------------------------


def choose_chart(rng: random.Random) -> Chart:
    key_mode = rng.choice(tuple(CHART_TEMPLATES))
    slots = rng.choice(CHART_TEMPLATES[key_mode])
    return Chart(
        tonic_pc=rng.randrange(12),
        key_mode=key_mode,
        tempo_bpm=rng.choice((72, 74, 76, 78, 80, 82, 84)),
        slots=slots,
        seed=rng.randrange(1, 2**31),
        mood=rng.choice(MOODS),
        palette=rng.choice(PALETTES),
    )


# ---------------------------------------------------------------------------
# ACE generation (reuses forge's HTTP helpers).
# ---------------------------------------------------------------------------


def generate(chart: Chart, url: str, run: Path, bars: int) -> None:
    duration = bars * 4 * 60.0 / chart.tempo_bpm
    key_name = NOTE_NAMES[chart.tonic_pc]
    mode_word = {
        "major": "Major",
        "aeolian": "Minor",
        "dorian": "Dorian",
        "harmonic_minor": "Minor",
    }[chart.key_mode]
    payload = {
        "prompt": chart.prompt(),
        "lyrics": "[Instrumental Intro]\n[Theme]\n[Theme Repeat]\n[Breakdown]\n[Theme Return]\n[Outro]",
        "thinking": True,
        "use_format": False,
        "use_cot_caption": False,
        "use_cot_language": False,
        "use_cot_metas": False,
        "bpm": chart.tempo_bpm,
        "key_scale": f"{key_name} {mode_word}",
        "time_signature": "4",
        "audio_duration": duration,
        "audio_format": "wav",
        "inference_steps": 8,
        "use_random_seed": False,
        "seed": chart.seed,
        "batch_size": 1,
    }
    released = forge_mod.request_json(f"{url}/release_task", payload)
    task_id = released["data"]["task_id"] if isinstance(released["data"], dict) else released["data"]
    deadline = time.time() + 600
    while time.time() < deadline:
        queried = forge_mod.request_json(f"{url}/query_result", {"task_id_list": [task_id]})
        task = queried["data"][0]
        if task["status"] == 2:
            raise RuntimeError(f"generation failed: {task}")
        if task["status"] == 1:
            result = json.loads(task["result"])[0]
            audio_url = result["file"]
            if audio_url.startswith("/"):
                audio_url = url + audio_url
            with urllib.request.urlopen(audio_url, timeout=120) as response:
                (run / "mix.wav").write_bytes(response.read())
            return
        time.sleep(1.0)
    raise TimeoutError(f"generation task {task_id} timed out")


def separate(run: Path, analysis_python: Path) -> None:
    forge_mod.separate(run, analysis_python)


# ---------------------------------------------------------------------------
# Per-lane transcription.
# ---------------------------------------------------------------------------


def pyin_bass_notes(audio: np.ndarray) -> list[LaneNote]:
    """Monophonic bass note segmentation via pYIN f0 tracking.

    Pitch tracking alone merges repeated same-pitch notes (the most common
    bass pattern there is) into one long note, cratering onset recall. So the
    pitch segments are additionally split at detected re-attacks.
    """
    import librosa

    if len(audio) < 4096:
        return []
    hop = 256
    fmin = float(librosa.note_to_hz("C1"))
    fmax = float(librosa.note_to_hz("C4"))
    f0, voiced, prob = librosa.pyin(
        audio, fmin=fmin, fmax=fmax, sr=TARGET_RATE, frame_length=2048, hop_length=hop
    )
    times = librosa.frames_to_time(np.arange(len(f0)), sr=TARGET_RATE, hop_length=hop)
    segments: list[tuple[int, float, float]] = []  # (midi, start_s, end_s)
    active_midi: int | None = None
    start_s = 0.0
    for i in range(len(f0)):
        good = bool(voiced[i]) and np.isfinite(f0[i]) and prob[i] >= 0.5
        midi = int(round(librosa.hz_to_midi(f0[i]))) if good else None
        if active_midi is None:
            if midi is not None:
                active_midi, start_s = midi, float(times[i])
        else:
            if midi is None or abs(midi - active_midi) >= 1:
                segments.append((active_midi, start_s, float(times[i])))
                active_midi = midi
                start_s = float(times[i]) if midi is not None else start_s
    if active_midi is not None:
        segments.append((active_midi, start_s, float(times[-1])))

    # Split sustained same-pitch segments at re-attacks so repeated notes
    # (root-root-root-root...) come out as separate events.
    onsets = librosa.onset.onset_detect(
        y=audio, sr=TARGET_RATE, hop_length=hop, backtrack=True, units="time"
    )
    notes: list[LaneNote] = []
    for midi, seg_start, seg_end in segments:
        cuts = [seg_start] + [
            float(t) for t in onsets if seg_start + 0.06 < t < seg_end - 0.05
        ] + [seg_end]
        for a, b in zip(cuts, cuts[1:]):
            _emit_bass(notes, audio, midi, a, b)
    return notes


def _emit_bass(notes: list[LaneNote], audio: np.ndarray, midi: int, start_s: float, end_s: float) -> None:
    if end_s - start_s < 0.08:  # drop sub-80 ms flickers
        return
    a, b = int(start_s * TARGET_RATE), int(end_s * TARGET_RATE)
    seg = audio[a:b]
    amp = float(np.sqrt(np.mean(seg * seg) + 1e-12)) if len(seg) else 0.0
    notes.append(LaneNote(start_s, end_s, midi, amp))


_BYTEDANCE = None


def bytedance_keys_notes(path: Path) -> list[LaneNote]:
    """High-resolution piano transcription (Kong et al.) — far more accurate
    than Basic Pitch on piano-like material; the brief's actual recommendation."""
    global _BYTEDANCE
    from piano_transcription_inference import PianoTranscription, load_audio, sample_rate

    if _BYTEDANCE is None:
        try:
            _BYTEDANCE = PianoTranscription(device="cuda")
        except Exception:  # VRAM contention with ACE — CPU is fine at this size
            _BYTEDANCE = PianoTranscription(device="cpu")
    audio, _ = load_audio(str(path), sr=sample_rate, mono=True)
    result = _BYTEDANCE.transcribe(audio, None)
    return [
        LaneNote(
            float(ev["onset_time"]), float(ev["offset_time"]),
            int(ev["midi_note"]), float(ev["velocity"]) / 127.0,
        )
        for ev in result["est_note_events"]
        if ev["offset_time"] > ev["onset_time"] and 21 <= ev["midi_note"] <= 108
    ]


def basic_pitch_notes(path: Path, bpm: float, *, monophonic: bool, max_freq: float | None,
                      onset_threshold: float = 0.5,
                      minimum_note_length_ms: float = 90.0) -> list[LaneNote]:
    raw, _ = predict_notes(
        path,
        bpm,
        onset_threshold=onset_threshold,
        frame_threshold=0.3,
        minimum_note_length_ms=minimum_note_length_ms,
        maximum_frequency=max_freq,
        melodia_trick=True,
    )
    notes = [LaneNote(n.start_seconds, n.end_seconds, n.midi, n.amplitude) for n in raw]
    if monophonic:
        notes = _collapse_monophonic(notes)
    return notes


def _collapse_monophonic(notes: list[LaneNote]) -> list[LaneNote]:
    """Keep the loudest note where onsets overlap; enforce one voice at a time."""
    notes = sorted(notes, key=lambda n: (n.start_s, -n.amplitude))
    kept: list[LaneNote] = []
    last_end = -1.0
    for note in notes:
        if note.start_s < last_end - 0.03:
            continue  # overlaps a held note; skip (loudest already kept)
        kept.append(note)
        last_end = note.end_s
    return kept


def drum_hits(audio: np.ndarray) -> list[tuple[float, str, float]]:
    """Return (onset_s, voice, amplitude) for each detected drum onset."""
    import librosa

    envelope = librosa.onset.onset_strength(y=audio, sr=TARGET_RATE, hop_length=256)
    onsets = librosa.onset.onset_detect(
        onset_envelope=envelope, sr=TARGET_RATE, hop_length=256, backtrack=True, units="samples"
    )
    hits: list[tuple[float, str, float]] = []
    for onset in onsets:
        onset = int(onset)
        probe = audio[onset : onset + int(TARGET_RATE * 0.09)]
        if len(probe) < 128:
            continue
        voice = classify_drum(probe)
        amp = float(np.max(np.abs(probe)))
        hits.append((onset / TARGET_RATE, voice, amp))
    return hits


# ---------------------------------------------------------------------------
# Canonicalization: quantize, transpose, slice into phrases.
# ---------------------------------------------------------------------------


def quantize_event(start_s: float, end_s: float, bar_start_s: float, tick_seconds: float,
                   midi: int, tonic_pc: int, amplitude: float, amp_ref: float) -> Event:
    local = start_s - bar_start_s
    raw_tick = local / tick_seconds
    step = int(round(raw_tick / TICKS_PER_STEP))
    step = max(0, min(STEPS_PER_BAR - 1, step))
    tick = step * TICKS_PER_STEP
    offset_us = int(round((raw_tick - tick) * tick_seconds * 1e6))
    half_step_us = int((TICKS_PER_STEP / 2) * tick_seconds * 1e6)
    offset_us = max(-half_step_us, min(half_step_us, offset_us))
    dur_ticks = max(1, int(round((end_s - start_s) / tick_seconds)))
    dur_ticks = min(dur_ticks, TICKS_PER_BAR * 2)
    vel = int(round(math.sqrt(max(0.0, min(1.0, amplitude / max(amp_ref, 1e-6)))) * 110)) + 8
    vel = max(1, min(127, vel))
    transposed = midi - tonic_pc  # tonic pitch-class -> 0
    return Event(tick=tick, midi=transposed, vel=vel, dur_ticks=dur_ticks, offset_us=offset_us)


def window_rms(audio: np.ndarray, start_s: float, end_s: float) -> float:
    a = max(0, int(start_s * TARGET_RATE))
    b = int(end_s * TARGET_RATE)
    seg = audio[a:b]
    if not len(seg):
        return 0.0
    return float(np.sqrt(np.mean(seg * seg) + 1e-12))


def energy_norm(rms: float) -> float:
    db = 20.0 * math.log10(max(rms, 1e-9))
    return float(np.clip((db + 60.0) / 48.0, 0.0, 1.0))


# ---------------------------------------------------------------------------
# Gates.
# ---------------------------------------------------------------------------


def scale_pcs(key_mode: str) -> set[int]:
    return set(SCALES[key_mode])


def chord_pcs(chord: tuple[int, str]) -> set[int]:
    root, quality = chord
    return {(root + t) % 12 for t in CHORD_TONES[quality]}


def snap_midi(midi: int, allowed: set[int]) -> int:
    """Nudge a pitch to the nearest allowed pitch-class (the brief's 'snap')."""
    if midi % 12 in allowed:
        return midi
    for delta in (1, -1, 2, -2):
        if (midi + delta) % 12 in allowed:
            return midi + delta
    return midi


def gate_phrase(lane: str, events: list[Event], key_mode: str,
                chords: list[tuple[int, str]], bars: int) -> str | None:
    """Return a rejection reason, or None if the phrase passes."""
    if not events:
        return "empty"
    scale = scale_pcs(key_mode)
    allowed = set(scale)
    for chord in chords:
        allowed |= chord_pcs(chord)
    if lane in ("keys", "bass", "melody"):
        for ev in events:
            if ev.midi % 12 not in allowed:
                return "out_of_chart"

    if lane == "keys":
        pcs = {ev.midi % 12 for ev in events}
        per_bar = _events_per_bar(events, bars)
        if not (2 <= len(pcs) <= 7):
            return "keys_pitch_count"
        # A chord is one strike with several pitches: count onset positions.
        if any(len({e.tick for e in bar_ev}) > 6 for bar_ev in per_bar):
            return "keys_too_many_strikes"
        if all(len(bar_ev) == 0 for bar_ev in per_bar):
            return "keys_silent"
    elif lane == "bass":
        if any(ev.midi > 52 for ev in events):
            return "bass_register"
        # The earliest note of the phrase should land on a chord tone (root,
        # third, or fifth) — basslines rarely start exactly on tick 0.
        earliest = min(events, key=lambda e: e.tick)
        root = chords[0][0]
        chord_root_fifth_third = {root % 12, (root + 7) % 12, (root + 3) % 12, (root + 4) % 12}
        if earliest.tick > TICKS_PER_BEAT:
            return "bass_late_entry"
        if earliest.midi % 12 not in chord_root_fifth_third:
            return "bass_weak_downbeat"
    elif lane == "melody":
        if len(events) > 8 * bars:
            return "melody_too_dense"
        span_ticks = TICKS_PER_BAR * bars
        occupied = sum(min(ev.dur_ticks, TICKS_PER_BEAT) for ev in events)
        if occupied > span_ticks - TICKS_PER_BEAT * (bars // 2 or 1):
            return "melody_no_rest"
    elif lane == "snare":
        for ev in events:
            in_bar = ev.tick % TICKS_PER_BAR
            on_backbeat = min(abs(in_bar - TICKS_PER_BEAT), abs(in_bar - TICKS_PER_BEAT * 3)) <= TICKS_PER_STEP
            if not on_backbeat and ev.vel >= int(0.55 * 127):
                return "snare_off_backbeat"
    return None


def _events_per_bar(events: list[Event], bars: int) -> list[list[Event]]:
    out: list[list[Event]] = [[] for _ in range(bars)]
    for ev in events:
        out[min(bars - 1, ev.tick // TICKS_PER_BAR)].append(ev)
    return out


def _monophonic(events: list[Event]) -> bool:
    ordered = sorted(events, key=lambda e: e.tick)
    for a, b in zip(ordered, ordered[1:]):
        if a.tick + a.dur_ticks > b.tick + TICKS_PER_STEP:  # overlap beyond a step of slop
            return False
    return True


# ---------------------------------------------------------------------------
# Phrase assembly and writing.
# ---------------------------------------------------------------------------


def phrase_dict(lane: str, bars: int, chart: Chart, start_bar: int,
                events: list[Event], energy: float, prompt_hash: str) -> dict:
    chord = chart.chord_for_bar(start_bar)
    next_chord = chart.chord_for_bar(start_bar + bars)
    body = {
        "lane": lane,
        "bars": bars,
        "chord": {"root_pc": chord[0], "quality": chord[1]},
        "next_chord": {"root_pc": next_chord[0], "quality": next_chord[1]},
        "key_mode": chart.key_mode,
        "tempo_bpm": chart.tempo_bpm,
        "energy": round(energy, 3),
        "events": [
            {"tick": e.tick, "midi": e.midi, "vel": e.vel, "dur_ticks": e.dur_ticks, "offset_us": e.offset_us}
            for e in sorted(events, key=lambda e: (e.tick, e.midi))
        ],
        "provenance": {"prompt_hash": prompt_hash, "seed": chart.seed, "model": "ace-step-1.5"},
    }
    content = json.dumps(
        {"lane": lane, "bars": bars, "chord": body["chord"], "events": body["events"]},
        sort_keys=True,
    )
    body_id = hashlib.sha1(content.encode()).hexdigest()
    return {"id": body_id, **body}


def dedupe_key(phrase: dict) -> tuple:
    onset_set = tuple(sorted(e["tick"] for e in phrase["events"]))
    pc_set = tuple(sorted({e["midi"] % 12 for e in phrase["events"]}))
    return (phrase["lane"], phrase["chord"]["quality"], onset_set, pc_set)


def load_seen(path: Path) -> set[tuple]:
    seen: set[tuple] = set()
    if not path.exists():
        return seen
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            seen.add(dedupe_key(json.loads(line)))
        except (json.JSONDecodeError, KeyError):
            continue
    return seen


# ---------------------------------------------------------------------------
# Mining a single generation.
# ---------------------------------------------------------------------------


def _fractional_root(window: np.ndarray, lane: str) -> tuple[float | None, float, float]:
    """Return (root as FLOAT midi, confidence, pitch spread in semitones).

    Rounding the root to the nearest semitone detunes every note played
    through the sample by the rounding error (up to 50 cents) — clearly
    audible as 'off key'. The fractional root lets the playback-rate math
    absorb the sample's true detune exactly.
    """
    import librosa

    duration = min(len(window), int(TARGET_RATE * 0.8))
    if duration < 2048:
        return None, 0.0, 99.0
    low = lane == "bass"
    fmin = float(librosa.note_to_hz("C1" if low else "C3"))
    fmax = float(librosa.note_to_hz("C4" if low else "C7"))
    f0, voiced, prob = librosa.pyin(
        window[:duration], fmin=fmin, fmax=fmax, sr=TARGET_RATE, frame_length=2048
    )
    valid = np.isfinite(f0) & voiced & (prob >= 0.55)
    if np.count_nonzero(valid) < 5:
        return None, 0.0, 99.0
    midis = librosa.hz_to_midi(f0[valid])
    q1, q3 = np.percentile(midis, (25, 75))
    return float(np.median(midis)), float(np.mean(prob[valid])), float(q3 - q1)


def extract_tonal_bank(audio: np.ndarray, lane: str) -> list[render_mod.SampleVoice]:
    """Cut root-tagged one-shots from the lane's own stem so the render can
    play the captured notes through the source's actual instrument."""
    import librosa

    kind = "bass_note" if lane == "bass" else "lead_note"
    window_s = 1.5 if lane == "bass" else 1.2
    min_conf = 0.62 if lane in ("bass", "melody") else 0.70
    onsets = librosa.onset.onset_detect(
        y=audio, sr=TARGET_RATE, hop_length=256, backtrack=True, units="samples"
    )
    # loudest onsets first — quiet ones are usually bleed or tails
    scored = []
    for onset in onsets:
        onset = max(0, int(onset) - int(TARGET_RATE * 0.008))
        probe = audio[onset:onset + int(TARGET_RATE * 0.2)]
        if len(probe) > 256:
            scored.append((float(np.max(np.abs(probe))), onset))
    scored.sort(reverse=True)

    best_by_root: dict[int, tuple[float, float, np.ndarray]] = {}
    for _peak, onset in scored[:12]:
        window = align_one_shot(audio[onset:onset + int(TARGET_RATE * window_s)], kind)
        root, conf, spread = _fractional_root(window, lane)
        if root is None or conf < min_conf:
            continue
        if spread > 0.35:  # >35 cents of wobble = bleed, chord, or heavy vibrato
            continue
        key = int(round(root))
        if key not in best_by_root or conf > best_by_root[key][0]:
            best_by_root[key] = (conf, root, fade_one_shot(window, kind))
    return [
        render_mod.SampleVoice(root_midi=root, audio=w, sr=TARGET_RATE)
        for _k, (_c, root, w) in sorted(best_by_root.items())
    ][:6]


def extract_drum_bank(audio: np.ndarray) -> dict[str, list[np.ndarray]]:
    """Cut the generation's own kick/snare/hat one-shots for the render."""
    import librosa

    durations = {"kick": 0.45, "snare": 0.4, "hat": 0.2}
    onsets = librosa.onset.onset_detect(
        y=audio, sr=TARGET_RATE, hop_length=256, backtrack=True, units="samples"
    )
    hits: dict[str, list[tuple[float, np.ndarray]]] = {"kick": [], "snare": [], "hat": []}
    for onset in onsets:
        onset = max(0, int(onset) - int(TARGET_RATE * 0.008))
        probe = audio[onset:onset + int(TARGET_RATE * 0.09)]
        if len(probe) < 128:
            continue
        voice = classify_drum(probe)
        window = audio[onset:onset + int(TARGET_RATE * durations[voice])]
        window = fade_one_shot(align_one_shot(window, voice), voice)
        if len(window) < int(TARGET_RATE * 0.03):
            continue
        hits[voice].append((float(np.max(np.abs(probe))), window))
    bank: dict[str, list[np.ndarray]] = {}
    for voice, shots in hits.items():
        shots.sort(key=lambda s: -s[0])
        if shots:
            bank[voice] = [w for _p, w in shots[:3]]
    return bank


def measure_beat_grid(audio: np.ndarray, bpm: int) -> tuple[float, float]:
    """Return (phase_s, measured_period_s) of the source's real beat.

    Unlike harvest.measure_source_grid, the phase is estimated against the
    MEASURED period (circular mean of beat times mod period), so the affine
    map (t - phase) * (nominal/measured) puts every beat exactly on the grid.
    """
    import librosa

    target_period = 60.0 / max(bpm, 1)
    envelope = librosa.onset.onset_strength(y=audio, sr=TARGET_RATE, hop_length=256)
    _, beat_frames = librosa.beat.beat_track(
        onset_envelope=envelope, sr=TARGET_RATE, hop_length=256,
        start_bpm=float(bpm), tightness=100,
    )
    beat_times = librosa.frames_to_time(beat_frames, sr=TARGET_RATE, hop_length=256)
    if len(beat_times) < 4:
        return 0.0, target_period
    intervals = np.diff(beat_times)
    multiples = np.maximum(1.0, np.round(intervals / target_period))
    period = float(np.median(intervals / multiples))
    z = np.mean(np.exp(2j * np.pi * beat_times / period))
    phase = float(np.angle(z)) / (2 * np.pi) * period % period
    return phase, period


def mine_run(run: Path, chart: Chart, out_path: Path, seen: set[tuple],
             counts: dict[str, int], rejections: dict[str, int],
             gallery_dir: Path | None = None, gen_index: int = 0) -> int:
    stems = run / "stems"
    drum_path = stems / "drums.wav"
    if not drum_path.exists():
        rejections["missing_drums"] = rejections.get("missing_drums", 0) + 1
        return 0

    lanes = ("bass", "keys", "melody", "kick", "snare", "hat")
    before = {k: counts.get(k, 0) for k in lanes}
    gallery_hits: list[tuple[float, str, float]] = []

    bpm = chart.tempo_bpm
    bar_seconds = 4 * 60.0 / bpm
    tick_seconds = bar_seconds / TICKS_PER_BAR

    # Measure the generation's real beat from the drum stem, then map every
    # transcribed event through ONE affine grid map. We never resample audio:
    # resampling detunes pitched stems and Basic Pitch reads the files anyway,
    # which previously left keys/melody drifting against the grid.
    phase_s, measured_period = measure_beat_grid(load_mono(drum_path), bpm)
    stretch = (60.0 / bpm) / max(measured_period, 1e-6)
    align_mode = "measured"
    if not 0.87 <= stretch <= 1.15:  # beat tracking failed; trust the request
        phase_s, stretch, align_mode = 0.0, 1.0, "nominal"

    def to_grid(t: float) -> float:
        """Source time -> grid time where bar N starts exactly at N*bar_seconds."""
        return (t - phase_s) * stretch

    def from_grid(t: float) -> float:
        return t / stretch + phase_s

    def prep(name: str) -> np.ndarray | None:
        path = stems / f"{name}.wav"
        if not path.exists():
            return None
        return load_mono(path)

    prompt_hash = hashlib.sha1(chart.prompt().encode()).hexdigest()[:16]
    written = 0

    # --- Tonal lanes ------------------------------------------------------
    # In lo-fi mixes the Rhodes/Wurlitzer often lands in Demucs's "other" stem
    # rather than "piano"; pick whichever carries the keys energy.
    keys_stem = "piano"
    piano_audio, other_audio = prep("piano"), prep("other")
    if other_audio is not None and (
        piano_audio is None or dbfs_rms(other_audio) > dbfs_rms(piano_audio)
    ):
        keys_stem = "other"
    tonal_specs = [
        ("bass", "bass", True),
        ("keys", keys_stem, False),
        ("melody", "guitar", True),
    ]
    lane_notes: dict[str, list[LaneNote]] = {}
    lane_audio: dict[str, np.ndarray] = {}
    for lane, stem_name, _mono in tonal_specs:
        audio = prep(stem_name)
        if audio is None or dbfs_rms(audio) < -46.0:
            continue
        lane_audio[lane] = audio
        try:
            if lane == "bass":
                notes = pyin_bass_notes(audio)
            elif lane == "keys":
                path = stems / f"{stem_name}.wav"
                try:
                    notes = bytedance_keys_notes(path)
                except Exception as error:
                    print(f"  bytedance fallback->basic_pitch: {error}", file=sys.stderr)
                    notes = basic_pitch_notes(path, bpm, monophonic=False, max_freq=None,
                                              onset_threshold=0.35,
                                              minimum_note_length_ms=70.0)
            else:  # melody
                path = stems / f"{stem_name}.wav"
                notes = basic_pitch_notes(path, bpm, monophonic=True, max_freq=None)
        except Exception as error:  # keep the batch alive
            rejections[f"transcribe_error:{lane}"] = rejections.get(f"transcribe_error:{lane}", 0) + 1
            print(f"  {lane} transcribe error: {error}", file=sys.stderr)
            continue
        # Map every note into grid time so all lanes share one beat reference.
        lane_notes[lane] = [
            LaneNote(to_grid(n.start_s), to_grid(n.end_s), n.midi, n.amplitude)
            for n in notes
            if to_grid(n.start_s) >= 0.0
        ]

    total_bars = 0
    if lane_notes:
        max_end = max((n.end_s for notes in lane_notes.values() for n in notes), default=0.0)
        total_bars = int(max_end // bar_seconds)

    for lane, notes in lane_notes.items():
        audio = lane_audio[lane]
        amp_ref = max((n.amplitude for n in notes), default=1e-6)
        for bars in (1, 2):
            for start_bar in range(0, max(0, total_bars - bars + 1)):
                bar_start_s = start_bar * bar_seconds
                bar_end_s = (start_bar + bars) * bar_seconds
                chords = [chart.chord_for_bar(start_bar + i) for i in range(bars)]
                scale = scale_pcs(chart.key_mode)
                events: list[Event] = []
                for n in notes:
                    if not (bar_start_s <= n.start_s < bar_end_s):
                        continue
                    # Quantize within the note's own bar, then offset the tick
                    # so it spans the whole phrase (0 .. bars*TICKS_PER_BAR).
                    bar_within = int((n.start_s - bar_start_s) // bar_seconds)
                    own_bar_start = bar_start_s + bar_within * bar_seconds
                    ev = quantize_event(
                        n.start_s, min(n.end_s, bar_end_s), own_bar_start, tick_seconds,
                        n.midi, chart.tonic_pc, n.amplitude, amp_ref,
                    )
                    ev.tick += bar_within * TICKS_PER_BAR
                    # Snap off-chart pitches to this bar's chord/scale rather
                    # than discarding the whole phrase for one bent note.
                    ev.midi = snap_midi(ev.midi, scale | chord_pcs(chords[bar_within]))
                    events.append(ev)
                if not events:
                    continue
                reason = gate_phrase(lane, events, chart.key_mode, chords, bars)
                if reason:
                    rejections[reason] = rejections.get(reason, 0) + 1
                    continue
                energy = energy_norm(np.mean([
                    window_rms(audio, from_grid((start_bar + i) * bar_seconds),
                               from_grid((start_bar + i + 1) * bar_seconds))
                    for i in range(bars)
                ]))
                phrase = phrase_dict(lane, bars, chart, start_bar, events, energy, prompt_hash)
                key = dedupe_key(phrase)
                if key in seen:
                    rejections["duplicate"] = rejections.get("duplicate", 0) + 1
                    continue
                seen.add(key)
                with out_path.open("a") as handle:
                    handle.write(json.dumps(phrase) + "\n")
                counts[lane] = counts.get(lane, 0) + 1
                written += 1

    # --- Drum lanes -------------------------------------------------------
    align_dev_ms = None
    drums = prep("drums")
    if drums is not None and dbfs_rms(drums) >= -46.0:
        hits = [(to_grid(s), v, a) for s, v, a in drum_hits(drums) if to_grid(s) >= 0.0]
        gallery_hits = hits
        # Alignment quality: how far grid-mapped drum onsets sit from the
        # nearest 16th. High values mean the beat measurement is untrustworthy.
        if hits:
            step_s = bar_seconds / 16.0
            devs = [abs(s - round(s / step_s) * step_s) for s, _v, _a in hits]
            align_dev_ms = round(1000.0 * float(np.mean(devs)), 1)
        max_end = max((h[0] for h in hits), default=0.0)
        drum_bars = int(max_end // bar_seconds)
        amp_ref = max((h[2] for h in hits), default=1e-6)
        by_voice: dict[str, list[tuple[float, str, float]]] = {"kick": [], "snare": [], "hat": []}
        for onset_s, voice, amp in hits:
            by_voice[voice].append((onset_s, voice, amp))
        for voice, voice_hits in by_voice.items():
            if not voice_hits:
                continue
            for bars in (1, 2):
                for start_bar in range(0, max(0, drum_bars - bars + 1)):
                    bar_start_s = start_bar * bar_seconds
                    bar_end_s = (start_bar + bars) * bar_seconds
                    events = []
                    for onset_s, _v, amp in voice_hits:
                        if not (bar_start_s <= onset_s < bar_end_s):
                            continue
                        raw_tick = (onset_s - bar_start_s) / tick_seconds
                        step = max(0, min(STEPS_PER_BAR * bars - 1, int(round(raw_tick / TICKS_PER_STEP))))
                        tick = step * TICKS_PER_STEP
                        offset_us = int(round((raw_tick - tick) * tick_seconds * 1e6))
                        offset_us = max(-60000, min(60000, offset_us))
                        vel = max(1, min(127, int(round((amp / max(amp_ref, 1e-6)) * 110)) + 8))
                        events.append(Event(tick=tick, midi=0, vel=vel, dur_ticks=TICKS_PER_STEP, offset_us=offset_us))
                    if not events:
                        continue
                    chords = [chart.chord_for_bar(start_bar + i) for i in range(bars)]
                    reason = gate_phrase(voice, events, chart.key_mode, chords, bars)
                    if reason:
                        rejections[reason] = rejections.get(reason, 0) + 1
                        continue
                    energy = energy_norm(np.mean([
                        window_rms(drums, from_grid((start_bar + i) * bar_seconds),
                                   from_grid((start_bar + i + 1) * bar_seconds))
                        for i in range(bars)
                    ]))
                    phrase = phrase_dict(voice, bars, chart, start_bar, events, energy, prompt_hash)
                    key = dedupe_key(phrase)
                    if key in seen:
                        rejections["duplicate"] = rejections.get("duplicate", 0) + 1
                        continue
                    seen.add(key)
                    with out_path.open("a") as handle:
                        handle.write(json.dumps(phrase) + "\n")
                    counts[voice] = counts.get(voice, 0) + 1
                    written += 1

    if gallery_dir is not None and written > 0:
        local_counts = {k: counts.get(k, 0) - before[k] for k in lanes}
        alignment = {
            "mode": align_mode,
            "phase_ms": round(phase_s * 1000.0, 1),
            "stretch": round(stretch, 5),
            "drum_dev_ms": align_dev_ms,
        }
        # Sample the generation's own instruments so the symbolic side keeps
        # its voice (Rhodes stays Rhodes, nylon stays nylon).
        banks: dict[str, list[render_mod.SampleVoice]] = {}
        for lane, lane_aud in lane_audio.items():
            try:
                banks[lane] = extract_tonal_bank(lane_aud, lane)
            except Exception:
                banks[lane] = []
        drum_bank: dict[str, list[np.ndarray]] = {}
        if drums is not None:
            try:
                drum_bank = extract_drum_bank(drums)
            except Exception:
                drum_bank = {}
        # The reward: solo-render each lane and score it against its own stem.
        fidelity: dict = {}
        try:
            mix = run / "mix.wav"
            dur = 0.0
            if mix.exists():
                import soundfile as _sf
                info = _sf.info(str(mix))
                dur = info.frames / info.samplerate
            fidelity = fidelity_mod.score_generation(
                lane_notes, lane_audio, gallery_hits, drums, TARGET_RATE,
                banks, drum_bank, dur or 30.0, from_grid,
            )
        except Exception as error:
            print(f"  fidelity error: {error}", file=sys.stderr)
        if fidelity:
            with (gallery_dir / "fidelity-log.jsonl").open("a") as handle:
                handle.write(json.dumps({"id": run.name, "index": gen_index,
                                         "fidelity": fidelity}) + "\n")
        try:
            _write_gallery_entry(gallery_dir, gen_index, chart, run, lane_notes,
                                 gallery_hits, local_counts, alignment,
                                 banks, drum_bank, fidelity)
        except Exception as error:  # never let the gallery break the mining loop
            print(f"  gallery render error: {error}", file=sys.stderr)

    return written


def _write_gallery_entry(gallery_dir: Path, gen_index: int, chart: Chart, run: Path,
                         lane_notes: dict[str, list[LaneNote]],
                         hits: list[tuple[float, str, float]],
                         local_counts: dict[str, int],
                         alignment: dict | None = None,
                         banks: dict[str, list[render_mod.SampleVoice]] | None = None,
                         drum_bank: dict[str, list[np.ndarray]] | None = None,
                         fidelity: dict | None = None) -> None:
    """Save original + rendered-symbolic audio and update the gallery manifest."""
    manifest_path = gallery_dir / "manifest.json"
    manifest = {"generations": []}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text())
        except json.JSONDecodeError:
            manifest = {"generations": []}
    # Monotonic display index that survives process/watchdog restarts.
    seq = int(manifest.get("total_generations", 0))
    entry_id = run.name  # unique: timestamp + seed
    entry = gallery_dir / entry_id
    entry.mkdir(parents=True, exist_ok=True)

    mix = run / "mix.wav"
    duration_s = 0.0
    if mix.exists():
        info = sf.info(str(mix))
        duration_s = info.frames / info.samplerate
        # transcode nothing; copy the original as-is so it plays untouched
        (entry / "original.wav").write_bytes(mix.read_bytes())

    # Notes and hits arrive in grid time. Lock the render to exact 16ths — the
    # smallest allowed unit — so the symbolic side never drifts off the beat.
    step_s = (4 * 60.0 / chart.tempo_bpm) / 16.0

    def q(t: float) -> float:
        return round(t / step_s) * step_s

    tonal = {
        lane: [
            render_mod.ToneNote(q(n.start_s), q(n.start_s) + max(0.08, n.end_s - n.start_s),
                                n.midi, n.amplitude)
            for n in notes
        ]
        for lane, notes in lane_notes.items()
    }
    q_hits = [(q(s), v, a) for s, v, a in hits]
    if duration_s <= 0.0:
        ends = [n.end_s for notes in tonal.values() for n in notes]
        ends += [h[0] for h in q_hits]
        duration_s = (max(ends) + 1.0) if ends else 4.0
    symbolic = render_mod.render_performance(
        tonal, q_hits, duration_s,
        banks=banks, drum_bank=drum_bank, drum_sr=TARGET_RATE,
        palette=chart.palette,
    )
    render_mod.write_wav(entry / "symbolic.wav", symbolic)

    voices = {
        lane: ({"mode": "sampled", "roots": [v.root_midi for v in bank]}
               if bank else
               {"mode": "synth", "patch": render_mod.patch_for(lane, chart.palette)})
        for lane, bank in (banks or {}).items()
    }
    voices["drums"] = {
        "mode": "sampled" if drum_bank else "synth",
        "shots": {k: len(v) for k, v in (drum_bank or {}).items()},
    }

    # Keep the captured events so the symbolic side can be re-rendered later
    # (stems are deleted after mining, so this is the only surviving record).
    (entry / "notes.json").write_text(json.dumps({
        "tonal": {
            lane: [
                {"start_s": round(n.start_s, 4), "end_s": round(n.end_s, 4),
                 "midi": n.midi, "amp": round(n.amplitude, 4)}
                for n in notes
            ]
            for lane, notes in lane_notes.items()
        },
        "drums": [
            {"onset_s": round(s, 4), "voice": v, "amp": round(a, 4)}
            for s, v, a in hits
        ],
        "duration_s": round(duration_s, 2),
        "timebase": "grid",  # times are beat-aligned; bar N starts at N*bar_seconds
        "alignment": alignment,
    }) + "\n")

    names = []
    for rel, quality in chart.slots:
        root = NOTE_NAMES[(chart.tonic_pc + rel) % 12]
        names.append(f"{root}{QUALITY_SUFFIX[quality]}")
    meta = {
        "id": entry_id,
        "key": NOTE_NAMES[chart.tonic_pc],
        "key_mode": chart.key_mode,
        "tempo_bpm": chart.tempo_bpm,
        "mood": chart.mood,
        "chart": " - ".join(names),
        "seed": chart.seed,
        "index": seq,
        "duration_s": round(duration_s, 1),
        "alignment": alignment,
        "voices": voices,
        "palette": chart.palette,
        "fidelity": fidelity or {},
        "phrases": local_counts,
        "phrase_total": sum(local_counts.values()),
        "original": f"{entry_id}/original.wav",
        "symbolic": f"{entry_id}/symbolic.wav",
    }
    (entry / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    manifest["generations"] = [g for g in manifest.get("generations", []) if g.get("id") != entry_id]
    manifest["generations"].append(meta)
    manifest["generations"].sort(key=lambda g: g["index"], reverse=True)

    # Keep the newest MAX_GALLERY passages so the page and disk stay bounded;
    # drop the audio of older ones.
    keep = manifest["generations"][:MAX_GALLERY]
    for dropped in manifest["generations"][MAX_GALLERY:]:
        old = gallery_dir / dropped["id"]
        if old.is_dir():
            for f in old.iterdir():
                try:
                    f.unlink()
                except OSError:
                    pass
            try:
                old.rmdir()
            except OSError:
                pass
    manifest["generations"] = keep
    manifest["updated_count"] = len(keep)
    manifest["total_generations"] = seq + 1
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Driver.
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "assets/phrases/mined.jsonl")
    parser.add_argument("--work", type=Path, default=ROOT / "target/phrase-lab/runs")
    parser.add_argument("--gallery", type=Path, default=ROOT / "target/phrase-lab/gallery",
                        help="dir for A/B listening entries (original.wav + symbolic.wav + manifest)")
    parser.add_argument("--count", type=int, default=1, help="generations to run (ignored with --forever)")
    parser.add_argument("--forever", action="store_true")
    parser.add_argument("--bars", type=int, default=12)
    parser.add_argument("--random-seed", type=int)
    parser.add_argument("--ace-url", default="http://127.0.0.1:8001")
    parser.add_argument("--ace-path", type=Path, default=forge_mod.DEFAULT_ACE)
    parser.add_argument("--analysis-python", type=Path, default=forge_mod.DEFAULT_ANALYSIS_PYTHON)
    parser.add_argument("--start-server", action="store_true")
    parser.add_argument("--mine-only", type=Path, help="skip generation; mine an existing run dir with source.json")
    parser.add_argument("--keep-audio", action="store_true",
                        help="keep run WAVs after mining (for building bench fixtures)")
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)
    args.gallery.mkdir(parents=True, exist_ok=True)
    seen = load_seen(args.output)
    counts: dict[str, int] = {}
    rejections: dict[str, int] = {}

    if args.mine_only:
        source = json.loads((args.mine_only / "source.json").read_text())
        chart = _chart_from_source(source)
        written = mine_run(args.mine_only, chart, args.output, seen, counts, rejections,
                           gallery_dir=args.gallery, gen_index=0)
        print(f"mine-only: wrote {written} phrases; counts={counts}; rejections={rejections}")
        return

    process = None
    if not forge_mod.server_ready(args.ace_url):
        if not args.start_server:
            raise RuntimeError("ACE-Step API is unavailable; pass --start-server")
        process = forge_mod.start_server(args.ace_path, args.ace_url)

    rng = random.Random(args.random_seed)
    generated = 0
    start_time = time.time()
    try:
        while args.forever or generated < args.count:
            chart = choose_chart(rng)
            run = args.work / chart.id()
            run.mkdir(parents=True, exist_ok=True)
            (run / "source.json").write_text(json.dumps(_source_from_chart(chart), indent=2) + "\n")
            try:
                generate(chart, args.ace_url, run, args.bars)
                separate(run, args.analysis_python)
                written = mine_run(run, chart, args.output, seen, counts, rejections,
                                   gallery_dir=args.gallery, gen_index=generated)
                generated += 1
                elapsed = time.time() - start_time
                print(
                    f"[gen {generated}] {chart.key_mode} {NOTE_NAMES[chart.tonic_pc]} "
                    f"{chart.tempo_bpm}bpm -> +{written} phrases | totals={counts} | "
                    f"{elapsed/60:.1f} min elapsed",
                    flush=True,
                )
            except Exception as error:
                print(f"[gen fail] {chart.id()}: {error}", file=sys.stderr, flush=True)
                time.sleep(2.0)
                continue
            finally:
                # keep disk bounded overnight: drop the heavy audio once mined
                if not args.keep_audio:
                    for wav in run.rglob("*.wav"):
                        try:
                            wav.unlink()
                        except OSError:
                            pass
    finally:
        _write_summary(args.output.parent / "mine-summary.json", counts, rejections, generated)
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()


def _source_from_chart(chart: Chart) -> dict:
    return {
        "id": chart.id(),
        "tonic_pc": chart.tonic_pc,
        "key_mode": chart.key_mode,
        "tempo_bpm": chart.tempo_bpm,
        "slots": [list(s) for s in chart.slots],
        "seed": chart.seed,
        "mood": chart.mood,
        "palette": chart.palette,
        "prompt": chart.prompt(),
    }


def _chart_from_source(source: dict) -> Chart:
    return Chart(
        tonic_pc=source["tonic_pc"],
        key_mode=source["key_mode"],
        tempo_bpm=source["tempo_bpm"],
        slots=tuple((s[0], s[1]) for s in source["slots"]),
        seed=source["seed"],
        mood=source.get("mood", ""),
        palette=source.get("palette", ""),
    )


def _write_summary(path: Path, counts: dict, rejections: dict, generated: int) -> None:
    path.write_text(json.dumps({
        "generations": generated,
        "phrase_counts": counts,
        "rejections": rejections,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
