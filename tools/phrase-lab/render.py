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


@dataclass
class SampleVoice:
    """A root-tagged one-shot cut from the generation's own stem.

    root_midi is FRACTIONAL — the sample's true pitch including its detune in
    cents, so repitching lands exactly on target instead of inheriting up to
    a quarter-tone of rounding error."""

    root_midi: float
    audio: np.ndarray  # mono float32
    sr: int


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


def _sampled_voice(note: ToneNote, bank: list[SampleVoice], lane: str, gain: float) -> np.ndarray:
    """Play the note through the nearest-root one-shot from the source itself."""
    voice = min(bank, key=lambda v: abs(v.root_midi - note.midi))
    rate = 2.0 ** ((note.midi - voice.root_midi) / 12.0) * (voice.sr / SR)
    rate = max(0.4, min(2.5, rate))
    tail = 0.30 if lane == "keys" else 0.20
    dur = max(0.10, min(note.end_s - note.start_s, 2.5)) + tail
    n_out = min(int(dur * SR), max(1, int(len(voice.audio) / rate)))
    idx = np.arange(n_out, dtype=np.float64) * rate
    seg = np.interp(idx, np.arange(len(voice.audio)), voice.audio).astype(np.float32)
    return _fade(seg * gain, 0.002, min(0.10, tail))


def _pluck(note: ToneNote, gain: float) -> np.ndarray:
    """Karplus-Strong plucked string — reads instantly as guitar."""
    f = _midi_hz(note.midi)
    period = max(2, int(SR / f))
    dur = max(0.15, min(note.end_s - note.start_s + 0.25, 1.8))
    n = int(dur * SR)
    rng = np.random.default_rng(note.midi * 131 + 7)
    burst = rng.uniform(-1.0, 1.0, period).astype(np.float32)
    burst = np.convolve(burst, [0.5, 0.5], mode="same").astype(np.float32)  # soften pick
    out = np.zeros(n, dtype=np.float32)
    out[:period] = burst
    damp = 0.994
    for start in range(period, n, period):
        prev = out[start - period:start]
        cur = (0.5 * (prev + np.roll(prev, 1)) * damp).astype(np.float32)
        take = min(period, n - start)
        out[start:start + take] = cur[:take]
    return _fade(out * gain, 0.002, 0.06)


def _tonal_voice(note: ToneNote, lane: str, gain: float, patch: str = "") -> np.ndarray:
    dur = max(0.10, min(note.end_s - note.start_s, 2.5))
    # let tails ring slightly past the notated end so releases feel natural
    tail = 0.28 if lane == "keys" else 0.18
    n = int((dur + tail) * SR)
    t = np.arange(n, dtype=np.float32) / SR
    f = _midi_hz(note.midi)

    fundamental = np.sin(2 * np.pi * f * t)
    if lane == "bass":
        wave = fundamental + 0.18 * np.sin(2 * np.pi * 2 * f * t + 0.7)
        decay = np.exp(-t / (dur * 0.9 + 0.25)).astype(np.float32)
        fade_in = 0.010
    elif lane == "keys":
        if patch == "wurli":
            # reedier: odd partials with a little bark that fades quickly
            wave = (
                fundamental
                + 0.34 * np.sin(2 * np.pi * 3 * f * t + 0.9)
                + 0.12 * np.sin(2 * np.pi * 5 * f * t + 1.7)
            )
            bright = np.exp(-t / 0.22).astype(np.float32)
        elif patch == "felt":
            # muffled hammer: strong second partial, everything dies fast
            d = 1.0022
            wave = fundamental + 0.26 * np.sin(2 * np.pi * 2 * f / d * t + 1.1)
            bright = np.exp(-t / 0.18).astype(np.float32)
        else:  # rhodes: tine bell at 4f with tremolo shimmer
            wave = (
                fundamental
                + 0.22 * np.sin(2 * np.pi * 2 * f * t + 1.1)
                + 0.17 * np.sin(2 * np.pi * 4 * f * t + 0.4)
            )
            wave = wave * (1.0 + 0.05 * np.sin(2 * np.pi * 4.8 * t))
            bright = np.exp(-t / 0.30).astype(np.float32)
        wave = fundamental + bright * (wave - fundamental)
        decay = np.exp(-t / (dur * 0.8 + 0.45)).astype(np.float32)
        fade_in = 0.012
    else:  # melody lead
        vib = 1.0 + 0.0035 * np.sin(2 * np.pi * 4.6 * t + 0.5)
        wave = np.sin(2 * np.pi * f * t * vib) + 0.20 * np.sin(2 * np.pi * 2 * f * t)
        decay = np.exp(-t / (dur * 0.85 + 0.30)).astype(np.float32)
        fade_in = 0.010

    seg = (wave * decay * gain).astype(np.float32)
    return _fade(seg, fade_in, min(0.10, tail))


def patch_for(lane: str, palette: str) -> str:
    """Choose a fallback synth patch from the generation's requested palette."""
    p = palette.lower()
    if lane == "melody":
        return "pluck" if ("guitar" in p or "nylon" in p) else "lead"
    if lane == "keys":
        if "wurlitzer" in p:
            return "wurli"
        if "piano" in p:
            return "felt"
        return "rhodes"
    return ""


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
                       duration_s: float,
                       banks: dict[str, list[SampleVoice]] | None = None,
                       drum_bank: dict[str, list[np.ndarray]] | None = None,
                       drum_sr: int = SR,
                       palette: str = "",
                       glue: bool = True) -> np.ndarray:
    """Render the capture. When per-generation sample banks are provided the
    notes play through the source's own instruments; synth patches (chosen
    from the requested palette) are only the fallback."""
    n = int(max(1.0, duration_s) * SR) + SR
    buf = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(7)  # fixed: deterministic renders
    banks = banks or {}
    drum_bank = drum_bank or {}

    lane_gain = {"bass": 0.85, "keys": 0.55, "melody": 0.52}
    for lane, notes in tonal.items():
        if not notes:
            continue
        bank = banks.get(lane) or []
        patch = patch_for(lane, palette)
        amp_ref = max(note.amp for note in notes)
        for note in notes:
            if note.end_s - note.start_s < MIN_RENDER_NOTE_S:
                continue  # transcription glitter
            if note.amp < amp_ref * MIN_RENDER_AMP_RATIO:
                continue
            gain = _vel_gain(note.amp, amp_ref)
            if bank:
                seg = _sampled_voice(note, bank, lane, gain)
            elif lane == "melody" and patch == "pluck":
                seg = _pluck(note, gain)
            else:
                seg = _tonal_voice(note, lane, gain, patch)
            _add(buf, seg, note.start_s, lane_gain.get(lane, 0.5))

    if drums:
        amp_ref = max(amp for _s, _v, amp in drums)
        counters: dict[str, int] = {}
        sr_ratio = drum_sr / SR
        for onset_s, voice, amp in drums:
            gain = _vel_gain(amp, amp_ref)
            shots = drum_bank.get(voice) or []
            if shots:
                i = counters.get(voice, 0)
                counters[voice] = i + 1
                shot = shots[i % len(shots)]
                if abs(sr_ratio - 1.0) > 1e-6:  # resample the one-shot to SR
                    idx = np.arange(int(len(shot) / sr_ratio)) * sr_ratio
                    shot = np.interp(idx, np.arange(len(shot)), shot).astype(np.float32)
                seg = _fade(shot * gain, 0.001, 0.02)
                level = {"kick": 0.9, "snare": 0.55, "hat": 0.3}[voice]
                _add(buf, seg, onset_s, level)
            elif voice == "kick":
                _add(buf, _kick(gain), onset_s, 0.9)
            elif voice == "snare":
                _add(buf, _snare(gain, rng), onset_s, 0.5)
            else:
                _add(buf, _hat(gain, rng), onset_s, 0.22)

    if glue:
        # Lo-fi glue: soft slapback, gentle saturation, and a warm top shelf.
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
