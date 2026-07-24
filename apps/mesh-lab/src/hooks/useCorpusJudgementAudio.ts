import { useCallback, useEffect, useRef, useState } from "react";

import type { CandidateIdentity } from "../types/judgement";
import { APP_VERSION, versionedAssetUrl } from "../version";
import type { JudgementRuntime } from "./useJudgementAudio";

const PROGRESS_REFRESH_MS = 100;

export function useCorpusJudgementAudio(initialVolume: number) {
  const contextRef = useRef<AudioContext | undefined>(undefined);
  const masterGainRef = useRef<GainNode | undefined>(undefined);
  const candidateGainRef = useRef<GainNode | undefined>(undefined);
  const analyserRef = useRef<AnalyserNode | undefined>(undefined);
  const sourceRef = useRef<AudioBufferSourceNode | undefined>(undefined);
  const bufferCacheRef = useRef(new Map<string, Promise<AudioBuffer>>());
  const progressTimerRef = useRef(0);
  const generationRef = useRef(0);
  const completedGenerationRef = useRef(0);
  const startedAtRef = useRef(0);
  const durationMsRef = useRef(0);
  const tornDownRef = useRef(false);
  const lifecycleRef = useRef({
    buffersDecoded: 0,
    contextsClosed: 0,
    contextsCreated: 0,
    contextsResumed: 0,
    contextsSuspended: 0,
    gainNodesDisconnected: 0,
    sourcesCreated: 0,
    sourcesDisposed: 0,
  });
  const [analyser, setAnalyser] = useState<AnalyserNode>();
  const [elapsedMs, setElapsedMs] = useState(0);
  const [error, setError] = useState("");
  const [runtime, setRuntime] = useState<JudgementRuntime>("idle");
  const [sampleRate, setSampleRate] = useState(0);

  const stopProgress = useCallback(() => {
    window.clearTimeout(progressTimerRef.current);
    progressTimerRef.current = 0;
  }, []);

  const disposeSource = useCallback(() => {
    const source = sourceRef.current;
    const gain = candidateGainRef.current;
    if (source) {
      source.onended = null;
      try { source.stop(); } catch { /* already stopped */ }
      source.disconnect();
      lifecycleRef.current.sourcesDisposed += 1;
    }
    if (gain) {
      gain.disconnect();
      lifecycleRef.current.gainNodesDisconnected += 1;
    }
    sourceRef.current = undefined;
    candidateGainRef.current = undefined;
  }, []);

  const ensureAudio = useCallback(() => {
    if (contextRef.current && masterGainRef.current) return contextRef.current;
    const context = new AudioContext({ latencyHint: "playback" });
    const master = new GainNode(context, { gain: initialVolume });
    const analyserNode = new AnalyserNode(context, {
      fftSize: 512,
      smoothingTimeConstant: 0.72,
    });
    master.connect(analyserNode).connect(context.destination);
    contextRef.current = context;
    masterGainRef.current = master;
    analyserRef.current = analyserNode;
    lifecycleRef.current.contextsCreated += 1;
    setAnalyser(analyserNode);
    setSampleRate(context.sampleRate);
    return context;
  }, [initialVolume]);

  const loadBuffer = useCallback((file: string) => {
    const cached = bufferCacheRef.current.get(file);
    if (cached) return cached;
    const context = ensureAudio();
    const promise = fetch(versionedAssetUrl(file))
      .then((response) => {
        if (!response.ok) throw new Error(`candidate audio returned ${response.status}`);
        return response.arrayBuffer();
      })
      .then(async (data) => {
        const buffer = await context.decodeAudioData(data);
        lifecycleRef.current.buffersDecoded += 1;
        return buffer;
      })
      .catch((cause) => {
        bufferCacheRef.current.delete(file);
        throw cause;
      });
    bufferCacheRef.current.set(file, promise);
    while (bufferCacheRef.current.size > 2) {
      const oldest = bufferCacheRef.current.keys().next().value as string | undefined;
      if (!oldest || oldest === file) break;
      bufferCacheRef.current.delete(oldest);
    }
    return promise;
  }, [ensureAudio]);

  const finish = useCallback(async (generation: number) => {
    if (generation !== generationRef.current || completedGenerationRef.current === generation) return;
    completedGenerationRef.current = generation;
    stopProgress();
    setElapsedMs(durationMsRef.current);
    setRuntime("complete");
    disposeSource();
    const context = contextRef.current;
    if (context?.state === "running") {
      await context.suspend();
      lifecycleRef.current.contextsSuspended += 1;
    }
  }, [disposeSource, stopProgress]);

  const updateProgress = useCallback((generation: number) => {
    const context = contextRef.current;
    if (!context || generation !== generationRef.current) return;
    const elapsed = Math.min(durationMsRef.current, Math.max(0, (context.currentTime - startedAtRef.current) * 1_000));
    setElapsedMs(elapsed);
    if (elapsed >= durationMsRef.current) {
      void finish(generation);
      return;
    }
    progressTimerRef.current = window.setTimeout(() => updateProgress(generation), PROGRESS_REFRESH_MS);
  }, [finish]);

  const start = useCallback(async (candidate: CandidateIdentity) => {
    const generation = ++generationRef.current;
    completedGenerationRef.current = 0;
    stopProgress();
    disposeSource();
    setElapsedMs(0);
    setError("");
    setRuntime("loading");
    durationMsRef.current = candidate.durationMs;
    if (!candidate.audioFile) {
      setError("candidate has no rendered audio asset");
      setRuntime("error");
      return;
    }
    try {
      const context = ensureAudio();
      const buffer = await loadBuffer(candidate.audioFile);
      if (generation !== generationRef.current) return;
      if (context.state !== "running") {
        await context.resume();
        lifecycleRef.current.contextsResumed += 1;
      }
      const source = new AudioBufferSourceNode(context, { buffer });
      const gain = new GainNode(context, { gain: 0 });
      source.connect(gain).connect(masterGainRef.current!);
      sourceRef.current = source;
      candidateGainRef.current = gain;
      lifecycleRef.current.sourcesCreated += 1;
      const startAt = context.currentTime + 0.04;
      const endAt = startAt + candidate.durationMs / 1_000;
      gain.gain.setValueAtTime(0, startAt);
      gain.gain.linearRampToValueAtTime(1, startAt + 0.035);
      gain.gain.setValueAtTime(1, endAt - 0.05);
      gain.gain.linearRampToValueAtTime(0, endAt);
      source.onended = () => void finish(generation);
      source.start(startAt, 0, Math.min(buffer.duration, candidate.durationMs / 1_000));
      startedAtRef.current = startAt;
      setRuntime("playing");
      updateProgress(generation);
    } catch (cause) {
      if (generation !== generationRef.current) return;
      disposeSource();
      setError(cause instanceof Error ? cause.message : String(cause));
      setRuntime("error");
    }
  }, [disposeSource, ensureAudio, finish, loadBuffer, stopProgress, updateProgress]);

  const togglePause = useCallback(async () => {
    const context = contextRef.current;
    if (!context) return;
    if (runtime === "playing") {
      stopProgress();
      await context.suspend();
      lifecycleRef.current.contextsSuspended += 1;
      setRuntime("paused");
    } else if (runtime === "paused") {
      await context.resume();
      lifecycleRef.current.contextsResumed += 1;
      setRuntime("playing");
      updateProgress(generationRef.current);
    }
  }, [runtime, stopProgress, updateProgress]);

  const setVolume = useCallback((volume: number) => {
    const context = contextRef.current;
    const gain = masterGainRef.current;
    if (context && gain) gain.gain.setTargetAtTime(volume, context.currentTime, 0.015);
  }, []);

  const debugSnapshot = useCallback(async (candidate: CandidateIdentity) => JSON.stringify({
    appVersion: APP_VERSION,
    capturedAt: new Date().toISOString(),
    candidate,
    playback: { durationMs: durationMsRef.current, elapsedMs, generation: generationRef.current, runtime },
    context: contextRef.current ? {
      baseLatencySeconds: contextRef.current.baseLatency,
      currentTime: contextRef.current.currentTime,
      outputLatencySeconds: "outputLatency" in contextRef.current
        ? contextRef.current.outputLatency
        : null,
      sampleRate: contextRef.current.sampleRate,
      state: contextRef.current.state,
    } : null,
    lifecycle: lifecycleRef.current,
    graph: {
      analyser: Boolean(analyserRef.current),
      candidateGain: Boolean(candidateGainRef.current),
      masterGain: Boolean(masterGainRef.current),
      source: Boolean(sourceRef.current),
    },
  }, null, 2), [elapsedMs, runtime]);

  useEffect(() => {
    tornDownRef.current = false;
    const teardown = () => {
      if (tornDownRef.current) return;
      tornDownRef.current = true;
      generationRef.current += 1;
      stopProgress();
      disposeSource();
      masterGainRef.current?.disconnect();
      analyserRef.current?.disconnect();
      if (contextRef.current) {
        lifecycleRef.current.contextsClosed += 1;
        void contextRef.current.close();
      }
      bufferCacheRef.current.clear();
    };
    window.addEventListener("beforeunload", teardown);
    window.addEventListener("pagehide", teardown);
    return () => {
      window.removeEventListener("beforeunload", teardown);
      window.removeEventListener("pagehide", teardown);
      teardown();
    };
  }, [disposeSource, stopProgress]);

  return { analyser, debugSnapshot, elapsedMs, error, runtime, sampleRate, setVolume, start, togglePause };
}
