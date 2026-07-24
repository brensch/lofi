import { AudioLines, Pause, Play, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AppNavigation } from "../components/AppNavigation";
import { APP_VERSION, versionedAssetUrl } from "../version";

const CHANNELS = ["melody", "keys", "bass", "drums", "texture"] as const;
type ChannelName = typeof CHANNELS[number];
type Selections = Record<ChannelName, string>;

interface StemVariant {
  id: string;
  label: string;
  description: string;
  file: string;
}

interface Theme {
  id: string;
  label: string;
  selections: Selections;
}

interface ProofManifest {
  schemaVersion: 2;
  bars: number;
  beats: number;
  bpm: number;
  changes: Array<{ beat: number; duration: number; symbol: string }>;
  channels: Record<ChannelName, StemVariant[]>;
  composers: string[];
  defaultTheme: string;
  durationSeconds: number;
  sampleLibraries: string[];
  seed: number;
  sourceUrl: string;
  themes: Theme[];
  title: string;
  year: number;
}

interface StemNode {
  gain: GainNode;
  source: AudioBufferSourceNode;
}

interface PendingStem {
  boundaryBeat: number;
  id: string;
  next: StemNode;
  previous: StemNode;
}

interface QueuedChange {
  boundaryBeat: number;
  selections: Partial<Selections>;
  themeLabel?: string;
}

const MANIFEST_URL = "/motif-lab/manifest.json";
const CHANNEL_LABELS: Record<ChannelName, string> = {
  melody: "Melody",
  keys: "Keys",
  bass: "Upright bass",
  drums: "Drums",
  texture: "Texture",
};
const CHANNEL_LEVELS: Record<ChannelName, number> = {
  melody: 0.92,
  keys: 0.78,
  bass: 1.0,
  drums: 0.9,
  texture: 0.72,
};

export function ProofPage() {
  const [manifest, setManifest] = useState<ProofManifest | null>(null);
  const [selections, setSelections] = useState<Selections | null>(null);
  const [queued, setQueued] = useState<QueuedChange | null>(null);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [positionBeat, setPositionBeat] = useState(0);
  const [error, setError] = useState("");

  const contextRef = useRef<AudioContext | null>(null);
  const busRef = useRef<AudioNode | null>(null);
  const masterRef = useRef<GainNode | null>(null);
  const epochRef = useRef(0);
  const nodesRef = useRef<Partial<Record<ChannelName, StemNode>>>({});
  const pendingRef = useRef<Partial<Record<ChannelName, PendingStem>>>({});
  const bufferCacheRef = useRef(new Map<string, Promise<AudioBuffer>>());
  const selectionsRef = useRef<Selections | null>(null);

  useEffect(() => {
    selectionsRef.current = selections;
  }, [selections]);

  useEffect(() => {
    let cancelled = false;
    void fetch(versionedAssetUrl(MANIFEST_URL), { cache: "no-store" })
      .then((response) => {
        if (!response.ok) throw new Error(`proof manifest returned ${response.status}`);
        return response.json() as Promise<ProofManifest>;
      })
      .then((data) => {
        if (cancelled) return;
        if (data.schemaVersion !== 2) throw new Error("stale proof assets; refresh after the new stems finish deploying");
        const theme = data.themes.find((item) => item.id === data.defaultTheme) ?? data.themes[0];
        setManifest(data);
        setSelections(theme.selections);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "proof render unavailable");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const stopNodes = useCallback(() => {
    for (const channel of CHANNELS) {
      const current = nodesRef.current[channel];
      const pending = pendingRef.current[channel];
      for (const node of [current, pending?.next]) {
        if (!node) continue;
        try { node.source.stop(); } catch { /* already stopped */ }
        node.source.disconnect();
        node.gain.disconnect();
      }
    }
    nodesRef.current = {};
    pendingRef.current = {};
    setQueued(null);
  }, []);

  useEffect(() => () => {
    stopNodes();
    const context = contextRef.current;
    if (context && context.state !== "closed") void context.close();
    contextRef.current = null;
    bufferCacheRef.current.clear();
  }, [stopNodes]);

  const ensureContext = useCallback(() => {
    if (contextRef.current) return contextRef.current;
    const context = new AudioContext({ latencyHint: "playback" });
    const compressor = context.createDynamicsCompressor();
    compressor.threshold.value = -13;
    compressor.knee.value = 12;
    compressor.ratio.value = 2;
    compressor.attack.value = 0.018;
    compressor.release.value = 0.22;
    const master = context.createGain();
    master.gain.value = 0.82;
    compressor.connect(master).connect(context.destination);
    contextRef.current = context;
    busRef.current = compressor;
    masterRef.current = master;
    return context;
  }, []);

  const loadBuffer = useCallback((variant: StemVariant) => {
    const cached = bufferCacheRef.current.get(variant.file);
    if (cached) return cached;
    const context = ensureContext();
    const promise = fetch(versionedAssetUrl(`/motif-lab/${variant.file}`))
      .then((response) => {
        if (!response.ok) throw new Error(`${variant.label} returned ${response.status}`);
        return response.arrayBuffer();
      })
      .then((data) => context.decodeAudioData(data));
    bufferCacheRef.current.set(variant.file, promise);
    return promise;
  }, [ensureContext]);

  const findVariant = useCallback((channel: ChannelName, id: string) => {
    const variant = manifest?.channels[channel].find((item) => item.id === id);
    if (!variant) throw new Error(`unknown ${channel} variant ${id}`);
    return variant;
  }, [manifest]);

  const createStem = useCallback((channel: ChannelName, buffer: AudioBuffer, gainValue = CHANNEL_LEVELS[channel]) => {
    const context = ensureContext();
    if (!busRef.current) throw new Error("audio bus was not created");
    const source = context.createBufferSource();
    const gain = context.createGain();
    source.buffer = buffer;
    source.loop = true;
    gain.gain.value = gainValue;
    source.connect(gain).connect(busRef.current);
    return { gain, source };
  }, [ensureContext]);

  const startAll = useCallback(async (atBeginning: boolean) => {
    if (!manifest || !selectionsRef.current) return;
    const context = ensureContext();
    await context.resume();
    setLoading(true);
    try {
      const loaded = await Promise.all(CHANNELS.map(async (channel) => ({
        channel,
        buffer: await loadBuffer(findVariant(channel, selectionsRef.current![channel])),
      })));
      stopNodes();
      const startAt = context.currentTime + 0.08;
      const offset = atBeginning ? 0 : positionBeat * 60 / manifest.bpm;
      epochRef.current = startAt - offset;
      for (const { channel, buffer } of loaded) {
        const node = createStem(channel, buffer);
        node.source.start(startAt, offset % manifest.durationSeconds);
        nodesRef.current[channel] = node;
      }
      setPlaying(true);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "could not start proof audio");
    } finally {
      setLoading(false);
    }
  }, [createStem, ensureContext, findVariant, loadBuffer, manifest, positionBeat, stopNodes]);

  const togglePlayback = async () => {
    const context = ensureContext();
    if (!Object.keys(nodesRef.current).length) {
      await startAll(true);
      return;
    }
    if (playing) {
      await context.suspend();
      setPlaying(false);
    } else {
      await context.resume();
      setPlaying(true);
    }
  };

  const restart = async () => {
    setPositionBeat(0);
    await startAll(true);
  };

  const queueSelections = useCallback(async (nextSelections: Partial<Selections>, phraseBoundary: boolean, themeLabel?: string) => {
    if (!manifest || !selectionsRef.current) return;
    if (!playing || !Object.keys(nodesRef.current).length) {
      const next = { ...selectionsRef.current, ...nextSelections };
      selectionsRef.current = next;
      setSelections(next);
      setQueued(null);
      return;
    }
    setLoading(true);
    try {
      const entries = await Promise.all((Object.entries(nextSelections) as Array<[ChannelName, string]>).map(async ([channel, id]) => ({
        channel,
        id,
        buffer: await loadBuffer(findVariant(channel, id)),
      })));
      const context = ensureContext();
      const currentBeat = Math.max(0, (context.currentTime - epochRef.current) * manifest.bpm / 60);
      const quantum = phraseBoundary ? manifest.beats : 4;
      let boundaryBeat = (Math.floor(currentBeat / quantum) + 1) * quantum;
      let boundaryTime = epochRef.current + boundaryBeat * 60 / manifest.bpm;
      if (boundaryTime < context.currentTime + 0.08) {
        boundaryBeat += quantum;
        boundaryTime = epochRef.current + boundaryBeat * 60 / manifest.bpm;
      }
      for (const { channel, id, buffer } of entries) {
        const previousPending = pendingRef.current[channel];
        if (previousPending) {
          try { previousPending.next.source.stop(); } catch { /* already stopped */ }
          previousPending.next.source.disconnect();
          previousPending.next.gain.disconnect();
          previousPending.previous.gain.gain.cancelScheduledValues(context.currentTime);
          previousPending.previous.gain.gain.setValueAtTime(CHANNEL_LEVELS[channel], context.currentTime);
        }
        const previous = nodesRef.current[channel];
        if (!previous) continue;
        const next = createStem(channel, buffer, 0);
        const fadeEnd = boundaryTime + 0.075;
        next.gain.gain.setValueAtTime(0, boundaryTime);
        next.gain.gain.linearRampToValueAtTime(CHANNEL_LEVELS[channel], fadeEnd);
        previous.gain.gain.setValueAtTime(CHANNEL_LEVELS[channel], boundaryTime);
        previous.gain.gain.linearRampToValueAtTime(0, fadeEnd);
        const offset = (boundaryBeat % manifest.beats) * 60 / manifest.bpm;
        next.source.start(boundaryTime, offset);
        previous.source.stop(fadeEnd + 0.02);
        pendingRef.current[channel] = { boundaryBeat, id, next, previous };
      }
      setQueued({ boundaryBeat, selections: nextSelections, themeLabel });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "could not queue stem change");
    } finally {
      setLoading(false);
    }
  }, [createStem, ensureContext, findVariant, loadBuffer, manifest, playing]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      const context = contextRef.current;
      if (!context || !manifest || !Object.keys(nodesRef.current).length) return;
      const absoluteBeat = Math.max(0, (context.currentTime - epochRef.current) * manifest.bpm / 60);
      setPositionBeat(absoluteBeat % manifest.beats);
      const applied: Partial<Selections> = {};
      for (const channel of CHANNELS) {
        const pending = pendingRef.current[channel];
        if (!pending || absoluteBeat + 0.01 < pending.boundaryBeat) continue;
        pending.previous.source.disconnect();
        pending.previous.gain.disconnect();
        nodesRef.current[channel] = pending.next;
        applied[channel] = pending.id;
        delete pendingRef.current[channel];
      }
      if (Object.keys(applied).length) {
        setSelections((current) => {
          if (!current) return current;
          const next = { ...current, ...applied };
          selectionsRef.current = next;
          return next;
        });
        if (!Object.keys(pendingRef.current).length) setQueued(null);
      }
    }, 100);
    return () => window.clearInterval(timer);
  }, [manifest]);

  const activeTheme = useMemo(() => manifest?.themes.find((theme) => selections && CHANNELS.every((channel) => theme.selections[channel] === selections[channel])), [manifest, selections]);
  const bar = Math.floor(positionBeat / 4) + 1;
  const beatInBar = Math.floor(positionBeat % 4) + 1;
  const progress = manifest ? positionBeat / manifest.beats * 100 : 0;

  return (
    <div className="app-shell proof-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
          <span className="brand-name"><strong>LOFI MESH</strong><small>v{APP_VERSION}</small></span>
          <AppNavigation active="proof" />
        </div>
        <div className={`transport-status ${playing ? "running" : ""}`} role="status"><span className="status-dot" /><span>{playing ? `Bar ${bar} · Beat ${beatInBar}` : "Arrangement lab ready"}</span></div>
        <div className="header-actions proof-header-meta"><AudioLines size={15} /><span>{loading ? "Loading stem" : "Beat-synced variants"}</span></div>
      </header>

      {error && <div className="error-banner" role="alert">{error}</div>}
      <main className="proof-workspace">
        <section className="proof-heading">
          <div><p>ARRANGEMENT LAB · FIXED JAZZ CHART</p><h1>{manifest?.title ?? "Loading arrangement"}</h1><span>{manifest ? `${manifest.composers.join(" & ")} · ${manifest.year}` : "Reading stem manifest"}</span></div>
          {manifest && <dl className="proof-stats">
            <div><dt>Tempo</dt><dd>{manifest.bpm} BPM</dd></div><div><dt>Loop</dt><dd>{manifest.bars} bars</dd></div>
            <div><dt>Choices</dt><dd>{Math.pow(3, CHANNELS.length)} mixes</dd></div><div><dt>Theme</dt><dd>{activeTheme?.label ?? "Custom"}</dd></div>
          </dl>}
        </section>

        <section className="proof-player" aria-label="Arrangement playback">
          <div className="proof-transport">
            <button className="proof-play" type="button" onClick={() => void togglePlayback()} disabled={!manifest || loading} aria-label={playing ? "Pause" : "Play"} title={playing ? "Pause" : "Play"}>{playing ? <Pause size={22} fill="currentColor" /> : <Play size={22} fill="currentColor" />}</button>
            <div className="proof-progress">
              <div className="proof-progress-track" aria-label={`Bar ${bar}, beat ${beatInBar}`} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress}><i style={{ width: `${progress}%` }} /></div>
              <div><span>BAR {bar} · BEAT {beatInBar}</span><strong>{queued ? `${queued.themeLabel ?? "CHANGE"} → BAR ${Math.floor((queued.boundaryBeat % manifest!.beats) / 4) + 1}` : "LIVE"}</strong><span>{formatTime(manifest?.durationSeconds ?? 0)}</span></div>
            </div>
            <button className="icon-button proof-restart" type="button" onClick={() => void restart()} disabled={!manifest || loading} aria-label="Restart" title="Restart"><RotateCcw size={17} /></button>
          </div>
        </section>

        {manifest && selections && <>
          <section className="proof-themes">
            <header><div><p>WHOLE ARRANGEMENT</p><h2>Themes</h2></div><span>Changes queue for the next eight-bar downbeat</span></header>
            <div className="theme-switcher">
              {manifest.themes.map((theme) => <button className={activeTheme?.id === theme.id ? "active" : ""} disabled={loading} key={theme.id} onClick={() => void queueSelections(theme.selections, true, theme.label)} type="button"><strong>{theme.label}</strong><span>{CHANNELS.map((channel) => manifest.channels[channel].find((item) => item.id === theme.selections[channel])?.label).join(" · ")}</span></button>)}
            </div>
          </section>

          <section className="proof-variants">
            <header><div><p>PER-CHANNEL CONTROL</p><h2>Stem variants</h2></div><span>Individual changes queue for the next bar</span></header>
            <div className="variant-grid">
              {CHANNELS.map((channel) => {
                const shownId = queued?.selections[channel] ?? selections[channel];
                const shown = manifest.channels[channel].find((item) => item.id === shownId)!;
                return <label className="variant-control" key={channel}>
                  <span><strong>{CHANNEL_LABELS[channel]}</strong>{queued?.selections[channel] && <small>QUEUED</small>}</span>
                  <select value={shownId} disabled={loading} onChange={(event) => void queueSelections({ [channel]: event.target.value }, false)}>
                    {manifest.channels[channel].map((variant) => <option value={variant.id} key={variant.id}>{variant.label}</option>)}
                  </select>
                  <p>{shown.description}</p>
                </label>;
              })}
            </div>
          </section>

          <section className="proof-changes">
            <header><div><p>FIXED INPUT</p><h2>Lead-sheet changes</h2></div><a href={manifest.sourceUrl} target="_blank" rel="noreferrer">Impro-Visor source</a></header>
            <div className="change-grid">{groupChangesByBar(manifest.changes, manifest.bars).map((changes, index) => <div className={index + 1 === bar ? "active" : ""} key={index}><span>{String(index + 1).padStart(2, "0")}</span><strong>{changes.join("  ·  ")}</strong></div>)}</div>
          </section>

          <section className="proof-chain">
            <header><div><p>SAMPLE SOURCES</p><h2>Multi-sampled instruments</h2></div></header>
            <div className="proof-library-list">{manifest.sampleLibraries.map((item) => <strong key={item}>{item}</strong>)}</div>
          </section>
        </>}
      </main>
    </div>
  );
}

function formatTime(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

function groupChangesByBar(changes: ProofManifest["changes"], bars: number) {
  return Array.from({ length: bars }, (_, index) => changes.filter((change) => Math.floor(change.beat / 4) === index).map((change) => change.symbol));
}
