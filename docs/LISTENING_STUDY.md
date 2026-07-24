# Listening Study

The browser route `/judge` runs a blinded binary preference study against a
fixed corpus of ten text-to-MIDI compositions. Each model score is rendered
through velocity-layered sampled instruments with expressive timing, a
tempo-locked drum pocket, and restrained lo-fi processing. Every candidate is
exactly eight bars at the tempo in its brief.

## Trial Flow

1. Start the candidate and listen to all eight bars.
2. Pause or resume without changing musical elapsed time.
3. After completion, optionally select positive and problem tags or add a note.
4. Submit the cross or tick. The next candidate starts immediately.
5. Replay is allowed and recorded; voting remains unavailable until a complete
   playback has finished.

The study owns one lazily created `AudioContext`. Each trial creates one buffer
source and gain node, fades its boundaries, then stops and disconnects both.
Only two decoded buffers may remain cached. Completion suspends the context;
page teardown closes it and clears the cache.

The **Copy debug** action captures the active release and candidate, audio
context, player graph, progress state, and counts for sources, buffers, gains,
context resumes, suspends, and teardown. It copies a formatted JSON report
suitable for attaching to a playback issue.

Candidates come from a shuffled, curated profile deck spanning **both music
engines**: loop-scene candidates and symbolic-composer candidates that passed
every property gate and craft window in the overnight sweep
(`tools/listen-qa/candidates.py`). Symbolic profiles share one contrast group,
so consecutive trials always cross between the engines — every session is a
blind head-to-head. `node tools/judgement-report.mjs` reports the per-engine
like rates. Catalog analysis groups the two perceptually similar 80 BPM loop
sources together, so consecutive trials must also cross between that group and
the distinct 72 BPM source as well as changing rhythmic family. Across the deck, the engine compares half-time, double and
sparse hats, open-hat pockets, kick variants, fills, swing, tone profiles,
groove signatures, sampled bass-walk spotlights, and arrangement phases. The UI
hides seed and profile data before the vote to avoid expectation bias.

## Records

The browser writes every vote to local storage before attempting the network.
It POSTs the same record to `/api/judgements`, where the Vite development or
preview server validates and appends it to:

```text
target/listening-study/judgements.jsonl
```

Record IDs are idempotent. Retrying after a lost response cannot duplicate a
vote. Pending local records retry when the page next opens, and the Export
button provides a JSON backup.

Each record includes the build revision, engine, seed, profile ID, source
slot, starting phrase, tempo, sample rate, sequence, module count, duration,
verdict, tags, note, replay count, decision time, and actual listening
duration. For symbolic-source candidates the record also carries the corpus and
asset IDs, generator, and MIDI hash. Build revision, engine, seed, starting
phrase, and tempo reproduce a candidate from the matching catalogue and engine
source; the corpus manifest and MIDI hash identify the exact symbolic source and
sampled render.

## Analysis

Summarize the local dataset from the repository root:

```sh
node tools/judgement-report.mjs
node tools/judgement-report.mjs target/listening-study/judgements.jsonl midi-llm-lofi-v1
```

The report deduplicates by record ID and shows like rate, tag signal, liked and
disliked seeds, replay volume, and notes. Automated genre and quality scores can
later be joined by seed, but they must not be shown before the human vote.
