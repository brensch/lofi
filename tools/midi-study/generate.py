#!/usr/bin/env python3
"""Generate a reproducible ten-piece text-to-MIDI study with MIDI-LLM."""

from __future__ import annotations

import argparse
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
DEFAULT_MODEL_REPO = Path.home() / ".cache/lofi-tools/MIDI-LLM"
DEFAULT_OUTPUT = ROOT / "target" / "midi-study" / "generated"
LLAMA_VOCAB_SIZE = 128_256
MIDI_BOS_ID = 55_026
SYSTEM_PROMPT = "You are a world-class composer. Please compose some music according to the following description: "
KNOWN_ARRANGEMENT_SEEDS = (2_017_407, 29_033, 3_017_410, 1_029_036)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def midi_summary(path: Path) -> dict[str, object]:
    midi = pretty_midi.PrettyMIDI(str(path))
    instruments = []
    for instrument in midi.instruments:
        if not instrument.notes:
            continue
        instruments.append({
            "program": int(instrument.program),
            "isDrum": instrument.is_drum,
            "name": instrument.name,
            "notes": int(len(instrument.notes)),
            "pitchMin": int(min(note.pitch for note in instrument.notes)),
            "pitchMax": int(max(note.pitch for note in instrument.notes)),
            "polyphonicOnsets": int(sum(
                1 for count in __import__("collections").Counter(round(note.start / 0.025) for note in instrument.notes).values()
                if count >= 3
            )),
        })
    non_drum_notes = sum(item["notes"] for item in instruments if not item["isDrum"])
    drum_notes = sum(item["notes"] for item in instruments if item["isDrum"])
    return {
        "durationSeconds": round(midi.get_end_time(), 3),
        "instrumentCount": len(instruments),
        "noteCount": sum(item["notes"] for item in instruments),
        "nonDrumNoteCount": non_drum_notes,
        "drumNoteCount": drum_notes,
        "instruments": instruments,
    }


def usable(summary: dict[str, object], bpm: int) -> bool:
    tonal = [item for item in summary["instruments"] if not item["isDrum"]]
    bass = [item for item in tonal if 32 <= item["program"] <= 39 or item["pitchMax"] <= 50]
    upper = [item for item in tonal if item not in bass]
    harmony = [
        item for item in upper
        if item["program"] <= 31 and item["notes"] >= 24 and item["polyphonicOnsets"] >= 4
    ]
    return (
        summary["durationSeconds"] >= (16 * 60 / bpm) * 0.9
        and summary["noteCount"] >= 48
        and summary["nonDrumNoteCount"] >= 48
        and len(tonal) >= 2
        and sum(item["notes"] for item in bass) >= 8
        and sum(item["notes"] for item in upper) >= 24
        and any(item["pitchMax"] >= 55 for item in upper)
        and bool(harmony)
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompts", type=Path, default=Path(__file__).with_name("prompts.json"))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=2046)
    parser.add_argument("--temperature", type=float, default=1.02)
    parser.add_argument("--top-p", type=float, default=0.96)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-attempts", type=int, default=4)
    args = parser.parse_args()

    sys.path.insert(0, str(DEFAULT_MODEL_REPO))
    from midi_llm.utils import save_generation

    prompts = json.loads(args.prompts.read_text())
    if args.limit is not None:
        prompts = prompts[:args.limit]
    args.output.mkdir(parents=True, exist_ok=True)
    manifest_path = args.output / "manifest.json"
    existing_records = {}
    if manifest_path.exists():
        existing_manifest = json.loads(manifest_path.read_text())
        existing_records = {
            record["id"]: record
            for record in existing_manifest.get("candidates", [])
            if isinstance(record, dict) and "id" in record
        }

    tokenizer = AutoTokenizer.from_pretrained(args.model, pad_token="<|eot_id|>")
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        dtype=torch.bfloat16,
        trust_remote_code=True,
        attn_implementation="sdpa",
    ).to("cuda").eval()

    records = []
    for index, spec in enumerate(prompts, 1):
        existing = existing_records.get(spec["id"])
        if existing:
            existing_path = args.output / existing.get("midi", "")
            if (
                existing.get("prompt") == spec["prompt"]
                and existing.get("maxTokens", 0) >= args.max_tokens
                and existing_path.is_file()
                and usable(midi_summary(existing_path), int(spec["bpm"]))
            ):
                records.append(existing)
                print(f"[{index}/{len(prompts)}] reusing {spec['id']}", flush=True)
                continue

        started = time.time()
        output_dir = args.output / spec["id"]
        full_prompt = SYSTEM_PROMPT + spec["prompt"] + " "
        input_ids = tokenizer(full_prompt, return_tensors="pt", padding=False)["input_ids"]
        midi_bos = torch.tensor([[MIDI_BOS_ID + LLAMA_VOCAB_SIZE]])
        input_ids = torch.cat([input_ids, midi_bos], dim=1).to("cuda")

        success = False
        used_seed = spec["seed"]
        accepted_path = output_dir / "source.mid"
        retry_seeds = [spec["seed"], *(
            seed for seed in KNOWN_ARRANGEMENT_SEEDS if seed != spec["seed"]
        )]
        for attempt in range(args.max_attempts):
            used_seed = retry_seeds[attempt]
            attempt_dir = output_dir / f"attempt_{attempt + 1}"
            attempt_path = attempt_dir / "gen_1.mid"
            if (
                attempt_path.is_file()
                and (attempt_dir / "prompt.txt").is_file()
                and (attempt_dir / "prompt.txt").read_text() == spec["prompt"]
            ):
                previous_summary = midi_summary(attempt_path)
                if usable(previous_summary, int(spec["bpm"])):
                    shutil.copy2(attempt_path, accepted_path)
                    success = True
                    print(f"  reusing accepted attempt {attempt + 1} for {spec['id']}", flush=True)
                    break
                print(f"  skipping rejected attempt {attempt + 1} for {spec['id']}", flush=True)
                continue
            torch.manual_seed(used_seed)
            with torch.inference_mode():
                output = model.generate(
                    input_ids=input_ids,
                    do_sample=True,
                    max_new_tokens=args.max_tokens,
                    temperature=args.temperature,
                    top_p=args.top_p,
                    num_return_sequences=1,
                    pad_token_id=tokenizer.pad_token_id,
                )[0, input_ids.shape[1]:]
            tokens = (output - LLAMA_VOCAB_SIZE).cpu().tolist()
            success = save_generation(
                tokens=tokens,
                prompt=spec["prompt"],
                output_dir=attempt_dir,
                generation_idx=1,
                synthesize=False,
            )
            summary = midi_summary(attempt_path) if success else None
            if success and summary is not None and usable(summary, int(spec["bpm"])):
                shutil.copy2(attempt_path, accepted_path)
                break
            reason = json.dumps(summary, separators=(",", ":")) if summary else "invalid MIDI"
            print(f"  rejected attempt {attempt + 1}: {reason}", flush=True)
            success = False
        if not success:
            raise RuntimeError(
                f"MIDI-LLM failed {args.max_attempts} attempts for {spec['id']}"
            )

        midi_path = accepted_path
        record = {
            **spec,
            "model": args.model,
            "seed": used_seed,
            "temperature": args.temperature,
            "topP": args.top_p,
            "maxTokens": args.max_tokens,
            "midi": str(midi_path.relative_to(args.output)),
            "midiSha256": sha256(midi_path),
            "generationSeconds": round(time.time() - started, 3),
            **midi_summary(midi_path),
        }
        records.append(record)
        print(json.dumps({"index": index, "id": spec["id"], **midi_summary(midi_path)}), flush=True)

        partial_manifest = {
            "schemaVersion": 1,
            "generator": DEFAULT_MODEL,
            "systemPrompt": SYSTEM_PROMPT,
            "candidates": records,
        }
        manifest_path.write_text(json.dumps(partial_manifest, indent=2) + "\n")

    manifest = {
        "schemaVersion": 1,
        "generator": DEFAULT_MODEL,
        "systemPrompt": SYSTEM_PROMPT,
        "candidates": records,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
