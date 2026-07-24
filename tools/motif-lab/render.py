"""Desktop rendering and restrained lo-fi bus processing for motif experiments."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from arrange import Vibe


DEFAULT_SYNTH = Path.home() / ".cache/lofi-tools/fluidsynth/root/usr/bin/fluidsynth"
DEFAULT_LIBS = Path.home() / ".cache/lofi-tools/fluidsynth/root/usr/lib/x86_64-linux-gnu"
DEFAULT_SOUNDFONT = Path.home() / ".cache/lofi-tools/soundfonts/GeneralUser-GS.sf2"


def _synthesize(midi_path: Path, raw: Path) -> None:
    synth = Path(os.environ.get("LOFI_FLUIDSYNTH", str(DEFAULT_SYNTH)))
    soundfont = Path(os.environ.get("LOFI_SOUNDFONT", str(DEFAULT_SOUNDFONT)))
    if not synth.exists() or not soundfont.exists():
        raise FileNotFoundError("FluidSynth or GeneralUser GS is missing; see tools/motif-lab/README.md")
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = f"{DEFAULT_LIBS}:{env.get('LD_LIBRARY_PATH', '')}"
    subprocess.run(
        [str(synth), "-ni", "-R", "0", "-C", "0", "-g", "0.55", str(soundfont), str(midi_path), "-F", str(raw), "-r", "44100"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def render_neutral(midi_path: Path, output: Path) -> None:
    raw = output.with_suffix(".raw.wav")
    _synthesize(midi_path, raw)
    audio, rate = sf.read(raw, always_2d=True, dtype="float32")
    raw.unlink()
    peak = float(np.max(np.abs(audio)))
    if peak:
        audio *= 0.82 / peak
    sf.write(output, audio, rate, subtype="PCM_16")


def render(midi_path: Path, output: Path, vibe: Vibe, seed: int) -> None:
    raw = output.with_suffix(".raw.wav")
    _synthesize(midi_path, raw)
    audio, rate = sf.read(raw, always_2d=True, dtype="float32")
    raw.unlink()
    audio = sosfilt(butter(2, 35, btype="high", fs=rate, output="sos"), audio, axis=0)
    audio = sosfilt(butter(2, vibe.lowpass_hz, btype="low", fs=rate, output="sos"), audio, axis=0)

    frames = len(audio)
    time = np.arange(frames, dtype=np.float64) / rate
    source = np.arange(frames) + vibe.wow * np.sin(2 * np.pi * 0.23 * time)
    source += vibe.wow * 0.28 * np.sin(2 * np.pi * 0.61 * time + 0.7)
    for channel in range(audio.shape[1]):
        audio[:, channel] = np.interp(source, np.arange(frames), audio[:, channel], left=0, right=0)

    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, 1.0, frames).astype(np.float32)
    noise = sosfilt(butter(1, (180, 7600), btype="band", fs=rate, output="sos"), noise)
    audio += noise[:, None] * vibe.noise
    audio = np.tanh(audio * vibe.drive)
    peak = float(np.max(np.abs(audio)))
    if peak:
        audio *= 0.88 / peak
    sf.write(output, audio, rate, subtype="PCM_16")
