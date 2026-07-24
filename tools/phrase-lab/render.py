#!/usr/bin/env python3
"""Render a captured symbolic performance back to audio.

This is the "symbolic" half of the A/B gallery: given the notes and drum hits
the miner transcribed from a generation (absolute time, absolute pitch), it
synthesizes a pleasant sampled-ish rendering so the captured performance can be
heard next to the original ACE-generated audio. Timbre here is a simple additive
synth — the point is to demonstrate *what was captured symbolically*, aligned to
the source, not to reproduce the lo-fi mix.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import soundfile as sf

SR = 32_000


@dataclass
class ToneNote:
    start_s: float
    end_s: float
    midi: int
    amp: float


def _midi_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _env(n: int, attack_s: float, decay_s: float, sustain: float = 0.0) -> np.ndarray:
    t = np.arange(n) / SR
    atk = int(attack_s * SR)
    env = np.ones(n, dtype=np.float32)
    if atk > 0:
        env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
    # exponential decay toward a floor, so notes ring and fade like a plucked key
    env[atk:] = (sustain + (1.0 - sustain) * np.exp(-(t[atk:] - t[atk if atk < n else n - 1]) / max(decay_s, 1e-3))).astype(np.float32)
    return env


def _tonal_voice(note: ToneNote, lane: str) -> np.ndarray:
    dur = max(0.08, min(note.end_s - note.start_s, 2.2))
    n = int(dur * SR)
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    t = np.arange(n) / SR
    f = _midi_hz(note.midi)
    if lane == "bass":
        wave = np.sin(2 * np.pi * f * t) + 0.35 * np.sin(2 * np.pi * 2 * f * t)
        env = _env(n, 0.006, 0.5)
    elif lane == "keys":
        wave = (
            np.sin(2 * np.pi * f * t)
            + 0.5 * np.sin(2 * np.pi * 2 * f * t)
            + 0.22 * np.sin(2 * np.pi * 3 * f * t)
        )
        env = _env(n, 0.008, 0.9, sustain=0.12)
    else:  # melody
        vib = 1.0 + 0.004 * np.sin(2 * np.pi * 5.0 * t)
        wave = np.sin(2 * np.pi * f * t * vib) + 0.3 * np.sin(2 * np.pi * 2 * f * t)
        env = _env(n, 0.006, 0.6)
    return (wave * env * note.amp).astype(np.float32)


def _kick(amp: float) -> np.ndarray:
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    f = 150.0 * np.exp(-t / 0.03) + 48.0
    phase = 2 * np.pi * np.cumsum(f) / SR
    env = np.exp(-t / 0.10)
    return (np.sin(phase) * env * amp).astype(np.float32)


def _snare(amp: float) -> np.ndarray:
    n = int(0.14 * SR)
    t = np.arange(n) / SR
    noise = np.random.default_rng(0).standard_normal(n)  # fixed rng: deterministic
    body = np.sin(2 * np.pi * 185.0 * t)
    env = np.exp(-t / 0.07)
    return ((0.7 * noise + 0.3 * body) * env * amp).astype(np.float32)


def _hat(amp: float, seed: int) -> np.ndarray:
    n = int(0.05 * SR)
    t = np.arange(n) / SR
    noise = np.random.default_rng(seed).standard_normal(n)
    # crude high-pass: difference emphasises highs
    hp = np.diff(noise, prepend=0.0)
    env = np.exp(-t / 0.02)
    return (hp * env * amp * 0.5).astype(np.float32)


def _one_pole_lowpass(x: np.ndarray, cutoff_hz: float) -> np.ndarray:
    a = math.exp(-2 * math.pi * cutoff_hz / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a) * x[i] + a * acc
        y[i] = acc
    return y


def _add(buf: np.ndarray, seg: np.ndarray, start_s: float, gain: float) -> None:
    if not len(seg):
        return
    a = int(start_s * SR)
    if a < 0:
        seg = seg[-a:]
        a = 0
    b = min(len(buf), a + len(seg))
    if b > a:
        buf[a:b] += seg[: b - a] * gain


def render_performance(tonal: dict[str, list[ToneNote]], drums: list[tuple[float, str, float]],
                       duration_s: float) -> np.ndarray:
    n = int(max(1.0, duration_s) * SR) + SR // 2
    buf = np.zeros(n, dtype=np.float32)

    lane_gain = {"bass": 0.9, "keys": 0.62, "melody": 0.6}
    for lane, notes in tonal.items():
        for note in notes:
            _add(buf, _tonal_voice(note, lane), note.start_s, lane_gain.get(lane, 0.6))

    for i, (onset_s, voice, amp) in enumerate(drums):
        a = float(np.clip(amp, 0.05, 1.0))
        if voice == "kick":
            _add(buf, _kick(a), onset_s, 0.95)
        elif voice == "snare":
            _add(buf, _snare(a), onset_s, 0.6)
        else:
            _add(buf, _hat(a, i % 97 + 1), onset_s, 0.4)

    # Gentle lo-fi glue: soft saturation + a warm lowpass, then normalize.
    buf = np.tanh(buf * 1.4)
    buf = _one_pole_lowpass(buf, 7500.0).astype(np.float32)
    peak = float(np.max(np.abs(buf))) or 1.0
    return (buf / peak * 0.9).astype(np.float32)


def write_wav(path, audio: np.ndarray) -> None:
    sf.write(str(path), audio, SR)
