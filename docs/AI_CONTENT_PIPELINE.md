# AI-Assisted Content Pipeline

## Boundary

AI generation is an offline composition and sound-reference tool. It does
not run on the ESP32-S3, participate in real-time playback, or send notes/audio
over ESP-NOW. Generated songs and separated stems are local research material,
not embedded runtime assets.

```text
prompt + seed -> reference render -> separated stems
              -> transcription -> reviewed note sequences
              -> onset slicing -> reviewed one-shot sample pack
```

The runtime stores compact reviewed sequences and short instrument samples. See
[Symbolic Music and Sample Pipeline](SYMBOLIC_MUSIC_PIPELINE.md) for the binding
architecture and format.

## Current Development Material

The initial local references were generated with ACE-Step and separated with
Demucs. Their raw renders, stems, transcription reports, and analysis remain
under `target/` and are ignored by Git.

The bundled development sample pack contains 202 one-shots in 3.30 MiB:

- 103 transient-aligned kick, snare, and hat samples;
- 65 root-tagged bass notes;
- 24 root-tagged lead notes;
- 10 root-tagged keys notes;
- zero rendered bass, melody, harmony, texture, or drum loops.

The no_std runtime schedules those samples from a deterministic progression,
rhythm signatures, and scale-degree motifs. MIDI and Basic Pitch are offline
tools only.

## Generation And Transcription

The complete local reference loop is:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/forge.py --start-server --forever
```

Each run records its prompt, seed, key, mode, tempo, and progression; generates
through ACE-Step; separates six stems; checks clipping, vocals, and stem
activity; and runs a 36-way Basic Pitch decoder sweep on the separated lead
stem. Each candidate is rendered from its compact notes and compared with the
generated stem. The resulting `melody-sequences.json` retains absolute MIDI,
timing, duration, velocity, chromatic notes, overlapping notes, scale degree,
and scale-distance metadata.

The local run also retains standard MIDI, every tuning score, neutral and
device-sample reconstructions, and generated-versus-reconstructed A/B files.
This distinguishes transcription errors from losses caused by the embedded
sample set.

`harvest.py` slices and root-tags reusable one-shots. It does not store
rendered musical passages.

## Study Acceptance Gates

Before adding content to the research catalogue:

1. Record model, prompt, seed, source files, and known source/licence details so
   an experiment can be reproduced.
2. Reject vocals, clipping, broken separation, and samples containing
   backing-part bleed.
3. Reject transcription with weak round-trip pitch/onset similarity,
   implausible density or range, or unstable timing. Do not erase chromaticism
   or valid polyphony to make metadata agree with a declared scale.
4. Compare rhythm, interval contour, cadence, and rendered audio against the
   accepted bank to reject near duplicates.
5. Render the sequence through the actual browser AudioWorklet/WASM path.
6. Require technical, automated perceptual, and human listening approval.
7. Keep source material in ignored local workspaces unless its licence permits
   redistribution in the repository.

Generated output is never promoted automatically. Transcription is an estimate,
not proof of the intended notes.

## Growth Model

Growth comes primarily from compact reviewed musical cells rather than more
audio. Two-bar calls, answers, pickups, and cadences combine through explicit
mode, progression, range, rhythm, and cadence compatibility indexes. Small
multisample families provide realistic timbre while sequence data supplies
large melodic variety.
