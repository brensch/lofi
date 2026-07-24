# Symbolic Music and Sample Pipeline

## Decision

The runtime stores performances as compact musical sequences and renders them
through short, high-fidelity instrument samples. Generated songs, four-bar
stems, and other rendered musical passages remain offline research references
rather than embedded runtime audio.

"Sample based" means reusable one-shots such as one piano note, bass note, kick,
snare, or guitar pluck. It does not mean a recording of the composition. The
composition is data equivalent to sheet music:

```text
shared progression + note sequence + sample bank + arrangement = audible music
```

This preserves the realistic attack and body of recorded instruments while
allowing tens of thousands of melodies to fit in flash.

## Why The Runtime Diverged

The first note-level renderer paired independently harvested fragments. Its
timing was synchronized, but the fragments did not share a reliable harmonic or
performance contract and sounded disconnected. Full four-bar separated stems
immediately sounded more coherent, so they were promoted into the runtime as a
short-term audio-quality fix.

That was the wrong architectural response. It replaced a composition problem
with stored recordings, reduced selection to a few source loops, consumed most
of the content partition, and left the symbolic motif catalogue unused. The
correct fix is to make all scheduled notes derive from one progression and to
improve the multisample bank and transcription gates.

## Runtime Contract

Every device derives the same music from shared deterministic state:

```text
output = f(seed, mesh tick, progression, sequence, role, sample catalogue)
```

The runtime contains:

- short drum and pitched instrument one-shots;
- root pitch and instrument metadata for each pitched sample;
- deterministic chord progressions and voice leading;
- compact bass, chord, melody, and rhythm sequences;
- arrangement rules that decide which role is active and how it evolves.

It contains no generated mix, stem loop, MIDI parser, model, filesystem, or
allocator. MIDI is an offline interchange format only. Firmware reads the
smaller packed sequence representation directly from flash.

## Sequence Format

The first transcription format uses an 8-byte phrase header and five logical
bytes per event:

| Field | Range | Purpose |
| --- | --- | --- |
| `step` | `0..63` | nearest sixteenth in a four-bar phrase |
| `degree` | signed | diatonic degree relative to the shared tonic |
| `duration_steps` | `1..31` | note length |
| `velocity` | `1..127` | dynamic contour |
| `offset_ticks` | `-12..12` | microtiming at 96 ticks per beat |

The review representation also retains source MIDI pitch and snapping error.
Those provenance fields do not need to enter the packed runtime. Articulation and chord-relative
pitch can be added before the binary format is frozen.

At an average of 16 events, a phrase is 88 bytes. Ten thousand independently
stored phrases occupy about 860 KiB. Factoring two-bar calls, answers, pickups,
and cadences produces many more selectable phrases for less storage.

## Sample Fidelity

Pitch shifting cannot make one recording cover an entire keyboard convincingly.
Each tonal instrument family should therefore be a small multisample set:

- roots spaced closely enough to keep normal transposition within roughly three
  semitones;
- at least soft and normal velocity layers where attack character changes;
- isolated notes with clean attacks, useful releases, and no backing-part bleed;
- stable loudness, root-pitch confidence, and instrument-family metadata;
- a bounded number of alternate articulations selected deterministically.

The existing root table already provides constant-time nearest-sample lookup.
Better source samples improve fidelity without changing sequence storage.

## Audio-To-Sequence Pipeline

Generated music can be decomposed into sequences, but transcription is
probabilistic and must remain an offline reviewed operation:

1. Generate a constrained instrumental reference with recorded prompt, seed,
   BPM, key, mode, progression, and rights metadata.
2. Separate drums, bass, guitar/lead, piano/keys, other, and vocals with Demucs.
3. Reject vocals, clipping, weak stems, tempo instability, and obvious bleed.
4. Run Basic Pitch on a separated tonal stem to obtain note onset, end, MIDI
   pitch, and amplitude estimates.
5. Sweep Basic Pitch onset, frame, minimum-length, frequency, and melodia
   settings after one shared model-inference pass.
6. Preserve absolute MIDI, chromatic notes, overlapping notes, duration,
   velocity, and a signed 1/96-beat timing offset in the candidate data.
7. Store scale or chord-relative degree only as analysis metadata. Never reject
   or rewrite a note merely because it is outside the declared scale.
8. Resynthesize every compact candidate with a stable neutral timbre and score
   time-local chroma, global pitch-class content, and onset F1 against the
   generated stem.
9. Render the winner through the actual packed device samples and create a
   generated-song versus reconstructed-song A/B file.
10. Reject weak similarity, implausible range or density, and near-duplicate
    contours, then collect human judgement before packing.

`tools/content-forge/transcribe.py` provides direct configurable transcription.
`tune_transcription.py` performs the round-trip parameter search, while
`roundtrip.py` renders and compares the compact sequence. `forge.py` runs the
tuned path after a reference passes stem-level validation. Transcription output
is not promoted automatically into the bundled phrase bank.

## Compatibility And Permutations

Fragments may combine only across explicit musical contracts. A phrase or cell
must declare its mode/progression family, harmonic rhythm, register, density,
entry degree, exit degree, and cadence type. Offline tooling builds bounded
successor indexes from those fields.

Safe factorization boundaries are:

- two-bar call plus two-bar answer;
- phrase plus optional pickup or cadence;
- note sequence plus compatible instrument family;
- progression plus sequences validated against that progression family;
- groove signature plus arrangements that preserve its pocket.

Rhythm and pitch should not be shuffled independently without revalidation.
Nominal combinations are not enough: interval n-grams, rhythmic distance,
contour, cadence, register, and rendered-audio similarity must prevent thousands
of technically different but perceptually identical phrases.

## Throughput Architecture

The current forge is serial and rebuilds the complete pack after every accepted
reference. A high-throughput research pipeline should use resumable stage records and
bounded queues:

```text
plan -> generate -> separate -> transcribe -> normalize -> score -> review -> pack
```

- Submit multiple ACE tasks and benchmark native batches of 2 and 4.
- Time-slice ACE and Demucs on one GPU; do not let both exhaust VRAM together.
- Batch multiple tracks through one Demucs model load.
- Run independent CPU transcription and scoring jobs in a process pool.
- Cache every stage by source hash and tool version.
- Extract every valid four-bar window instead of only the first four bars.
- Build a release pack once per reviewed batch, never after each generation.

Symbolic mutation is much cheaper than audio generation. ACE references should
supply musical source material and timbral targets; thousands of validated
variations can then be produced from reviewed cells without another model render.

## Catalogue Gates

A phrase may enter the bundled catalogue only when:

- its source, model, prompt, seed, and known licence status are recorded;
- the transcription can be inspected alongside its reference audio;
- its tuned settings beat or match the recorded Basic Pitch baseline;
- its neutral and device reconstructions pass the round-trip similarity gates;
- its pitches satisfy the declared harmonic contract;
- its rendered timing and boundaries are click-free;
- it is sufficiently distinct from the accepted bank;
- it passes the actual browser/WASM audio path;
- a human approves both the phrase and its sample-family rendering.

This hobby project may use any locally available music as an offline study
source. Source and licence metadata remain attached for reproducibility, and
redistribution is limited to material whose licence permits it.
