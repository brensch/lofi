#!/usr/bin/env python3
"""Objective per-lane fidelity: how close is the symbolic render to the WAV?

The reward that drives self-improvement. Each lane is rendered SOLO through
its per-generation sample bank and compared against the stem it was
transcribed from:

- ``onset_f1``      — do rendered notes land where the stem's notes land?
                      Catches missed notes, spurious notes, and timing error.
- ``frame_chroma``  — frame-by-frame pitch-content cosine. Catches wrong
                      pitches even when the timing is right.
- ``global_chroma`` — overall pitch-class distribution. Catches key errors.

Tonal lanes combine all three; drums use onset_f1 alone (chroma is
meaningless for noise). Scores are stored per gallery entry and appended to
``fidelity-log.jsonl`` so improvement (or regression) is visible over time.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

_FORGE = Path(__file__).resolve().parents[1] / "content-forge"
if str(_FORGE) not in sys.path:
    sys.path.insert(0, str(_FORGE))

from roundtrip import match_rms, onset_f1  # noqa: E402  (proven scoring)

import render as render_mod  # noqa: E402

# Score the middle of the track: intros/outros are sparse and HPSS-free
# chroma over a bounded window keeps the cost ~1s per lane.
SCORE_WINDOW_S = 16.0


def _chroma_scores(reference: np.ndarray, candidate: np.ndarray, rate: int) -> tuple[float, float]:
    import librosa

    hop = 512
    ref = librosa.feature.chroma_cqt(y=reference, sr=rate, hop_length=hop)
    cand = librosa.feature.chroma_cqt(y=candidate, sr=rate, hop_length=hop)
    frames = min(ref.shape[1], cand.shape[1])
    ref, cand = ref[:, :frames], cand[:, :frames]
    products = np.sum(ref * cand, axis=0)
    norms = np.linalg.norm(ref, axis=0) * np.linalg.norm(cand, axis=0)
    active = norms > 1e-5
    frame = float(np.mean(products[active] / norms[active])) if np.any(active) else 0.0
    rp, cp = np.sum(ref, axis=1), np.sum(cand, axis=1)
    global_ = float(np.dot(rp, cp) / max(np.linalg.norm(rp) * np.linalg.norm(cp), 1e-9))
    return frame, global_


def _window(audio: np.ndarray, rate: int) -> np.ndarray:
    limit = int(SCORE_WINDOW_S * rate)
    if len(audio) <= limit:
        return audio
    start = (len(audio) - limit) // 2
    return audio[start:start + limit]


def _to_rate(audio: np.ndarray, from_rate: int, to_rate: int) -> np.ndarray:
    if from_rate == to_rate:
        return audio
    idx = np.arange(int(len(audio) * to_rate / from_rate)) * (from_rate / to_rate)
    return np.interp(idx, np.arange(len(audio)), audio).astype(np.float32)


def score_lane(reference: np.ndarray, ref_rate: int,
               rendered: np.ndarray, render_rate: int,
               *, tonal: bool) -> dict[str, float]:
    """Score one solo lane render against the stem it came from."""
    cand = _to_rate(rendered, render_rate, ref_rate)
    frames = min(len(reference), len(cand))
    ref, cand = reference[:frames], cand[:frames]
    ref_w, cand_w = _window(ref, ref_rate), _window(cand, ref_rate)
    cand_w = match_rms(ref_w, cand_w)
    f1 = float(onset_f1(ref_w, cand_w, ref_rate))
    if tonal:
        frame, global_ = _chroma_scores(ref_w, cand_w, ref_rate)
        score = 0.40 * f1 + 0.40 * frame + 0.20 * global_
        return {"onset_f1": round(f1, 3), "frame_chroma": round(frame, 3),
                "global_chroma": round(global_, 3), "score": round(score, 3)}
    return {"onset_f1": round(f1, 3), "score": round(f1, 3)}


def score_generation(lane_notes: dict, lane_audio: dict, hits: list,
                     drums_audio: np.ndarray | None, stem_rate: int,
                     banks: dict, drum_bank: dict, duration_s: float,
                     from_grid) -> dict:
    """Render each lane solo and score it against its own stem.

    ``from_grid`` maps grid time back to source-stem time so the solo render
    lines up with the un-conformed stem audio for comparison.
    """
    out: dict[str, dict] = {}
    for lane, notes in lane_notes.items():
        if not notes or lane not in lane_audio:
            continue
        src_notes = [
            render_mod.ToneNote(from_grid(n.start_s), from_grid(n.end_s), n.midi, n.amplitude)
            for n in notes
        ]
        solo = render_mod.render_performance(
            {lane: src_notes}, [], duration_s,
            banks={lane: banks.get(lane) or []}, drum_sr=stem_rate, glue=False,
        )
        out[lane] = score_lane(lane_audio[lane], stem_rate, solo, render_mod.SR, tonal=True)

    if hits and drums_audio is not None:
        src_hits = [(from_grid(s), v, a) for s, v, a in hits]
        solo = render_mod.render_performance(
            {}, src_hits, duration_s,
            drum_bank=drum_bank, drum_sr=stem_rate, glue=False,
        )
        out["drums"] = score_lane(drums_audio, stem_rate, solo, render_mod.SR, tonal=False)

    if out:
        out["overall"] = round(float(np.mean([v["score"] for v in out.values()])), 3)
    return out
