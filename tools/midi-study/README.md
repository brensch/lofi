# MIDI Study

This workstation-only experiment generates ten independent symbolic pieces with
MIDI-LLM. Raw MIDI, generation parameters, prompts, seeds, and hashes remain in
`target/midi-study/generated/`. The browser study receives separately rendered
eight-bar audio candidates and keeps the candidate identity blinded while the
listener votes.

Generate the source corpus with:

```sh
PYTHONPATH=~/.cache/lofi-tools/MIDI-LLM \
  ~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/midi-study/generate.py
```

The model and tokenizer are downloaded from
`slseanwu/MIDI-LLM_Llama-3.2-1B`. The model repository and Python environment
remain outside this repository.

Generation is resumable. A candidate is only accepted when it contains a real
bass part plus enough upper-register material for harmony and melody. Rejected
attempts remain alongside the accepted `source.mid` for diagnosis. The prompts
ask the model to prioritize the tonal ensemble because its event stream is
track-serial and a dense drum performance can otherwise consume the context
window before the score reaches the chordal parts.

Render the accepted corpus with:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/midi-study/render.py
```

The renderer does not use a General MIDI synth. It keeps the model's unquantized
note timing, adds deterministic performance dynamics and articulation, selects a
single bass/chord/lead arrangement, and plays it through the jRhodes3c, VSCO 2
Community Edition, and Salamander Drumkit SFZ libraries. Percussion is generated
by the renderer at the requested BPM so it cannot drift with or starve the
model's tonal event stream. The final ten OGGs, expressive performance MIDIs,
hashes, and browser manifest are written to
`apps/mesh-lab/public/midi-study/`; untouched model MIDIs remain under `target/`.

The listening route is `/judge`. Candidate names and prompts stay hidden until
after the study so ratings measure the sound rather than the brief.

`qa.py` checks all ten published candidates for source/audio uniqueness, target
key adherence, duration, level, dropouts, clipping, and pairwise pitch-class
similarity. It writes its complete report to `target/midi-study/qa.json`.
Pass `--clap` to add workstation-only lo-fi, robotic-MIDI, out-of-tune, and
disconnected-note semantic gates.

The complete browser lifecycle check plays one candidate to completion, verifies
source/gain disposal and context suspension/close, captures desktop and mobile
screenshots, and rejects horizontal mobile overflow:

```sh
node tools/listen-qa/audit-corpus-player.mjs
```
