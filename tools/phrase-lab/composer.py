#!/usr/bin/env python3
"""Heuristic lo-fi composer: theory-driven generation with vibe dials.

No transcription, no generative audio model. Every note exists because a
music-theory rule chose it, and every rule is exposed as a dial. One seed
resolves the full dial set; changing the seed changes the vibe.

    .venv/bin/python tools/phrase-lab/composer.py --seed 7 --bars 16
    .venv/bin/python tools/phrase-lab/composer.py --count 6   # six vibes

Timbre comes from the harvested per-generation sample banks (the part of the
mining initiative that worked); the notes come from here.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "content-forge"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import render as render_mod  # noqa: E402

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
STEPS = 16  # per bar; the 16th is the smallest unit

SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "aeolian": (0, 2, 3, 5, 7, 8, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}

# quality -> chord-tone intervals (rich extensions are the lofi default)
QUALITIES = {
    "maj9": (0, 4, 7, 11, 14),
    "maj7": (0, 4, 7, 11),
    "min9": (0, 3, 7, 10, 14),
    "min7": (0, 3, 7, 10),
    "dom9": (0, 4, 7, 10, 14),
    "dom13": (0, 4, 7, 10, 14, 21),
    "dom7b9": (0, 4, 7, 10, 13),
    "half_dim": (0, 3, 6, 10),
}

# progression archetypes per mode: list of (root offset from tonic, quality)
PROGRESSIONS = {
    "major": (
        ("pop soul", [(0, "maj9"), (9, "min9"), (2, "min9"), (7, "dom13")]),
        ("doo-wop", [(0, "maj9"), (9, "min7"), (5, "maj7"), (7, "dom9")]),
        ("backdoor", [(0, "maj9"), (5, "maj7"), (10, "dom9"), (0, "maj9")]),
        ("iii sub", [(0, "maj9"), (4, "min7"), (9, "min9"), (7, "dom13")]),
    ),
    "dorian": (
        ("modal vamp", [(0, "min9"), (5, "dom9")]),
        ("so what", [(0, "min9"), (2, "min7"), (5, "dom9"), (0, "min9")]),
        ("lift", [(0, "min9"), (10, "maj7"), (5, "dom9"), (0, "min9")]),
    ),
    "aeolian": (
        ("epic loop", [(0, "min9"), (8, "maj7"), (3, "maj9"), (10, "dom9")]),
        ("dark plagal", [(0, "min9"), (5, "min9"), (0, "min9"), (10, "dom9")]),
        ("half-dim turn", [(0, "min9"), (8, "maj7"), (2, "half_dim"), (7, "dom7b9")]),
    ),
    "harmonic_minor": (
        ("minor 2-5-1", [(2, "half_dim"), (7, "dom7b9"), (0, "min9"), (0, "min9")]),
        ("andalusian-ish", [(0, "min9"), (10, "dom9"), (8, "maj7"), (7, "dom7b9")]),
    ),
}

# 16-step drum grids per energy tier (velocity 0 = silent)
KICK_POOLS = {
    "sparse": ([0, 10], [0, 7], [0, 8]),
    "mid": ([0, 7, 10], [0, 6, 10], [0, 10, 14]),
    "busy": ([0, 3, 7, 10], [0, 6, 10, 13], [0, 4, 7, 11, 14]),
}
HAT_POOLS = {
    "straight8": [0, 2, 4, 6, 8, 10, 12, 14],
    "offbeat": [2, 6, 10, 14],
    "broken16": [0, 2, 3, 6, 8, 10, 11, 14],
    "shaker16": list(range(16)),
}


@dataclass
class Dials:
    """The vibe. Every field is a musical decision a listener can hear."""

    seed: int
    tempo_bpm: int
    tonic_pc: int
    mode: str
    progression_name: str
    progression: list  # [(root_off, quality), ...]
    bars_per_chord: int
    voicing_style: str          # rootless | shell | quartal
    swing: float                # 0.5 straight .. 0.64 heavy
    drum_energy: str            # sparse | mid | busy
    hat_pattern: str
    ghost_prob: float
    halftime: bool
    drunk_ms: float             # dilla wobble sigma per lane
    bass_style: str             # anchor | bounce | walk_lite
    keys_comp: str              # sustain | push | stabs | broken
    melody_density: int         # target notes per bar
    rest_beats_per_2bars: float
    contour: str                # arch | descent | wave | question_answer
    penta_bias: float
    register: int               # melody centre midi
    energy_arc: str             # full | thin_intro | breakdown_tail
    bank_source: str = ""
    extras: dict = field(default_factory=dict)


def roll_dials(seed: int) -> Dials:
    rng = random.Random(seed)
    mode = rng.choice(tuple(PROGRESSIONS))
    prog_name, prog = rng.choice(PROGRESSIONS[mode])
    tempo = rng.choice((70, 72, 75, 78, 80, 84))
    return Dials(
        seed=seed,
        tempo_bpm=tempo,
        tonic_pc=rng.randrange(12),
        mode=mode,
        progression_name=prog_name,
        progression=list(prog),
        bars_per_chord=rng.choice((1, 1, 2)),
        voicing_style=rng.choice(("rootless", "rootless", "shell", "quartal" if mode == "dorian" else "rootless")),
        swing=rng.choice((0.50, 0.54, 0.57, 0.60, 0.63)),
        drum_energy=rng.choice(("sparse", "mid", "mid", "busy")),
        hat_pattern=rng.choice(tuple(HAT_POOLS)),
        ghost_prob=rng.choice((0.0, 0.15, 0.3, 0.45)),
        halftime=(tempo >= 80 and rng.random() < 0.3),
        drunk_ms=rng.choice((0.0, 4.0, 8.0, 13.0)),
        bass_style=rng.choice(("anchor", "bounce", "bounce", "walk_lite")),
        keys_comp=rng.choice(("sustain", "push", "stabs", "broken")),
        melody_density=rng.choice((2, 3, 4, 6)),
        rest_beats_per_2bars=rng.choice((2.0, 3.0, 4.0)),
        contour=rng.choice(("arch", "descent", "wave", "question_answer")),
        penta_bias=rng.choice((0.3, 0.6, 0.9)),
        register=rng.choice((62, 65, 69, 72)),
        energy_arc=rng.choice(("full", "thin_intro", "breakdown_tail")),
    )


# ---------------------------------------------------------------------------
# Harmony: chord chart + voice-led voicings.
# ---------------------------------------------------------------------------


def chart_for(dials: Dials, bars: int) -> list[tuple[int, str]]:
    chords = []
    slot = 0
    while len(chords) < bars:
        chord = dials.progression[slot % len(dials.progression)]
        for _ in range(dials.bars_per_chord):
            if len(chords) < bars:
                chords.append(chord)
        slot += 1
    return chords


def chord_tone_pcs(dials: Dials, chord: tuple[int, str]) -> list[int]:
    root_off, quality = chord
    return [(dials.tonic_pc + root_off + iv) % 12 for iv in QUALITIES[quality]]


def voice_chord(dials: Dials, chord: tuple[int, str], previous: list[int] | None) -> list[int]:
    """Pick 3-4 chord tones in the keys register with minimal total movement."""
    pcs = chord_tone_pcs(dials, chord)
    if dials.voicing_style == "shell":
        pcs = [pcs[i] for i in (1, 3)] if len(pcs) >= 4 else pcs[:2]  # 3rd+7th
    elif dials.voicing_style == "quartal":
        scale = [(dials.tonic_pc + s) % 12 for s in SCALES[dials.mode]]
        root_pc = (dials.tonic_pc + chord[0]) % 12
        i = scale.index(root_pc) if root_pc in scale else 0
        pcs = [scale[(i + k * 3) % 7] for k in range(4)]  # stacked 4ths-ish
    else:  # rootless: 3-5-7-9 colour tones
        pcs = pcs[1:5] if len(pcs) >= 5 else pcs[1:]

    lo, hi = 55, 76
    candidates = [m for m in range(lo, hi) for pc in pcs if m % 12 == pc]
    if previous is None:
        base = sorted(set(candidates))
        voicing = []
        want = min(4, len(pcs))
        for pc in pcs[:want]:
            options = [m for m in base if m % 12 == pc]
            if options:
                voicing.append(min(options, key=lambda m: abs(m - 64)))
        return sorted(set(voicing))
    voicing = []
    used = set()
    for pc in pcs[:4]:
        options = [m for m in candidates if m % 12 == pc and m not in used]
        if not options:
            continue
        nearest = min(options, key=lambda m: min(abs(m - p) for p in previous))
        voicing.append(nearest)
        used.add(nearest)
    return sorted(set(voicing))


# ---------------------------------------------------------------------------
# Time helpers: swing + pocket + drunk.
# ---------------------------------------------------------------------------


def step_time(dials: Dials, rng: random.Random, bar: int, step: float,
              bar_seconds: float, lane: str) -> float:
    t = bar * bar_seconds + (step / STEPS) * bar_seconds
    if int(step) % 2 == 1:  # swing the off-8th 16ths
        t += (dials.swing - 0.5) * (bar_seconds / 8.0)
    pocket = {"hat": 0.006, "snare": 0.004, "keys": 0.008, "bass": 0.0,
              "melody": 0.010, "kick": 0.0}.get(lane, 0.0)
    t += pocket
    if dials.drunk_ms > 0:
        t += rng.gauss(0.0, dials.drunk_ms / 1000.0)
    return max(0.0, t)


def lane_active(dials: Dials, lane: str, bar: int, bars: int) -> bool:
    if dials.energy_arc == "thin_intro" and bar < 2:
        return lane in ("keys", "bass")
    if dials.energy_arc == "breakdown_tail" and bar >= bars - 2:
        return lane in ("keys", "melody", "hat")
    return True


# ---------------------------------------------------------------------------
# Lanes.
# ---------------------------------------------------------------------------


def compose_drums(dials: Dials, bars: int, bar_seconds: float,
                  rng: random.Random) -> list[tuple[float, str, float]]:
    hits: list[tuple[float, str, float]] = []
    kick_grid = list(rng.choice(KICK_POOLS[dials.drum_energy]))
    hat_grid = HAT_POOLS[dials.hat_pattern]
    snare_steps = [8] if dials.halftime else [4, 12]
    for bar in range(bars):
        fill_bar = (bar % 4 == 3)
        if lane_active(dials, "kick", bar, bars):
            for step in kick_grid:
                hits.append((step_time(dials, rng, bar, step, bar_seconds, "kick"), "kick", 1.0))
        if lane_active(dials, "snare", bar, bars):
            for step in snare_steps:
                hits.append((step_time(dials, rng, bar, step, bar_seconds, "snare"), "snare", 0.9))
            for step in (3, 7, 11, 15):
                if rng.random() < dials.ghost_prob:
                    hits.append((step_time(dials, rng, bar, step, bar_seconds, "snare"), "snare", 0.25))
            if fill_bar and dials.drum_energy != "sparse":
                for step in (13, 14, 15):
                    if rng.random() < 0.6:
                        hits.append((step_time(dials, rng, bar, step, bar_seconds, "snare"), "snare", 0.35))
        if lane_active(dials, "hat", bar, bars):
            for step in hat_grid:
                vel = 0.75 if step % 4 == 0 else 0.45  # offbeats sit back
                if fill_bar and step == 14:
                    continue  # breathe before the bar line
                hits.append((step_time(dials, rng, bar, step, bar_seconds, "hat"), "hat", vel))
    return hits


def compose_bass(dials: Dials, chart, bars: int, bar_seconds: float,
                 rng: random.Random) -> list[render_mod.ToneNote]:
    scale = SCALES[dials.mode]
    notes: list[render_mod.ToneNote] = []

    def bass_midi(pc: int) -> int:
        m = 36 + ((pc - 36) % 12)
        return m if m <= 43 else m - 12

    for bar in range(bars):
        if not lane_active(dials, "bass", bar, bars):
            continue
        root_pc = (dials.tonic_pc + chart[bar][0]) % 12
        next_root = (dials.tonic_pc + chart[(bar + 1) % bars][0]) % 12
        root, fifth = bass_midi(root_pc), bass_midi(root_pc) + 7
        events: list[tuple[float, float, int, float]] = []  # (step, dur_steps, midi, vel)
        if dials.bass_style == "anchor":
            events = [(0, 10, root, 0.95), (10, 5, rng.choice((root, fifth)), 0.7)]
        elif dials.bass_style == "bounce":
            events = [(0, 3, root, 0.95), (6, 2, fifth, 0.7),
                      (8, 3, root, 0.85), (14, 2, rng.choice((root + 12, fifth)), 0.6)]
        else:  # walk_lite: approach the next bar's root
            approach = bass_midi(next_root) + rng.choice((-2, -1, 1, 2))
            snapped = min((bass_midi((dials.tonic_pc + s) % 12) for s in scale),
                          key=lambda m: abs(m - approach))
            events = [(0, 6, root, 0.95), (8, 4, fifth, 0.75), (14, 2, snapped, 0.7)]
        for step, dur, midi, vel in events:
            start = step_time(dials, rng, bar, step, bar_seconds, "bass")
            notes.append(render_mod.ToneNote(start, start + dur / STEPS * bar_seconds, midi, vel))
    return notes


def compose_keys(dials: Dials, chart, bars: int, bar_seconds: float,
                 rng: random.Random) -> list[render_mod.ToneNote]:
    notes: list[render_mod.ToneNote] = []
    previous: list[int] | None = None
    for bar in range(bars):
        voicing = voice_chord(dials, chart[bar], previous)
        previous = voicing
        if not voicing or not lane_active(dials, "keys", bar, bars):
            continue
        if dials.keys_comp == "sustain":
            strikes = [(0.0, 14.0, 0.55)]
        elif dials.keys_comp == "push":
            strikes = [(0.0, 8.0, 0.55), (14.0, 4.0, 0.45)]  # and-of-4 anticipation
        elif dials.keys_comp == "stabs":
            strikes = [(2.0, 2.5, 0.6), (10.0, 2.5, 0.5)]
        else:  # broken: roll the voices upward off the downbeat
            strikes = [(0.0 + i * 0.5, 10.0, 0.5) for i in range(len(voicing))]
        for i, (step, dur, vel) in enumerate(strikes):
            chord_notes = [voicing[i]] if dials.keys_comp == "broken" else voicing
            for j, midi in enumerate(chord_notes):
                start = step_time(dials, rng, bar, step, bar_seconds, "keys")
                v = vel * (1.12 if j == len(chord_notes) - 1 else 1.0)  # top voice sings
                notes.append(render_mod.ToneNote(start, start + dur / STEPS * bar_seconds, midi, min(0.8, v)))
    return notes


def compose_melody(dials: Dials, chart, bars: int, bar_seconds: float,
                   rng: random.Random) -> list[render_mod.ToneNote]:
    scale = SCALES[dials.mode]
    # Pentatonic subset PER MODE — the generic minor penta's b7 is a semitone
    # clash against harmonic minor's leading tone (a real bug users heard).
    penta_by_mode = {
        "major": (0, 2, 4, 7, 9),
        "dorian": (0, 3, 5, 7, 10),
        "aeolian": (0, 3, 5, 7, 10),
        "harmonic_minor": (0, 3, 5, 7, 8),
    }
    penta = penta_by_mode[dials.mode]
    contour_shapes = {
        "arch": (1, 1, 1, -1, -1, -1), "descent": (-1, -1, 1, -1, -1, -1),
        "wave": (1, -1, 1, -1, 1, -1), "question_answer": (1, 1, -1, 1, -1, -1),
    }
    shape = contour_shapes[dials.contour]

    def snap(midi: int, chord, strong: bool) -> int:
        pcs = chord_tone_pcs(dials, chord) if strong else [
            (dials.tonic_pc + s) % 12 for s in (penta if rng.random() < dials.penta_bias else scale)
        ]
        return min((midi + d for d in range(-6, 7)), key=lambda m: (0 if m % 12 in pcs else 99) + abs(m - midi))

    notes: list[render_mod.ToneNote] = []
    # one two-bar motif, then variations — repetition is the hook
    density = dials.melody_density
    rest_steps = int(dials.rest_beats_per_2bars * 4)
    slots = [s for s in range(0, 2 * STEPS, max(2, (2 * STEPS - rest_steps) // max(density * 2, 1)))][: density * 2]
    motif: list[tuple[int, int]] = []  # (step in 2 bars, midi)
    midi = dials.register
    for i, step in enumerate(slots):
        midi += shape[i % len(shape)] * rng.choice((1, 2, 2, 3))
        midi = max(dials.register - 7, min(dials.register + 9, midi))
        motif.append((step, midi))

    for phrase_start in range(0, bars, 2):
        if not lane_active(dials, "melody", phrase_start, bars):
            continue
        variation = (phrase_start // 2) % 3
        for step, m in motif:
            bar = phrase_start + step // STEPS
            if bar >= bars:
                continue
            if variation == 1:
                m += 12 if dials.register < 66 else -3  # answer up/down
            if variation == 2 and rng.random() < 0.4:
                continue  # thinned restatement
            strong = (step % 8 == 0)
            m2 = snap(m, chart[bar], strong)
            start = step_time(dials, rng, bar, step % STEPS, bar_seconds, "melody")
            dur = rng.choice((2, 3, 4, 6)) / STEPS * bar_seconds
            notes.append(render_mod.ToneNote(start, start + dur, m2, 0.62 if strong else 0.5))
    return notes


# ---------------------------------------------------------------------------
# Banks + gallery output.
# ---------------------------------------------------------------------------


def load_bank(fixture: Path):
    import mine as mine_mod

    stems = fixture / "stems"
    banks, drum_bank = {}, {}
    spec = {"bass": "bass.wav", "keys": "other.wav", "melody": "guitar.wav"}
    for lane, name in spec.items():
        path = stems / name
        if lane == "keys" and not path.exists():
            path = stems / "piano.wav"
        if path.exists():
            audio = mine_mod.load_mono(path)
            if mine_mod.dbfs_rms(audio) < -46:
                alt = stems / ("piano.wav" if name == "other.wav" else name)
                audio = mine_mod.load_mono(alt) if alt.exists() else audio
            banks[lane] = mine_mod.extract_tonal_bank(audio, lane)
    drums = stems / "drums.wav"
    if drums.exists():
        drum_bank = mine_mod.extract_drum_bank(mine_mod.load_mono(drums))
    return banks, drum_bank


def compose(dials: Dials, bars: int, banks, drum_bank) -> np.ndarray:
    import mine as mine_mod

    rng = random.Random(dials.seed ^ 0xC0FFEE)
    bar_seconds = 4 * 60.0 / dials.tempo_bpm
    chart = chart_for(dials, bars)
    tonal = {
        "bass": compose_bass(dials, chart, bars, bar_seconds, rng),
        "keys": compose_keys(dials, chart, bars, bar_seconds, rng),
        "melody": compose_melody(dials, chart, bars, bar_seconds, rng),
    }
    hits = compose_drums(dials, bars, bar_seconds, rng)
    duration = bars * bar_seconds + 2.0
    return render_mod.render_performance(
        tonal, hits, duration, banks=banks, drum_bank=drum_bank,
        drum_sr=mine_mod.TARGET_RATE, palette="",
    )


def write_gallery(gallery: Path, dials: Dials, audio: np.ndarray, bars: int) -> str:
    entry_id = f"comp-{dials.seed:05d}-{int(time.time())}"
    entry = gallery / entry_id
    entry.mkdir(parents=True, exist_ok=True)
    render_mod.write_wav(entry / "symbolic.wav", audio)
    chord_names = []
    for off, quality in dials.progression:
        chord_names.append(NOTE_NAMES[(dials.tonic_pc + off) % 12] + quality)
    manifest_path = gallery / "manifest.json"
    manifest = {"generations": []}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text())
        except json.JSONDecodeError:
            pass
    seq = int(manifest.get("total_generations", 0))
    meta = {
        "id": entry_id,
        "index": seq,
        "composed": True,
        "key": NOTE_NAMES[dials.tonic_pc],
        "key_mode": dials.mode,
        "tempo_bpm": dials.tempo_bpm,
        "mood": dials.progression_name,
        "chart": " - ".join(chord_names),
        "seed": dials.seed,
        "duration_s": round(bars * 4 * 60.0 / dials.tempo_bpm, 1),
        "phrases": {},
        "phrase_total": 0,
        "symbolic": f"{entry_id}/symbolic.wav",
        "dials": {k: v for k, v in asdict(dials).items() if k not in ("progression", "extras")},
        "bank_source": dials.bank_source,
    }
    (entry / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    manifest["generations"] = [g for g in manifest.get("generations", []) if g.get("id") != entry_id]
    manifest["generations"].append(meta)
    manifest["generations"].sort(key=lambda g: g["index"], reverse=True)
    manifest["total_generations"] = seq + 1
    manifest["updated_count"] = len(manifest["generations"])
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return entry_id


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--bars", type=int, default=16)
    parser.add_argument("--gallery", type=Path, default=ROOT / "target/phrase-lab/gallery")
    parser.add_argument("--fixtures", type=Path, default=ROOT / "target/phrase-lab/bench-fixtures")
    args = parser.parse_args()

    fixtures = sorted(d for d in args.fixtures.iterdir() if (d / "stems").is_dir())
    if not fixtures:
        sys.exit("no sample-bank fixtures found")

    seeds = [args.seed] if args.seed is not None else list(range(args.count))
    rng = random.Random(1234)
    for seed in seeds:
        dials = roll_dials(seed)
        fixture = fixtures[seed % len(fixtures)]
        dials.bank_source = fixture.name
        banks, drum_bank = load_bank(fixture)
        audio = compose(dials, args.bars, banks, drum_bank)
        entry = write_gallery(args.gallery, dials, audio, args.bars)
        print(f"{entry}: {dials.mode} {NOTE_NAMES[dials.tonic_pc]} {dials.tempo_bpm}bpm "
              f"prog={dials.progression_name} swing={dials.swing} comp={dials.keys_comp} "
              f"bass={dials.bass_style} contour={dials.contour} arc={dials.energy_arc}")


if __name__ == "__main__":
    main()
