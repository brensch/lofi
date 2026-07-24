# Listen QA

## Current Verdict

**Symbolic sample-sequenced candidate: automated and human approval pending.**

The previous measurements in this document applied to the retired
source-coherent stem-loop renderer. They do not transfer to the new runtime.
Removing rendered compositions is an architectural correction, but it also
changes every tonal voice and therefore requires a fresh listening baseline.

The current candidate renders drums, bass, chord voicings, and melodies from
short one-shots. All pitched events derive from one progression. The first
required QA pass must establish:

- bounded levels, headroom, clipping, and stereo balance;
- exact mesh-aligned onsets and phrase changes;
- stable bass level with acceptable high-frequency content;
- natural multisample pitch shifts and release tails;
- absence of stem bleed inside isolated one-shots;
- distinct melodic contours across selectable signatures;
- musical evolution across the complete four-phrase arc;
- human preference against the retired stem-loop baseline.

## Reproduction

```sh
tools/listen-qa/iterate.sh

# Include the workstation-only CLAP and Audiobox gates.
LISTEN_QA_MODELS=1 tools/listen-qa/iterate.sh
```

The loop rebuilds WASM, renders selectable seeds through the actual
AudioWorklet path, renders isolated roles, and runs technical gates. It does not
approximate the mesh, WASM, panning, gain ramps, or listener mix.

The judgement page at `/judge` remains the human gate. Candidate metadata must
identify the sequence/motif and sample family so feedback can distinguish a
composition problem from a timbre problem.

## Decision Rules

A candidate fails when any hard audio check fails, CLAP positive lo-fi
probability is below 55%, or Audiobox Aesthetics predicts content enjoyment or
production quality below 7/10. Technical QA also rejects a full-arc render with
no meaningful phrase-level change.

Automated genre and quality scores are supporting signals only. Human rejection
overrides them, and prior model scores cannot approve a changed renderer.

CLAP and Audiobox are workstation-only dependencies and are not linked into the app
or firmware. See [Symbolic Music and Sample Pipeline](SYMBOLIC_MUSIC_PIPELINE.md)
for transcription and content acceptance gates.
