# Motif Lab

Motif Lab keeps one source MIDI performance fixed while generating five seeded
arrangements around it. Pitch, onset, and duration events in the `FIXED MOTIF`
track are identical in every result. Tempo, instrument palette, bass movement,
drum pocket, and offline tape processing vary by seed.

## Jazz-standard production proof

`variant_proof.py` is the current listening path. It takes an eight-bar excerpt
of the public-domain lead sheet for **After You've Gone** and renders three
synchronized variants for every musical role. The browser can change melody,
keys, upright bass, drums, and texture independently without restarting the
loop. Individual changes land on a bar boundary; theme changes land on the next
eight-bar boundary.

The workstation dependencies remain outside the repository:

- [sfizz](https://github.com/sfztools/sfizz) in
  `~/.cache/lofi-tools/sfizz/`
- [jRhodes3c](https://github.com/sfzinstruments/jlearman.jRhodes3c) in
  `~/.cache/lofi-tools/jRhodes3c/`
- [VSCO 2 CE](https://github.com/sgossner/VSCO-2-CE) in
  `~/.cache/lofi-tools/VSCO-2-CE/`
- [Salamander Drumkit](https://github.com/endolith/Salamander-Drumkit) in
  `~/.cache/lofi-tools/Salamander-Drumkit/`
- `pretty_midi`, `numpy`, `scipy`, `soundfile`, and `pedalboard` in the audio
  analysis virtual environment

Render the fixed proof with:

```sh
PYTHONPATH=tools/motif-lab \
  ~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/motif-lab/variant_proof.py
```

The command also writes a 24-bit WAV, the dry/stem MIDI files, QA metadata, and
the exact seed under `target/motif-lab/standard-proof/`. Browser Ogg files are
generated output and remain ignored by Git.

Use the workstation audio environment:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/motif-lab/generate.py target/motif-lab/source.mid \
  --output target/motif-lab/run --seed 20260717
```

The renderer expects FluidSynth and a GeneralUser GS SoundFont. Override their
locations with `LOFI_FLUIDSYNTH` and `LOFI_SOUNDFONT`. These desktop dependencies
are only for listening experiments and are not linked into the no_std runtime.

Run the focused tests with:

```sh
PYTHONPATH=tools/motif-lab \
  ~/.cache/lofi-tools/audio-analysis/.venv/bin/python -m pytest \
  tools/motif-lab/test_arrange.py tools/motif-lab/test_standard_proof.py
```
