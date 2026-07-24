# Project Scope

## Purpose

Lofi is a noncommercial hobby and educational project. It is a place to study
embedded audio, deterministic music systems, browser-hosted WebAssembly, and
leaderless clock synchronization. There is no sales, pricing, manufacturing,
or launch plan.

## Experimental Device

Each possible physical node is a small standalone lo-fi groovebox:

- ESP32-S3 N16R8 as the first hardware target;
- no_std Rust firmware;
- a start/stop button and small LCD panel;
- a built-in speaker path and external I2S DAC;
- local deterministic audio generation;
- ESP-NOW mesh synchronization with other nodes.

The firmware boundary should remain portable enough that future experiments can
swap the chip, display, DAC, buttons, and speaker driver without rewriting the
musical core.

## Musical Direction

The system should generate continually evolving lo-fi grooves, not fixed loops.
Nodes share enough deterministic state to remain coherent:

- transport: playing, BPM, song zero, and ticks per beat;
- groove state: seed, mode, section, density, swing, and variation;
- role map: which node handles drums, bass, chords, melody, texture, or effects;
- future scheduled events: drops, section changes, seed changes, and call/response.

Dense real-time musical choices remain local. Network messages mostly schedule
future intentions.

## Interaction Experiment

Local input should feel immediate. If someone presses start/stop or triggers a
call, that node responds locally now while other nodes receive a scheduled
response on the shared timeline. Actions are absolute and idempotent so late or
lossy nodes can recover from the next state packet.

## Simulator

The browser simulator is the main design lab. It can add or remove virtual
devices, vary clock drift and network conditions, inspect displays, listen in
real time, and render repeatable WAV files. The CLI renderer, browser WASM
modules, and eventual hardware share the same device runtime; JavaScript only
models the radio substrate and monitoring environment.
