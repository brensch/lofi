#!/usr/bin/env python3
"""Render a captured symbolic performance back to audio.

This is the "symbolic" half of the A/B gallery: given the notes and drum hits
the miner transcribed from a generation (absolute time, absolute pitch), it
synthesizes a soft, lo-fi-flavoured rendering so the captured performance can
be heard next to the original ACE-generated audio. The timbre is deliberately
simple — the point is to audition *what was captured symbolically* — but every
voice is click-free, percussion is band-limited, and dynamics follow the
captured amplitudes, so the render is pleasant rather than harsh.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import signal as sig

SR = 32_000

# Notes shorter than this are almost always transcription glitter; keep them in
# the mined corpus (the gates there decide) but skip them in the listen render.
MIN_RENDER_NOTE_S = 0.07
# Ignore notes quieter than this fraction of the lane's loudest note.
MIN_RENDER_AMP_RATIO = 0.10


@dataclass
class ToneNote:
    start_s: float
    end_s: float
    midi: int
    amp: float


def _midi_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _fade(seg: np.ndarray, in_s: float, out_s: float) -> np.ndarray:
    """Raised-cosine fade on both ends — no voice may start or stop abruptly."""
    n = len(seg)
    if not n:
        return seg
    fi = min(n // 2, max(8, int(in_s * SR)))
    fo = min(n // 2, max(32, int(out_s * SR)))
    win_in = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fi, dtype=np.float32))
    win_out = 0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, fo, dtype=np.float32))
    seg = seg.copy()
    seg[:fi] *= win_in
    seg[-fo:] *= win_out
    return seg


def _vel_gain(amp: float, amp_ref: float) -> float:
    """Perceptual dynamics: keep the captured contour, tame the top end."""
    ratio = max(0.0, min(1.0, amp / max(amp_ref, 1e-9)))
    return 0.25 + 0.75 * ratio**1.6


def _tonal_voice(note: ToneNote, lane: str, gain: float) -> np.ndarray:
    dur = max(0.10, min(note.end_s - note.start_s, 2.5))
    # let tails ring slightly past the notated end so releases feel natural
    tail = 0.28 if lane == "keys" else 0.18
    n = int((dur + tail) * SR)
    t = np.arange(n, dtype=np.float32) / SR
    f = _midi_hz(note.midi)

    if lane == "bass":
        wave = np.sin(2 * np.pi * f * t) + 0.18 * np.sin(2 * np.pi * 2 * f * t + 0.7)
        decay = np.exp(-t / (dur * 0.9 + 0.25)).astype(np.float32)
        fade_in = 0.010
    elif lane == "keys":
        # softly detuned partials with steep rolloff — felt-piano-ish, not organ
        d = 1.0015
        wave = (
            np.sin(2 * np.pi * f * t)
            + 0.30 * np.sin(2 * np.pi * 2 * f / d * t + 1.1)
            + 0.09 * np.sin(2 * np.pi * 3 * f * d * t + 2.3)
        )
        # upper partials die faster than the fundamental (body without brightness)
        bright = np.exp(-t / 0.35).astype(np.float32)
        wave = np.sin(2 * np.pi * f * t) + bright * (wave - np.sin(2 * np.pi * f * t))
        decay = np.exp(-t / (dur * 0.8 + 0.45)).astype(np.float32)
        fade_in = 0.012
    else:  # melody
        vib = 1.0 + 0.0035 * np.sin(2 * np.pi * 4.6 * t + 0.5)
        wave = np.sin(2 * np.pi * f * t * vib) + 0.20 * np.sin(2 * np.pi * 2 * f * t)
        decay = np.exp(-t / (dur * 0.85 + 0.30)).astype(np.float32)
        fade_in = 0.010

    seg = (wave * decay * gain).astype(np.float32)
    return _fade(seg, fade_in, min(0.10, tail))


def _kick(gain: float) -> np.ndarray:
    n = int(0.22 * SR)
    t = np.arange(n, dtype=np.float32) / SR
    f = 130.0 * np.exp(-t / 0.035) + 46.0
    phase = 2 * np.pi * np.cumsum(f) / SR
    env = np.exp(-t / 0.11)
    seg = (np.sin(phase) * env * gain).astype(np.float32)
    return _fade(seg, 0.0015, 0.05)


def _snare(gain: float, rng: np.random.Generator) -> np.ndarray:
    n = int(0.16 * SR)
    t = np.arange(n, dtype=np.float32) / SR
    noise = rng.standard_normal(n).astype(np.float32)
    # band-limit the noise: brushes, not a sandblaster
    b, a = sig.butter(2, [700 / (SR / 2), 4200 / (SR / 2)], btype="band")
    noise = sig.lfilter(b, a, noise).astype(np.float32)
    body = np.sin(2 * np.pi * 178.0 * t) * np.exp(-t / 0.045)
    env = np.exp(-t / 0.065)
    seg = ((0.75 * noise * env + 0.35 * body) * gain).astype(np.float32)
    return _fade(seg, 0.001, 0.04)


def _hat(gain: float, rng: np.random.Generator) -> np.ndarray:
    n = int(0.06 * SR)
    t = np.arange(n, dtype=np.float32) / SR
    noise = rng.standard_normal(n).astype(np.float32)
    b, a = sig.butter(2, 6500 / (SR / 2), btype="high")
    noise = sig.lfilter(b, a, noise).astype(np.float32)
    env = np.exp(-t / 0.022)
    seg = (noise * env * gain).astype(np.float32)
    return _fade(seg, 0.0008, 0.02)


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
    n = int(max(1.0, duration_s) * SR) + SR
    buf = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(7)  # fixed: deterministic renders

    lane_gain = {"bass": 0.85, "keys": 0.55, "melody": 0.52}
    for lane, notes in tonal.items():
        if not notes:
            continue
        amp_ref = max(note.amp for note in notes)
        for note in notes:
            if note.end_s - note.start_s < MIN_RENDER_NOTE_S:
                continue  # transcription glitter
            if note.amp < amp_ref * MIN_RENDER_AMP_RATIO:
                continue
            gain = _vel_gain(note.amp, amp_ref)
            _add(buf, _tonal_voice(note, lane, gain), note.start_s, lane_gain.get(lane, 0.5))

    if drums:
        amp_ref = max(amp for _s, _v, amp in drums)
        for onset_s, voice, amp in drums:
            gain = _vel_gain(amp, amp_ref)
            if voice == "kick":
                _add(buf, _kick(gain), onset_s, 0.9)
            elif voice == "snare":
                _add(buf, _snare(gain, rng), onset_s, 0.5)
            else:
                _add(buf, _hat(gain, rng), onset_s, 0.22)

    # Lo-fi glue: a soft slapback, gentle saturation, and a warm top-end shelf.
    delay = int(0.085 * SR)
    buf[delay:] += 0.14 * buf[: n - delay]
    buf = np.tanh(buf * 1.05).astype(np.float32)
    b, a = sig.butter(2, 6800 / (SR / 2), btype="low")
    buf = sig.lfilter(b, a, buf).astype(np.float32)

    peak = float(np.max(np.abs(buf))) or 1.0
    return (buf / peak * 0.85).astype(np.float32)


def write_wav(path, audio: np.ndarray) -> None:
    import soundfile as sf

    sf.write(str(path), audio, SR)
