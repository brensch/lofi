# Procedural Arrangement

## Goal

The boxes form a distributed generative arranger. They render realistic
one-shot samples from shared compact musical instructions instead of playing
copies of stored songs or stem loops.

The invariant is:

```text
audible part = f(seed, mesh roster, phrase, role, progression, mesh time)
```

Every device computes the same music locally. No notes or audio stream over the
radio.

## Timescales

The shared seed selects the long-lived progression, groove signature, motif
family, and sample variants. An arrangement phrase lasts eight bars. At each
boundary, the sorted mesh roster and phrase number choose one new feature and
one spotlight role deterministically.

The active parameter window evolves:

- kick pattern and drum fills;
- hat density, swing, and open hats;
- bass rhythm, octave, and walking movement;
- chord density and voicing color;
- melody activity and motif variation;
- dust, texture character, and progression reseeding.

Discrete changes land at the shared phrase boundary. All event times remain
functions of the shared transport.

## Roles

- `PULSE`: sampled kick
- `POCKET`: sampled snare, hats, and ghost hits
- `LOW`: root-tagged bass samples sequenced against the progression
- `COLOR`: root-tagged keys samples voicing the progression
- `MOTIF`: root-tagged lead samples playing scale-degree phrases

One box plays all roles. Two split them. Larger rosters spread the five jobs
while keeping every layer covered. Each physical box remains useful as a local
mono speaker and does not render an entire duplicate mix.

## Compatibility

All pitched roles share one generated progression. Bass derives from its chord
roots and chord tones, keys use non-crossing voicings, and melody degrees resolve
through the progression's key and mode. A feature cannot insert an unrelated
sample performance or free-running musical clock.

Future call/answer fragments must carry explicit harmonic, rhythmic, range, and
cadence compatibility metadata. They may combine only through offline-built
successor indexes and must be re-rendered for QA.

## Display

The device display exposes operational state: role, codename, next codename,
beat-based phrase countdown, sync quality, and peer count. Internal seeds and
literal feature names remain implementation details.

See [Music Engine](MUSIC_ENGINE.md) and
[Symbolic Music and Sample Pipeline](SYMBOLIC_MUSIC_PIPELINE.md).
