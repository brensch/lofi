#!/usr/bin/env python3
"""Render compact note sequences and compare them with their generated source."""

from __future__ import annotations

import argparse
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf


TARGET_RATE = 22_050


@dataclass(frozen=True)
class RenderNote:
    start: float
    end: float
    midi: int
    velocity: int


def notes_from_report(report: dict[str, object]) -> list[RenderNote]:
    bpm = float(report["bpm"])
    beat_seconds = 60.0 / bpm
    notes = []
    for sequence in report["sequences"]:
        bars = int(sequence["bars"])
        phrase_start = int(sequence["phrase"]) * bars * 4 * beat_seconds
        for event in sequence["events"]:
            start = phrase_start + (
                float(event["step"]) / 4.0 + float(event["offset_ticks"]) / 96.0
            ) * beat_seconds
            duration = float(event["duration_ticks"]) / 96.0 * beat_seconds
            notes.append(
                RenderNote(
                    max(0.0, start),
                    max(0.0, start) + max(duration, 0.01),
                    int(event["source_midi"]),
                    int(event["velocity"]),
                )
            )
    return sorted(notes, key=lambda note: (note.start, note.midi))


def load_audio(path: Path, rate: int = TARGET_RATE) -> np.ndarray:
    audio, source_rate = sf.read(path, always_2d=True, dtype="float32")
    if source_rate != rate:
        audio = librosa.resample(audio.T, orig_sr=source_rate, target_sr=rate).T
    return np.asarray(audio, dtype=np.float32)


def fit_length(audio: np.ndarray, frames: int) -> np.ndarray:
    if len(audio) >= frames:
        return audio[:frames]
    return np.pad(audio, ((0, frames - len(audio)), (0, 0)))


def envelope(length: int, rate: int, release_frames: int) -> np.ndarray:
    result = np.ones(length, dtype=np.float32)
    attack = min(length, max(1, int(rate * 0.008)))
    result[:attack] = np.linspace(0.0, 1.0, attack, dtype=np.float32)
    release = min(length, release_frames)
    if release:
        result[-release:] *= np.linspace(1.0, 0.0, release, dtype=np.float32)
    return result


def synthesize_neutral(notes: list[RenderNote], duration: float, rate: int) -> np.ndarray:
    """A stable offline timbre used to judge notes independently of the sample pack."""
    output = np.zeros(max(1, math.ceil(duration * rate)), dtype=np.float32)
    for note in notes:
        start = max(0, round(note.start * rate))
        length = min(len(output) - start, max(1, round((note.end - note.start + 0.18) * rate)))
        if length <= 0:
            continue
        time = np.arange(length, dtype=np.float32) / rate
        frequency = 440.0 * 2.0 ** ((note.midi - 69) / 12.0)
        # A fixed electric-piano-like tone makes A/B tests listenable without
        # allowing renderer timbre changes to influence transcription tuning.
        tone = (
            np.sin(2.0 * np.pi * frequency * time)
            + 0.28 * np.sin(4.0 * np.pi * frequency * time + 0.15)
            + 0.08 * np.sin(6.0 * np.pi * frequency * time + 0.4)
        )
        decay = np.exp(-time * 1.8)
        release = max(1, round(0.12 * rate))
        gain = (note.velocity / 127.0) ** 1.4 * 0.16
        output[start : start + length] += tone * decay * envelope(length, rate, release) * gain
    return np.tanh(output).astype(np.float32)


class PackedCatalog:
    """Minimal workstation reader for the same mu-law pack used by firmware."""

    HEADER_SIZE = 16
    KIND_COUNT = 11
    ROOT_VARIANTS = 8
    RECORD_SIZE = 28

    def __init__(self, path: Path):
        self.data = path.read_bytes()
        if self.data[:4] != b"LFPK" or self.data[4] != 2:
            raise ValueError(f"unsupported sample pack: {path}")
        self.sample_rate = struct.unpack_from("<I", self.data, 8)[0]
        self.record_count = struct.unpack_from("<H", self.data, 6)[0]
        self.records_offset = self.HEADER_SIZE + self.KIND_COUNT * 4 + 3 * 128 * 8 * 2
        self.cache: dict[int, tuple[np.ndarray, int, float]] = {}

    def pitched_sample(
        self, root_kind: int, midi: int, variant: int = 0
    ) -> tuple[np.ndarray, int, float] | None:
        target = max(0, min(127, midi))
        root_table = self.HEADER_SIZE + self.KIND_COUNT * 4
        lookup = root_table + (
            (root_kind * 128 + target) * self.ROOT_VARIANTS
            + variant % self.ROOT_VARIANTS
        ) * 2
        index = struct.unpack_from("<H", self.data, lookup)[0]
        if index == 0xFFFF or index >= self.record_count:
            return None
        if index in self.cache:
            return self.cache[index]
        base = self.records_offset + index * self.RECORD_SIZE
        root = struct.unpack_from("<b", self.data, base + 16)[0]
        gain = struct.unpack_from("<H", self.data, base + 18)[0] / 32_768.0
        offset, length = struct.unpack_from("<II", self.data, base + 20)
        encoded = np.frombuffer(self.data, dtype=np.uint8, count=length, offset=offset)
        code = np.bitwise_not(encoded)
        exponent = (code >> 4) & 7
        mantissa = (code & 15).astype(np.int32)
        magnitude = (((mantissa << 3) + 0x84) << exponent.astype(np.int32)) - 0x84
        pcm = np.where((code & 0x80) != 0, -magnitude, magnitude).astype(np.float32)
        result = (pcm / 32_768.0, root, gain)
        self.cache[index] = result
        return result

    def one_shot(self, kind: int, selector: int = 0) -> tuple[np.ndarray, float] | None:
        table = self.HEADER_SIZE + kind * 4
        start, count = struct.unpack_from("<HH", self.data, table)
        if count == 0:
            return None
        index = start + selector % count
        base = self.records_offset + index * self.RECORD_SIZE
        gain = struct.unpack_from("<H", self.data, base + 18)[0] / 32_768.0
        offset, length = struct.unpack_from("<II", self.data, base + 20)
        encoded = np.frombuffer(self.data, dtype=np.uint8, count=length, offset=offset)
        code = np.bitwise_not(encoded)
        exponent = (code >> 4) & 7
        mantissa = (code & 15).astype(np.int32)
        magnitude = (((mantissa << 3) + 0x84) << exponent.astype(np.int32)) - 0x84
        pcm = np.where((code & 0x80) != 0, -magnitude, magnitude).astype(np.float32)
        return pcm / 32_768.0, gain


def synthesize_device(
    notes: list[RenderNote], duration: float, rate: int, catalog: PackedCatalog
) -> np.ndarray:
    output = np.zeros(max(1, math.ceil(duration * rate)), dtype=np.float32)
    for note in notes:
        selected = catalog.pitched_sample(1, note.midi)
        if selected is None:
            continue
        sample, root, sample_gain = selected
        ratio = 2.0 ** ((note.midi - root) / 12.0)
        available = len(sample) / catalog.sample_rate / max(ratio, 0.01)
        wanted = note.end - note.start + 0.12
        length = min(round(min(available, wanted) * rate), len(output) - round(note.start * rate))
        start = max(0, round(note.start * rate))
        if length <= 0 or start >= len(output):
            continue
        positions = np.arange(length) * catalog.sample_rate * ratio / rate
        voice = np.interp(positions, np.arange(len(sample)), sample).astype(np.float32)
        release = max(1, round(min(0.08, wanted / 3.0) * rate))
        gain = sample_gain * (note.velocity / 127.0) ** 1.4 * 0.52
        output[start : start + length] += voice * envelope(length, rate, release) * gain
    return np.tanh(output).astype(np.float32)


def match_rms(reference: np.ndarray, candidate: np.ndarray) -> np.ndarray:
    reference_rms = float(np.sqrt(np.mean(reference * reference) + 1e-12))
    candidate_rms = float(np.sqrt(np.mean(candidate * candidate) + 1e-12))
    gain = min(8.0, reference_rms / max(candidate_rms, 1e-6))
    return np.tanh(candidate * gain).astype(np.float32)


def onset_f1(reference: np.ndarray, candidate: np.ndarray, rate: int) -> float:
    kwargs = {"sr": rate, "units": "time", "backtrack": True}
    expected = librosa.onset.onset_detect(y=reference, **kwargs)
    actual = librosa.onset.onset_detect(y=candidate, **kwargs)
    matched: set[int] = set()
    hits = 0
    for onset in expected:
        choices = [
            (abs(float(other) - float(onset)), index)
            for index, other in enumerate(actual)
            if index not in matched and abs(float(other) - float(onset)) <= 0.085
        ]
        if choices:
            _, index = min(choices)
            matched.add(index)
            hits += 1
    precision = hits / max(len(actual), 1)
    recall = hits / max(len(expected), 1)
    return 2.0 * precision * recall / max(precision + recall, 1e-9)


def similarity(reference: np.ndarray, candidate: np.ndarray, rate: int) -> dict[str, float]:
    frames = min(len(reference), len(candidate))
    reference = reference[:frames]
    candidate = candidate[:frames]
    hop = 512
    ref_harmonic = librosa.effects.harmonic(reference)
    candidate_harmonic = librosa.effects.harmonic(candidate)
    ref_chroma = librosa.feature.chroma_cqt(y=ref_harmonic, sr=rate, hop_length=hop)
    candidate_chroma = librosa.feature.chroma_cqt(y=candidate_harmonic, sr=rate, hop_length=hop)
    feature_frames = min(ref_chroma.shape[1], candidate_chroma.shape[1])
    ref_chroma = ref_chroma[:, :feature_frames]
    candidate_chroma = candidate_chroma[:, :feature_frames]
    products = np.sum(ref_chroma * candidate_chroma, axis=0)
    norms = np.linalg.norm(ref_chroma, axis=0) * np.linalg.norm(candidate_chroma, axis=0)
    active = norms > 1e-5
    frame_chroma = float(np.mean(products[active] / norms[active])) if np.any(active) else 0.0
    ref_profile = np.sum(ref_chroma, axis=1)
    candidate_profile = np.sum(candidate_chroma, axis=1)
    global_chroma = float(
        np.dot(ref_profile, candidate_profile)
        / max(np.linalg.norm(ref_profile) * np.linalg.norm(candidate_profile), 1e-9)
    )
    ref_rms = float(np.sqrt(np.mean(reference * reference) + 1e-12))
    candidate_rms = float(np.sqrt(np.mean(candidate * candidate) + 1e-12))
    return {
        "frame_chroma_cosine": round(frame_chroma, 4),
        "global_chroma_cosine": round(global_chroma, 4),
        "onset_f1_85ms": round(onset_f1(reference, candidate, rate), 4),
        "reference_rms_dbfs": round(20.0 * math.log10(max(ref_rms, 1e-9)), 2),
        "candidate_rms_dbfs": round(20.0 * math.log10(max(candidate_rms, 1e-9)), 2),
    }


def write_ab(path: Path, sections: list[np.ndarray], rate: int) -> None:
    channels = max(section.shape[1] for section in sections)
    silence = np.zeros((round(rate * 0.5), channels), dtype=np.float32)
    fitted = [np.repeat(item, channels, axis=1) if item.shape[1] == 1 else item for item in sections]
    output = []
    for index, section in enumerate(fitted):
        if index:
            output.append(silence)
        output.append(section)
    sf.write(path, np.concatenate(output), rate, subtype="PCM_16")


def run_roundtrip(run: Path, report_path: Path, pack_path: Path, stem_name: str) -> dict[str, object]:
    transcription = json.loads(report_path.read_text())
    notes = notes_from_report(transcription)
    mix = load_audio(run / "mix.wav")
    stem = load_audio(run / "stems" / f"{stem_name}.wav")
    frames = len(mix)
    stem = fit_length(stem, frames)
    reference = stem.mean(axis=1)
    duration = frames / TARGET_RATE
    neutral = match_rms(reference, synthesize_neutral(notes, duration, TARGET_RATE))
    device = match_rms(
        reference,
        synthesize_device(notes, duration, TARGET_RATE, PackedCatalog(pack_path)),
    )
    neutral_stereo = np.repeat(neutral[:, None], mix.shape[1], axis=1)
    device_stereo = np.repeat(device[:, None], mix.shape[1], axis=1)
    hybrid_neutral = np.clip(mix - stem + neutral_stereo, -1.0, 1.0)
    hybrid_device = np.clip(mix - stem + device_stereo, -1.0, 1.0)

    output = run / "roundtrip"
    output.mkdir(exist_ok=True)
    sf.write(output / "notes-neutral.wav", neutral, TARGET_RATE, subtype="PCM_16")
    sf.write(output / "notes-device.wav", device, TARGET_RATE, subtype="PCM_16")
    sf.write(output / "hybrid-neutral.wav", hybrid_neutral, TARGET_RATE, subtype="PCM_16")
    sf.write(output / "hybrid-device.wav", hybrid_device, TARGET_RATE, subtype="PCM_16")
    write_ab(
        output / "stem-ab.wav",
        [reference[:, None], neutral[:, None], device[:, None]],
        TARGET_RATE,
    )
    write_ab(output / "mix-ab.wav", [mix, hybrid_neutral, hybrid_device], TARGET_RATE)

    neutral_metrics = similarity(reference, neutral, TARGET_RATE)
    device_metrics = similarity(reference, device, TARGET_RATE)
    checks = {
        "pitch_class": neutral_metrics["global_chroma_cosine"] >= 0.80,
        "pitch_timing": neutral_metrics["frame_chroma_cosine"] >= 0.50,
        "note_onsets": neutral_metrics["onset_f1_85ms"] >= 0.45,
        "device_pitch_class": device_metrics["global_chroma_cosine"] >= 0.68,
    }
    result = {
        "schema_version": 1,
        "source_id": transcription["source_id"],
        "source_stem": stem_name,
        "transcription": str(report_path),
        "transcriber_settings": transcription.get("transcriber_settings", {}),
        "note_count": len(notes),
        "neutral_reconstruction": neutral_metrics,
        "device_reconstruction": device_metrics,
        "checks": checks,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
        "listening_order": {
            "stem-ab.wav": ["generated stem", "neutral note render", "device sample render"],
            "mix-ab.wav": ["generated mix", "neutral-note hybrid", "device-sample hybrid"],
        },
    }
    (output / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--transcription", type=Path)
    parser.add_argument("--pack", type=Path, default=Path("assets/content/catalog.pack"))
    parser.add_argument("--stem", default="guitar")
    args = parser.parse_args()
    report = args.transcription or args.run / "melody-sequences.json"
    result = run_roundtrip(args.run, report, args.pack, args.stem)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
