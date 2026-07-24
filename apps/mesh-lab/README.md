# Mesh Lab

The browser research application for developing and demonstrating Lofi Mesh.
It is a Vite + React + TypeScript app, but React never renders audio or
simulates device behavior.

## Boundaries

- `src/components`: research UI and controls.
- `src/hooks/useMeshAudio.ts`: typed browser audio lifecycle and command bridge.
- `src/types/mesh.ts`: main-thread/worklet message contract.
- `src/audio/mesh-worklet.js`: realtime multi-instance host, packet substrate,
  and listener-side mix.
- `crates/lofi-web`: raw `no_std` ABI instantiated once per virtual device.
- `crates/lofi-app`: actual device behavior shared with firmware.

Each virtual module owns a distinct WASM instance and communicates only by
encoded mesh frames copied through the worklet's fixed packet pool. The React
main thread receives telemetry at 10 Hz and cannot block the audio callback.

The `/judge` route is a blinded, fixed ten-candidate text-to-MIDI preference
study. A single `AudioContext` plays pre-rendered eight-bar files and explicitly
disconnects each source before advancing. Votes persist locally first and are
then appended by the Vite server to the ignored
`target/listening-study/judgements.jsonl` dataset. See
[`docs/LISTENING_STUDY.md`](../../docs/LISTENING_STUDY.md).

The `/proof` route is a beat-synchronized arrangement lab. It lazily decodes
only the active and pending stem variants, starts every role from one
`AudioContext` epoch, and schedules channel changes on bar boundaries. Theme
changes use the next eight-bar boundary.

## Commands

From the repository root:

```sh
npm install
npm run dev
npm run check:web
npm run build:web
```

`predev` and `prebuild` compile `lofi-web` for `wasm32-unknown-unknown` and copy
the generated module into Vite's ignored `public/` staging directory.

## Build identity

Every served code deployment must bump `APP_VERSION` in `src/version.ts` and
`WORKLET_VERSION` in `src/audio/mesh-worklet.js`. The version check runs before
development and optimized builds, while the browser handshake rejects a stale
processor. The active version is visible in both application headers.
