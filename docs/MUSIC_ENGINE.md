# Music Engine (loop scenes)

> **Status**: the loop engine documented here is no longer the product
> default. The audible path is the symbolic composer described in
> [Symbolic Music](SYMBOLIC_MUSIC.md); this engine remains selectable
> (`Engine::Loops`, `--engine loops`, judge-deck profiles) for blinded A/B
> listening studies against it.

## Contract

The loop engine plays coherent sampled scenes on a shared mesh timeline:

```text
audible output = f(seed, progression, sequence, assigned roles, mesh time)
```

No generated song or tonal stem loop is present in the bundled catalogue. MIDI
is an offline transcription interchange; the no_std runtime reads fixed musical
data and never parses a MIDI file.

## Composition

A shared seed selects a deterministic jazz-flavoured four-bar progression with
voice-led chords. All tonal roles derive their pitches from that progression:

- `Low` schedules root-tagged bass samples on a compact bass pattern;
- `Color` voices the active chord through root-tagged keys samples;
- `Motif` maps reviewed scale-degree events onto the progression and renders
  them through root-tagged lead samples.

Each target pitch uses the catalogue's constant-time nearest-note table. Playback
rate performs only the remaining pitch correction, and deterministic tape warble
is applied as a small ratio adjustment. The runtime uses recorded instrument
attacks and bodies, never oscillator voices.

The current in-code motif bank contains six reviewed four-bar signatures. It is
the bootstrap representation for the packed phrase bank described in
[Symbolic Music and Sample Pipeline](SYMBOLIC_MUSIC_PIPELINE.md).

## Organic Evolution

`Arrangement` derives bounded parameters at every shared eight-bar boundary.
Those parameters change drum density, fills, bass movement, chord rhythm,
melody selection and activity, dust, and progression reseeding. Every device
computes the same arrangement from seed, phrase, and mesh roster.

The newest feature owns one spotlight role. Other roles remain supportive so
substantial evolution does not make every lane busy simultaneously. The browser
exposes the same phrase boundary as its beat countdown.

## Distributed Roles

The fixed role order is `Pulse`, `Pocket`, `Low`, `Color`, and `Motif`:

- `Pulse`: sampled kick pattern;
- `Pocket`: sampled snare, hats, and ghost hits;
- `Low`: sampled bass sequence;
- `Color`: sampled chord voicings;
- `Motif`: sampled melodic note sequence.

One module covers all roles. Two modules split all roles. Larger rosters spread
rhythm and tonal jobs while retaining complete global coverage. A box renders
only its assigned mono contribution; browser panning is monitor-only behavior.

## Timing

Every onset and sample age is derived statelessly from `Transport` and mesh
time. One bar is 384 ticks at 96 ticks per beat. Musical sequences use a
sixteenth-note grid plus bounded deterministic microtiming. A timing correction
cannot leave a hidden sample cursor out of sync because playback has no cursor.

The renderer performs bounded lookback for releases that began on earlier
steps. This preserves sample tails and their original pitch across chord
boundaries while keeping work and polyphony fixed.

## Audio Path

For each DMA/Web Audio block, `Device::render_audio`:

1. maps the local hardware clock to mesh time once;
2. resolves the shared arrangement and local role plan;
3. derives the active progression and patterns;
4. renders scheduled one-shots from flash-resident G.711 mu-law samples;
5. applies bass filtering, bounded saturation, vinyl air, and master low-pass;
6. converts to signed 16-bit PCM with fixed headroom.

The core is no_std, allocation-free, lock-free, and contains no filesystem,
network audio, decoder state, generated music loops, or workstation dependency.

## Content Policy

Short samples are reusable instrument material. Complete riffs, melody loops,
harmony loops, bass loops, and generated stems are prohibited from the runtime
pack. New melodies enter through offline transcription or authored symbolic
data, then pass harmonic, similarity, browser-render, and human-listening gates.

See [Symbolic Music and Sample Pipeline](SYMBOLIC_MUSIC_PIPELINE.md) for the
format, transcription workflow, storage model, and throughput roadmap.
