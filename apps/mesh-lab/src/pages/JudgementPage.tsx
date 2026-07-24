import { Check, Copy, Download, Pause, Play, RotateCcw, UploadCloud, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AppNavigation } from "../components/AppNavigation";
import { Waveform } from "../components/Waveform";
import { useCorpusJudgementAudio } from "../hooks/useCorpusJudgementAudio";
import type { JudgementRuntime } from "../hooks/useJudgementAudio";
import {
  downloadJudgements,
  judgementSessionId,
  loadJudgements,
  retryPendingJudgements,
  storeJudgement,
} from "../lib/judgements";
import { loadMidiStudy, MIDI_STUDY_CORPUS } from "../lib/midiStudy";
import type { CandidateIdentity, JudgementRecord, JudgementVerdict, StoredJudgement } from "../types/judgement";
import { APP_VERSION } from "../version";

const BARS = 8;
const INITIAL_VOLUME = 0.7;
const POSITIVE_TAGS = ["Groove", "Melody", "Harmony", "Drums", "Bass", "Natural phrasing", "Texture", "Mix"];
const PROBLEM_TAGS = [
  "Robotic",
  "Bad harmony",
  "Weak melody",
  "Timing",
  "Repetitive",
  "Harsh bass",
  "Bad samples",
  "Too sparse",
  "Too busy",
  "Not lo-fi",
  "Mix balance",
  "Playback glitch",
];

export function JudgementPage() {
  const initialRecords = useMemo(loadJudgements, []);
  const seenCandidatesRef = useRef(new Set(initialRecords.map((item) => candidateKey({
    engine: item.record.candidate.engine ?? "loops",
    seed: item.record.candidate.seed,
    startPhrase: item.record.candidate.startPhrase ?? 0,
  }))));
  const sessionIdRef = useRef(judgementSessionId());
  const completedAtRef = useRef(0);
  const debugStatusTimerRef = useRef(0);
  const [candidates, setCandidates] = useState<CandidateIdentity[]>([]);
  const [candidateIndex, setCandidateIndex] = useState(0);
  const [corpusError, setCorpusError] = useState("");
  const [note, setNote] = useState("");
  const [allRecords, setAllRecords] = useState(initialRecords);
  const [replayCount, setReplayCount] = useState(0);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [debugStatus, setDebugStatus] = useState("Copy debug");
  const [volume, setVolume] = useState(INITIAL_VOLUME);
  const audio = useCorpusJudgementAudio(INITIAL_VOLUME);
  const records = useMemo(
    () => allRecords.filter((item) => item.record.candidate.corpusId === MIDI_STUDY_CORPUS),
    [allRecords],
  );
  const candidate = candidates[candidateIndex];
  const pendingCount = records.filter((item) => !item.synced).length;
  const likes = records.filter((item) => item.record.verdict === "like").length;
  const progress = candidate ? Math.min(1, audio.elapsedMs / candidate.durationMs) : 0;
  const currentBar = Math.min(BARS, Math.floor(progress * BARS) + 1);
  const complete = candidates.length === 10 && candidateIndex >= candidates.length;

  useEffect(() => {
    let cancelled = false;
    void loadMidiStudy()
      .then((loadedCandidates) => {
        if (cancelled) return;
        const judged = new Set(
          initialRecords
            .filter((item) => item.record.candidate.corpusId === MIDI_STUDY_CORPUS)
            .map((item) => item.record.candidate.assetId),
        );
        const nextIndex = loadedCandidates.findIndex((item) => !judged.has(item.assetId));
        setCandidates(loadedCandidates);
        setCandidateIndex(nextIndex < 0 ? loadedCandidates.length : nextIndex);
      })
      .catch((cause) => {
        if (!cancelled) setCorpusError(cause instanceof Error ? cause.message : String(cause));
      });
    void retryPendingJudgements().then((storedRecords) => {
      if (!cancelled) setAllRecords(storedRecords);
    });
    return () => {
      cancelled = true;
      window.clearTimeout(debugStatusTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (audio.runtime === "complete") completedAtRef.current = performance.now();
  }, [audio.runtime]);

  const toggleTag = (tag: string) => {
    setSelectedTags((current) => current.includes(tag)
      ? current.filter((item) => item !== tag)
      : [...current, tag]);
  };

  const replay = async () => {
    if (!candidate) return;
    setReplayCount((count) => count + 1);
    await audio.start(candidate);
  };

  const submit = useCallback(async (verdict: JudgementVerdict) => {
    if (!candidate || audio.runtime !== "complete" || submitting) return;
    setSubmitting(true);
    const identity: CandidateIdentity = { ...candidate, sampleRate: audio.sampleRate };
    const record: JudgementRecord = {
      candidate: identity,
      decisionMs: Math.max(0, Math.round(performance.now() - completedAtRef.current)),
      id: crypto.randomUUID(),
      listenedMs: candidate.durationMs * (replayCount + 1),
      note: note.trim(),
      replayCount,
      schemaVersion: 1,
      sessionId: sessionIdRef.current,
      submittedAt: new Date().toISOString(),
      tags: selectedTags,
      verdict,
    };
    const nextRecords = await storeJudgement(record);
    setAllRecords(nextRecords);
    setNote("");
    setReplayCount(0);
    setSelectedTags([]);
    const nextIndex = candidateIndex + 1;
    setCandidateIndex(nextIndex);
    setSubmitting(false);
    if (candidates[nextIndex]) await audio.start(candidates[nextIndex]);
  }, [audio, candidate, candidateIndex, candidates, note, replayCount, selectedTags, submitting]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.matches("textarea, input")) return;
      if (event.key === "ArrowLeft") void submit("dislike");
      if (event.key === "ArrowRight") void submit("like");
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [submit]);

  const changeVolume = (nextVolume: number) => {
    setVolume(nextVolume);
    audio.setVolume(nextVolume);
  };

  const copyDebugState = async () => {
    try {
      const snapshot = candidate
        ? await audio.debugSnapshot(candidate)
        : JSON.stringify({ appVersion: APP_VERSION, corpusError, candidateIndex, candidates: candidates.length }, null, 2);
      await copyText(snapshot);
      setDebugStatus("Copied");
    } catch {
      setDebugStatus("Copy failed");
    }
    window.clearTimeout(debugStatusTimerRef.current);
    debugStatusTimerRef.current = window.setTimeout(() => setDebugStatus("Copy debug"), 2_000);
  };

  return (
    <div className="app-shell judgement-shell">
      <header className="topbar judgement-topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
          <span className="brand-name"><strong>LOFI MESH</strong><small>v{APP_VERSION}</small></span>
          <AppNavigation active="judge" />
        </div>
        <div className={`transport-status ${audio.runtime === "playing" ? "running" : audio.runtime === "error" || corpusError ? "error" : ""}`} role="status">
          <span className="status-dot" />
          <span>{complete ? "Study complete" : runtimeLabel(audio.runtime, candidates.length)}</span>
        </div>
        <div className="header-actions">
          <button className="secondary-button" type="button" onClick={copyDebugState}><Copy size={15} /> {debugStatus}</button>
          <button className="secondary-button" type="button" disabled={!records.length} onClick={() => downloadJudgements(records)}><Download size={15} /> Export</button>
        </div>
      </header>

      {(audio.error || corpusError) && <div className="error-banner" role="alert">{audio.error || corpusError}</div>}
      <main className="judgement-workspace">
        <aside className="study-sidebar">
          <div className="panel-heading"><p>TEXT-TO-MIDI STUDY</p><span>Ten blinded lo-fi renders</span></div>
          <section className="study-stats" aria-label="Session results">
            <StudyStat label="Judged" value={`${records.length}/10`} />
            <StudyStat label="Liked" value={likes} />
            <StudyStat label="Rate" value={records.length ? `${Math.round((likes / records.length) * 100)}%` : "--"} />
          </section>
          <section className="control-section">
            <label className="range-field">
              <span>Monitor volume</span><output>{Math.round(volume * 100)}%</output>
              <input type="range" min={0} max={100} step={1} value={volume * 100} onChange={(event) => changeVolume(Number(event.target.value) / 100)} />
            </label>
          </section>
          <section className="study-sync">
            <span><UploadCloud size={14} /> Saved to this box</span>
            <strong>{pendingCount ? `${pendingCount} pending` : "Up to date"}</strong>
          </section>
          <RecentJudgements records={records} />
          <footer className="runtime-info">
            <span>BUILD <b>{__BUILD_REVISION__}</b></span>
            <span>{audio.sampleRate ? `${audio.sampleRate.toLocaleString()} HZ` : "--"}</span>
          </footer>
        </aside>

        <section className="judgement-stage" aria-label="Listening candidate">
          <Waveform analyser={audio.analyser} running={audio.runtime === "playing"} />
          {complete ? (
            <div className="study-complete">
              <Check size={30} />
              <h1>Ten of ten reviewed</h1>
              <p>Your ratings and notes are saved. Exporting is optional; the server already has the synced records.</p>
              <button className="secondary-button" type="button" onClick={() => downloadJudgements(records)}><Download size={15} /> Export results</button>
            </div>
          ) : candidate ? (
            <>
              <div className="candidate-heading">
                <div><p>CANDIDATE</p><h1>{String(candidate.sequence).padStart(3, "0")}</h1></div>
                <span>{BARS} bars · {candidate.bpm} BPM · text-to-MIDI</span>
              </div>
              <div className="bar-progress" aria-label={`Bar ${currentBar} of ${BARS}`}>
                {Array.from({ length: BARS }, (_, index) => {
                  const barProgress = Math.max(0, Math.min(1, progress * BARS - index));
                  return <i key={index}><b style={{ transform: `scaleX(${barProgress})` }} /></i>;
                })}
              </div>

              <div className={`candidate-body ${audio.runtime === "complete" ? "rating" : ""}`}>
                {audio.runtime === "idle" || audio.runtime === "error" ? (
                  <button className="start-candidate" type="button" onClick={() => audio.start(candidate)}><Play size={18} fill="currentColor" /> Start sample</button>
                ) : audio.runtime === "loading" ? (
                  <div className="candidate-wait"><span className="loading-meter" /><strong>Loading rendered performance</strong></div>
                ) : audio.runtime === "playing" || audio.runtime === "paused" ? (
                  <div className="playback-control">
                    <button className="round-control" type="button" title={audio.runtime === "playing" ? "Pause" : "Resume"} aria-label={audio.runtime === "playing" ? "Pause" : "Resume"} onClick={audio.togglePause}>
                      {audio.runtime === "playing" ? <Pause size={25} fill="currentColor" /> : <Play size={25} fill="currentColor" />}
                    </button>
                    <strong>BAR {currentBar} / {BARS}</strong>
                    <span>{formatRemaining(candidate.durationMs - audio.elapsedMs)}</span>
                  </div>
                ) : (
                  <div className="rating-layout">
                    <div className="feedback-fields">
                      <FeedbackGroup label="Worked" options={POSITIVE_TAGS} selected={selectedTags} onToggle={toggleTag} />
                      <FeedbackGroup label="Problems" options={PROBLEM_TAGS} selected={selectedTags} onToggle={toggleTag} />
                      <label className="note-field">
                        <span>Notes <small>Optional</small></span>
                        <textarea maxLength={600} rows={3} value={note} onChange={(event) => setNote(event.target.value)} placeholder="Specific moment, instrument, or feeling" />
                      </label>
                    </div>
                    <div className="verdict-controls">
                      <button className="verdict-button dislike" type="button" title="Dislike" aria-label="Dislike this candidate" disabled={submitting} onClick={() => submit("dislike")}><X size={31} /></button>
                      <button className="replay-button" type="button" title="Replay candidate" aria-label="Replay candidate" disabled={submitting} onClick={replay}><RotateCcw size={18} /></button>
                      <button className="verdict-button like" type="button" title="Like" aria-label="Like this candidate" disabled={submitting} onClick={() => submit("like")}><Check size={31} /></button>
                    </div>
                  </div>
                )}
              </div>
            </>
          ) : (
            <div className="candidate-wait corpus-loading"><span className="loading-meter" /><strong>Loading ten candidates</strong></div>
          )}
        </section>
      </main>
    </div>
  );
}

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const field = document.createElement("textarea");
  field.value = text;
  field.style.position = "fixed";
  field.style.opacity = "0";
  document.body.append(field);
  field.select();
  const copied = document.execCommand("copy");
  field.remove();
  if (!copied) throw new Error("Clipboard is unavailable");
}

function runtimeLabel(runtime: JudgementRuntime, candidateCount: number) {
  if (!candidateCount) return "Loading corpus";
  if (runtime === "playing") return "Candidate playing";
  if (runtime === "paused") return "Candidate paused";
  if (runtime === "complete") return "Ready to judge";
  if (runtime === "loading") return "Loading audio";
  if (runtime === "error") return "Could not start";
  return "Ready to listen";
}

function formatRemaining(remainingMs: number) {
  const seconds = Math.max(0, Math.ceil(remainingMs / 1_000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function StudyStat({ label, value }: { label: string; value: number | string }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}

function FeedbackGroup(props: { label: string; onToggle: (tag: string) => void; options: string[]; selected: string[] }) {
  return (
    <fieldset className="feedback-group">
      <legend>{props.label}</legend>
      <div>{props.options.map((option) => (
        <label key={option} className={props.selected.includes(option) ? "selected" : ""}>
          <input type="checkbox" checked={props.selected.includes(option)} onChange={() => props.onToggle(option)} />
          <span>{option}</span>
        </label>
      ))}</div>
    </fieldset>
  );
}

function RecentJudgements({ records }: { records: StoredJudgement[] }) {
  const recent = records.slice(-6).reverse();
  return (
    <section className="recent-judgements">
      <header><span>Reviewed</span><strong>{records.length}/10</strong></header>
      {recent.length ? recent.map(({ record, synced }) => (
        <div key={record.id}>
          <span className={record.verdict}>{record.verdict === "like" ? <Check size={12} /> : <X size={12} />}</span>
          <strong>Candidate {String(record.candidate.sequence).padStart(3, "0")}</strong>
          <small>{record.tags.slice(0, 2).join(" · ") || "No tags"}</small>
          <i className={synced ? "synced" : ""} title={synced ? "Saved to box" : "Pending upload"} />
        </div>
      )) : <p>No judgements yet</p>}
    </section>
  );
}
