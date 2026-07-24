import type { CandidateIdentity } from "../types/judgement";
import { versionedAssetUrl } from "../version";

export const MIDI_STUDY_CORPUS = "midi-llm-lofi-v1";

interface CorpusCandidate {
  audioFile: string;
  bpm: number;
  durationMs: number;
  id: string;
  midiFile: string;
  midiSha256: string;
  seed: number;
}

interface CorpusManifest {
  candidates: CorpusCandidate[];
  corpusId: string;
  generator: string;
  schemaVersion: 1;
}

export async function loadMidiStudy(): Promise<CandidateIdentity[]> {
  const response = await fetch(versionedAssetUrl("/midi-study/manifest.json"));
  if (!response.ok) throw new Error(`listening corpus returned ${response.status}`);
  const manifest = await response.json() as CorpusManifest;
  if (manifest.schemaVersion !== 1 || manifest.corpusId !== MIDI_STUDY_CORPUS) {
    throw new Error("listening corpus is incompatible with this build");
  }
  if (!Array.isArray(manifest.candidates) || manifest.candidates.length !== 10) {
    throw new Error("listening corpus must contain exactly ten candidates");
  }
  return manifest.candidates.map((candidate, index) => ({
    assetId: candidate.id,
    audioFile: candidate.audioFile,
    bars: 8,
    bpm: candidate.bpm,
    buildRevision: __BUILD_REVISION__,
    corpusId: manifest.corpusId,
    durationMs: candidate.durationMs,
    generator: manifest.generator,
    midiFile: candidate.midiFile,
    midiSha256: candidate.midiSha256,
    nodeCount: 3,
    profileId: candidate.id,
    sampleRate: 0,
    seed: candidate.seed,
    sequence: index + 1,
    sourceSlot: index,
    startPhrase: 0,
  }));
}
