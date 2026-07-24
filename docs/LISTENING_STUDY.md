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

Candidates come from `public/midi-study/manifest.json` and are heard once in a
stable order. The ten prompts vary key, tempo, harmony, lead voice, and mood.
The UI exposes only sequence, bar count, and tempo before the vote; prompt,
candidate ID, seed, MIDI hash, and generator stay in the record without biasing
the listener.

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

Each record includes the corpus and asset IDs, generator and MIDI hash, build
revision, seed, tempo, sample rate, sequence, duration, verdict, tags, note,
replay count, decision time, and actual listening duration. The corpus manifest
and MIDI hash identify the exact symbolic source and sampled render.

## Analysis

Summarize the local dataset from the repository root:

```sh
node tools/judgement-report.mjs
node tools/judgement-report.mjs target/listening-study/judgements.jsonl midi-llm-lofi-v1
```

The report deduplicates by record ID and shows like rate, tag signal, liked and
disliked seeds, replay volume, and notes. Automated genre and quality scores can
later be joined by seed, but they must not be shown before the human vote.
