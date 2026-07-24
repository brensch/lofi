# Listen QA

## Current Verdict

**Symbolic sample-sequenced candidate: automated and human approval pending.**

The previous measurements in this document applied to the retired
source-coherent stem-loop renderer. They do not transfer to the new runtime.
Removing rendered compositions is an architectural correction, but it also
changes every tonal voice and therefore requires a fresh listening baseline.

That failure reshaped the QA philosophy: classifier probability is no longer
treated as evidence of quality. The symbolic engine is instead gated by
instruments that measure craft directly — property gates over the exact
symbolic score, and audio features compared against approved references. See
[Symbolic engine QA](#symbolic-engine-qa) below.

**Symbolic engine status (2026-07-23 overnight sweep): 48 seeds, 13 pass
every property gate and craft window through the exact browser path. Human
approval: pending.** The best candidate (seed 6) measures *closer to the
approved production envelope than any loop-engine render* (corpus distance
0.57 vs 0.62/0.80/1.16), every survivor locks the four-bar repetition
stripe at 16 beats, and the loop engine itself fails the structure windows
on two of its three scenes. Render cost is ~4 % of the realtime budget for
a three-module worklet. The `/judge` deck now alternates eight gated
symbolic candidates against the twelve loop profiles, blind. Full sweep
detail: [docs/reports/2026-07-23-symbolic-overnight.md](reports/2026-07-23-symbolic-overnight.md).

The current candidate uses source-coherent, grid-conformed stem scenes,
transient-bounded drum hits, and deterministic eight-bar phrase evolution. On
2026-07-16, seeds `0`, `1`, and `2` were each rendered for 96 seconds with five
modules through the real `mesh-worklet.js` and `lofi_web.wasm` path. This covers
the complete four-phrase macro arc.

- bounded levels, headroom, clipping, and stereo balance;
- exact mesh-aligned onsets and phrase changes;
- stable bass level with acceptable high-frequency content;
- natural multisample pitch shifts and release tails;
- absence of stem bleed inside isolated one-shots;
- distinct melodic contours across selectable signatures;
- musical evolution across the complete four-phrase arc;
- human preference against the retired stem-loop baseline.

## Symbolic engine QA

The symbolic composer is inspectable without ears, so its gates run in the
symbolic domain first and the audio domain second:

```sh
# 1. The exact score as data: every note, velocity, and micro-delay.
cargo run -p lofi-core --example score_dump -- <seed> 4 78000 > score.jsonl

# 2. Property gates that name the failing bar and lane: backbeat integrity,
#    chord-root basslines, diatonic approach tones, rest ratios, register
#    separation, phrase evolution, pocket bounds, repitch limits.
tools/listen-qa/symbolic_gates.py score.jsonl

# 3. The browser-path render, measured: swing, rest ratio, scale consistency,
#    band balance, four-bar repetition stripe, beat novelty — plus a visual
#    report (mel spectrogram, self-similarity matrix, chromagram, onsets).
tools/listen-qa/scorecard.py analyze mix.wav --bpm 78 --out report/

# 4. Distance from the approved-reference corpus, and craft windows.
tools/listen-qa/scorecard.py compare report/features.json corpus.json

# The overnight driver runs all of the above per seed and ranks survivors.
tools/listen-qa/candidates.py --seeds 0,1,2,... --corpus corpus.json
```

A symbolic candidate reaches the judge deck only when the property gates all
hold, every craft window is met, and its corpus distance is comparable to the
loop engine's own renders. Human listening on `/judge` remains the final
authority; the deck now runs both engines blind, alternating between them.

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
