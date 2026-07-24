# Embedded Content Pack

`catalog.pack` contains fixed metadata indexes followed by 22.05 kHz mono G.711
mu-law one-shot audio. `lofi-core` parses it directly from flash/WASM read-only
memory without allocation.

The current 3.30 MiB development pack contains 202 accepted one-shots from four
locally generated instrumental references and one original CC0 multitrack
construction kit:

- 39 kicks, 31 snares, and 33 hats;
- 65 root-tagged bass notes;
- 24 root-tagged lead notes;
- 10 root-tagged keys notes;
- no rendered drum, bass, melody, harmony, or texture loops.

The runtime schedules pitched notes against one deterministic progression and
uses the constant-time root index to choose a nearby recording before applying a
small playback-rate correction. Musical phrases are compact sequence data, not
audio in this pack.

Known sources and transformations are recorded in `catalog.sources.json` for
reproducibility. This hobby project may use locally available material for
study regardless of licence, but source audio remains in ignored workspaces and
is redistributed only when its licence permits it. Bleed and isolation review
remain sound-quality checks.

Rebuild a working one-shot catalogue with:

```sh
~/.cache/lofi-tools/audio-analysis/.venv/bin/python \
  tools/content-forge/forge.py --rebuild-only
```

Rebuilding means replacing this binary with a reviewed generated pack, updating
its SHA-256 in `catalog.sources.json`, then running the Rust, WASM, browser-path,
and listening QA suites.
