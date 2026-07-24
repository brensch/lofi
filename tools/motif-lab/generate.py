#!/usr/bin/env python3
"""Generate multiple seeded arrangements around one immutable MIDI motif."""

from __future__ import annotations

import argparse
import json
import secrets
from pathlib import Path

from arrange import VIBES, arrange, load_motif, motif_midi, motif_signature
from render import render, render_neutral


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("motif", type=Path)
    parser.add_argument("--output", type=Path, default=Path("target/motif-lab"))
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()

    seed = args.seed if args.seed is not None else secrets.randbits(32)
    events, source_bpm = load_motif(args.motif)
    signature = motif_signature(events)
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "source": str(args.motif),
        "source_bpm": source_bpm,
        "seed": seed,
        "motif_signature": signature,
        "variants": [],
    }

    preview_midi = args.output / "00-fixed-motif.mid"
    preview_audio = args.output / "00-fixed-motif.wav"
    motif_midi(events).write(str(preview_midi))
    render_neutral(preview_midi, preview_audio)
    manifest["preview"] = {"midi": preview_midi.name, "audio": preview_audio.name, "bpm": 76}

    for index, vibe in enumerate(VIBES, start=1):
        variant_seed = (seed + index * 0x9E3779B1) & 0xFFFFFFFF
        midi, metadata = arrange(events, vibe, variant_seed)
        if tuple(tuple(item) for item in metadata["motif_signature"]) != signature:
            raise RuntimeError(f"{vibe.name} changed the source motif")
        stem = f"{index:02d}-{vibe.name}"
        midi_path = args.output / f"{stem}.mid"
        wav_path = args.output / f"{stem}.wav"
        midi.write(str(midi_path))
        render(midi_path, wav_path, vibe, variant_seed)
        manifest["variants"].append(metadata | {"midi": midi_path.name, "audio": wav_path.name})
        print(f"{stem}: {metadata['bpm']} BPM, seed {variant_seed}")

    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"master seed: {seed}")


if __name__ == "__main__":
    main()
