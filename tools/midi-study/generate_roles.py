#!/usr/bin/env python3
"""Generate and theory-constrain one role at a time against a shared chart."""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

import pretty_midi
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "slseanwu/MIDI-LLM_Llama-3.2-1B"
MODEL_REPO = Path.home() / ".cache/lofi-tools/MIDI-LLM"
DEFAULT_OUTPUT = ROOT / "target" / "role-proof" / "generated"
SYSTEM_PROMPT = "You are a world-class composer. Please compose some music according to the following description: "
LLAMA_VOCAB_SIZE = 128_256
MIDI_BOS_ID = 55_026
RETRY_SEEDS = (2_017_407, 29_033, 3_017_410, 1_029_036, 7_207_217)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def note_groups(notes: list[pretty_midi.Note], tolerance: float = 0.04) -> list[list[pretty_midi.Note]]:
    groups: list[list[pretty_midi.Note]] = []
    for note in sorted(notes, key=lambda item: (item.start, item.pitch)):
        if not groups or note.start - groups[-1][0].start > tolerance:
            groups.append([note])
        else:
            groups[-1].append(note)
    return groups


def select_instrument(midi: pretty_midi.PrettyMIDI, role: dict[str, object]) -> pretty_midi.Instrument | None:
    expected = set(role["programs"])
    candidates = [instrument for instrument in midi.instruments if instrument.notes and not instrument.is_drum]
    if not candidates:
        return None

    def score(instrument: pretty_midi.Instrument) -> tuple[float, ...]:
        pitches = sorted(note.pitch for note in instrument.notes)
        median = pitches[len(pitches) // 2]
        matching = 1.0 if instrument.program in expected else 0.0
        if role["id"] == "bass":
            register = 1.0 if 27 <= median <= 50 else 0.0
            density = -abs(len(instrument.notes) - 20) / 100
            return matching, register, density, len(instrument.notes) / 10_000
        groups = note_groups(instrument.notes)
        polyphony = sum(max(0, len(group) - 1) for group in groups) / max(1, len(instrument.notes))
        if role["id"] == "harmony":
            return matching, polyphony, min(len(instrument.notes), 96) / 100, -len(instrument.notes) / 10_000
        monophony = 1.0 - min(1.0, polyphony * 3)
        register = 1.0 if 52 <= median <= 84 else 0.0
        density = -abs(len(instrument.notes) - 32) / 100
        return matching, monophony, register, density

    return max(candidates, key=score)


def nearest_pitch(pitch: int, allowed: set[int], low: int, high: int) -> int:
    candidates = [value for value in range(low, high + 1) if value % 12 in allowed]
    return min(candidates, key=lambda value: (abs(value - pitch), value))


def bar_for(start: float, bar_seconds: float, bars: int) -> int:
    return max(0, min(bars - 1, int(start / bar_seconds)))


def normalize_timing(notes: list[pretty_midi.Note], duration: float, bar_seconds: float) -> list[pretty_midi.Note]:
    if not notes:
        return []
    first = min(note.start for note in notes)
    shifted_end = max(note.end - first for note in notes)
    # Preserve model timing when it already covers the phrase. Stretch only enough
    # to turn an otherwise complete symbolic phrase into the requested eight bars.
    scale = duration / shifted_end if duration * 0.72 <= shifted_end < duration * 0.96 else 1.0
    result = []
    for note in notes:
        start = (note.start - first) * scale
        end = (note.end - first) * scale
        if start >= duration - 0.06:
            continue
        result.append(pretty_midi.Note(note.velocity, note.pitch, start, min(duration - 0.02, max(start + 0.06, end))))
    return result


def clean_harmony(notes: list[pretty_midi.Note], spec: dict[str, object]) -> list[pretty_midi.Note]:
    bpm, bars = int(spec["bpm"]), int(spec["bars"])
    beat = 60 / bpm
    bar_seconds, duration = beat * 4, beat * 4 * bars
    groups = note_groups(normalize_timing(notes, duration, bar_seconds))
    by_bar: dict[int, list[list[pretty_midi.Note]]] = collections.defaultdict(list)
    for group in groups:
        by_bar[bar_for(group[0].start, bar_seconds, bars)].append(group)
    output: list[pretty_midi.Note] = []
    previous_attack = -1.0
    for bar, chord in enumerate(spec["chart"]):
        candidates = by_bar.get(bar, [])
        chosen = candidates[:2]
        if not chosen:
            chosen = [[pretty_midi.Note(54, 60, bar * bar_seconds + (0.14 if bar % 2 else 0.08), bar * bar_seconds + beat * 2.6)]]
        pcs = set(chord["pitchClasses"])
        for index, group in enumerate(chosen):
            raw_start = group[0].start
            start = max(bar * bar_seconds + 0.04, raw_start)
            if start - previous_attack < beat * 0.45:
                continue
            base_pitches = sorted({nearest_pitch(note.pitch, pcs, 50, 72) for note in group})
            target_count = max(4, min(5, len(base_pitches)))
            around = sorted(range(50, 73), key=lambda pitch: (min(abs(pitch - item) for item in base_pitches), pitch))
            for pitch in around:
                if pitch % 12 in pcs and pitch not in base_pitches:
                    base_pitches.append(pitch)
                if len(base_pitches) >= target_count:
                    break
            voicing = sorted(base_pitches)[:target_count]
            end = min((bar + 1) * bar_seconds - 0.08, start + beat * (1.35 if index else 2.25))
            for voice, pitch in enumerate(voicing):
                output.append(pretty_midi.Note(48 + voice * 2 + (bar % 2) * 2, pitch, start + voice * 0.008, end))
            previous_attack = start
    return output


def clean_bass(notes: list[pretty_midi.Note], spec: dict[str, object]) -> list[pretty_midi.Note]:
    bpm, bars = int(spec["bpm"]), int(spec["bars"])
    beat = 60 / bpm
    bar_seconds, duration = beat * 4, beat * 4 * bars
    source = normalize_timing(notes, duration, bar_seconds)
    by_bar: dict[int, list[pretty_midi.Note]] = collections.defaultdict(list)
    for note in source:
        by_bar[bar_for(note.start, bar_seconds, bars)].append(note)
    output: list[pretty_midi.Note] = []
    for bar, chord in enumerate(spec["chart"]):
        start_bar = bar * bar_seconds
        selected = sorted(by_bar.get(bar, []), key=lambda item: item.start)[:4]
        if not selected or selected[0].start > start_bar + beat * 0.65:
            root_candidates = [pitch for pitch in range(28, 49) if pitch % 12 == chord["root"]]
            root = min(root_candidates, key=lambda pitch: abs(pitch - 38))
            selected.insert(0, pretty_midi.Note(76, root, start_bar + 0.035, start_bar + beat * 1.5))
        last_start = -1.0
        for index, note in enumerate(selected):
            if note.start - last_start < beat * 0.42:
                continue
            allowed = set(chord["pitchClasses"])
            pitch = nearest_pitch(note.pitch, allowed, 28, 50)
            start = max(start_bar + 0.025, note.start)
            end = min((bar + 1) * bar_seconds - 0.04, start + min(max(note.end - note.start, beat * 0.55), beat * 1.55))
            output.append(pretty_midi.Note(70 + (5 if index == 0 else 0), pitch, start, end))
            last_start = start
    return output


def clean_melody(notes: list[pretty_midi.Note], spec: dict[str, object]) -> list[pretty_midi.Note]:
    bpm, bars = int(spec["bpm"]), int(spec["bars"])
    beat = 60 / bpm
    bar_seconds, duration = beat * 4, beat * 4 * bars
    groups = note_groups(normalize_timing(notes, duration, bar_seconds))
    source = [max(group, key=lambda note: (note.pitch, note.velocity)) for group in groups]
    output: list[pretty_midi.Note] = []
    per_bar = collections.Counter()
    last_start = -beat
    for note in source:
        bar = bar_for(note.start, bar_seconds, bars)
        if per_bar[bar] >= 4 or note.start - last_start < beat * 0.34:
            continue
        beat_in_bar = (note.start - bar * bar_seconds) / beat
        allowed = set(spec["scalePitchClasses"])
        if abs(beat_in_bar - round(beat_in_bar)) < 0.18 and round(beat_in_bar) in (0, 2):
            allowed = set(spec["chart"][bar]["pitchClasses"])
        pitch = nearest_pitch(note.pitch, allowed, 55, 79)
        start = max(bar * bar_seconds + 0.04, note.start)
        end = min((bar + 1) * bar_seconds - 0.08, start + min(max(note.end - note.start, beat * 0.3), beat * 1.6))
        output.append(pretty_midi.Note(57 + (per_bar[bar] == 0) * 5, pitch, start, end))
        per_bar[bar] += 1
        last_start = start
    return output


def validate(role: str, notes: list[pretty_midi.Note], spec: dict[str, object]) -> dict[str, object]:
    bpm, bars = int(spec["bpm"]), int(spec["bars"])
    beat = 60 / bpm
    bar_seconds = beat * 4
    counts = [int(sum(bar * bar_seconds <= note.start < (bar + 1) * bar_seconds for note in notes)) for bar in range(bars)]
    chord_members = int(sum(note.pitch % 12 in set(spec["chart"][bar_for(note.start, bar_seconds, bars)]["pitchClasses"]) for note in notes))
    report = {
        "notes": len(notes),
        "notesPerBar": counts,
        "pitchMin": int(min(note.pitch for note in notes)),
        "pitchMax": int(max(note.pitch for note in notes)),
        "uniquePitches": int(len({int(note.pitch) for note in notes})),
        "chordToneRatio": round(chord_members / max(1, len(notes)), 3),
    }
    if role == "harmony" and (len(notes) < 32 or min(counts) < 4 or report["chordToneRatio"] < 0.98):
        raise ValueError(f"harmony contract failed: {report}")
    if role == "bass" and (len(notes) < 8 or max(counts) > 4 or min(counts) < 1 or report["chordToneRatio"] < 0.98):
        raise ValueError(f"bass contract failed: {report}")
    if role == "melody" and (
        len(notes) < 12
        or max(counts) > 4
        or max(note.pitch for note in notes) > 79
        or report["pitchMax"] - report["pitchMin"] < 7
        or report["uniquePitches"] < 5
    ):
        raise ValueError(f"melody contract failed: {report}")
    return report


def write_midi(path: Path, role: str, notes: list[pretty_midi.Note], bpm: int) -> None:
    midi = pretty_midi.PrettyMIDI(initial_tempo=bpm, resolution=960)
    program = {"harmony": 4, "bass": 32, "melody": 4}[role]
    instrument = pretty_midi.Instrument(program=program, name=role)
    instrument.notes.extend(notes)
    midi.instruments.append(instrument)
    midi.write(str(path))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", type=Path, default=Path(__file__).with_name("role_proof.json"))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=1536)
    parser.add_argument("--temperature", type=float, default=0.92)
    parser.add_argument("--top-p", type=float, default=0.92)
    parser.add_argument("--max-attempts", type=int, default=5)
    args = parser.parse_args()

    spec = json.loads(args.spec.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(MODEL_REPO))
    from midi_llm.utils import save_generation

    tokenizer = AutoTokenizer.from_pretrained(args.model, pad_token="<|eot_id|>")
    model = AutoModelForCausalLM.from_pretrained(
        args.model, dtype=torch.bfloat16, trust_remote_code=True, attn_implementation="sdpa"
    ).to("cuda").eval()

    records = []
    cleaners = {"harmony": clean_harmony, "bass": clean_bass, "melody": clean_melody}
    for role_index, role in enumerate(spec["roles"]):
        role_id = role["id"]
        role_dir = args.output / role_id
        role_dir.mkdir(parents=True, exist_ok=True)
        accepted = False
        started = time.time()
        for attempt in range(args.max_attempts):
            seed = [role["seed"], *(item for item in RETRY_SEEDS if item != role["seed"])][attempt]
            raw_dir = role_dir / f"attempt_{attempt + 1}"
            raw_midi = raw_dir / "gen_1.mid"
            prompt_path = raw_dir / "prompt.txt"
            if not (raw_midi.is_file() and prompt_path.is_file() and prompt_path.read_text() == role["prompt"]):
                prompt_ids = tokenizer(SYSTEM_PROMPT + role["prompt"] + " ", return_tensors="pt", padding=False)["input_ids"]
                bos = torch.tensor([[MIDI_BOS_ID + LLAMA_VOCAB_SIZE]])
                input_ids = torch.cat([prompt_ids, bos], dim=1).to("cuda")
                torch.manual_seed(seed)
                with torch.inference_mode():
                    generated = model.generate(
                        input_ids=input_ids, do_sample=True, max_new_tokens=args.max_tokens,
                        temperature=args.temperature, top_p=args.top_p, num_return_sequences=1,
                        pad_token_id=tokenizer.pad_token_id,
                    )[0, input_ids.shape[1]:]
                tokens = (generated - LLAMA_VOCAB_SIZE).cpu().tolist()
                if not save_generation(tokens=tokens, prompt=role["prompt"], output_dir=raw_dir, generation_idx=1, synthesize=False):
                    print(f"{role_id}: attempt {attempt + 1} did not decode", flush=True)
                    continue
            source = pretty_midi.PrettyMIDI(str(raw_midi))
            instrument = select_instrument(source, role)
            if instrument is None:
                print(f"{role_id}: attempt {attempt + 1} has no tonal track", flush=True)
                continue
            cleaned = cleaners[role_id](instrument.notes, spec)
            try:
                qa = validate(role_id, cleaned, spec)
            except ValueError as error:
                print(f"{role_id}: rejected attempt {attempt + 1}: {error}", flush=True)
                continue
            raw_selected = role_dir / "raw-selected.mid"
            clean_path = role_dir / "clean.mid"
            write_midi(raw_selected, role_id, instrument.notes, int(spec["bpm"]))
            write_midi(clean_path, role_id, cleaned, int(spec["bpm"]))
            records.append({
                "id": role_id,
                "prompt": role["prompt"],
                "seed": seed,
                "attempt": attempt + 1,
                "sourceProgram": int(instrument.program),
                "sourceInstrument": pretty_midi.program_to_instrument_name(instrument.program),
                "sourceNotes": len(instrument.notes),
                "rawMidi": str(raw_selected.relative_to(args.output)),
                "rawMidiSha256": sha256(raw_selected),
                "cleanMidi": str(clean_path.relative_to(args.output)),
                "cleanMidiSha256": sha256(clean_path),
                "qa": qa,
                "generationSeconds": round(time.time() - started, 3),
            })
            print(json.dumps(records[-1], indent=2), flush=True)
            accepted = True
            break
        if not accepted:
            raise RuntimeError(f"could not generate an acceptable {role_id} stem")

    manifest = {
        "schemaVersion": 1,
        "generator": args.model,
        "systemPrompt": SYSTEM_PROMPT,
        "spec": spec,
        "roles": records,
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
