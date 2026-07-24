# Content Forge

The content forge is an offline composition, transcription, and sample-curation
pipeline. Generated songs are references, not runtime assets.

```text
prompt -> reference mix -> separated stems -> notes -> reviewed sequences
                                      \-> isolated one-shots -> sample pack
```

The current unattended command is:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/forge.py --start-server --count 4
```

For each run it records theme metadata, generates with ACE-Step, separates with
Demucs, applies stem-level quality gates, and tunes Basic Pitch against an audio
round trip. Each of 36 decoder settings is resynthesized from the compact note
format and scored against the generated stem. The winner is written to
`melody-sequences.json` and `melody.mid`.

Run transcription directly with:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/transcribe.py path/to/guitar.wav \
  --bpm 80 --key G --mode Major --source-id example \
  --output target/example-melodies.json
```

Tune a completed generation and produce its comparison audio with:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/tune_transcription.py \
  target/content-forge/runs/planned-theme-b
```

The round-trip artifacts are written below the run:

- `transcription-tuning.json`: every tested setting and objective score;
- `roundtrip/report.json`: pitch-class, time-local pitch, and onset similarity;
- `roundtrip/stem-ab.wav`: generated stem, neutral note render, device render;
- `roundtrip/mix-ab.wav`: generated song, neutral hybrid, device hybrid;
- `roundtrip/notes-device.wav`: the compact notes through the bundled sample pack.

The neutral renderer isolates transcription quality from sample quality. The
device renderer uses `assets/content/catalog.pack`, exposing losses introduced
by the actual embedded instrument material. The forge fails the run when the
winning transcription misses the round-trip thresholds.

Build an eight-bar reconstruction containing no copied source-track passage:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/full_reconstruct.py \
  target/content-forge/runs/planned-theme-b
```

This detects the key and bar-level chords, applies minimum-motion jazz voicings,
collapses octave/harmonic melody duplicates, constrains bass notes to chord
tones, classifies drum onsets, and renders every role from short packed
one-shots. `original-vs-symbolic.wav` is an honest sequential A/B; the symbolic
half contains no original mix or stem passage.

`harvest.py` now packs only short drum and pitched instrument one-shots. It
does not put bass, melody, harmony, texture, or drum loops into the runtime
catalogue.

The workstation dependencies are not firmware dependencies. Transcriptions and
generated audio are never promoted into the phrase bank automatically: musical
QA, similarity checks, and human listening remain required. Source and licence
metadata are retained for reproducibility; source audio remains local unless it
can be redistributed.

The high-throughput design is documented in
`docs/SYMBOLIC_MUSIC_PIPELINE.md`. The current forge remains serial pending
that queue/caching refactor.
