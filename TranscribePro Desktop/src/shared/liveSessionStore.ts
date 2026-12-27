/**
 * External store for high-frequency realtime session state.
 *
 * Keeping live subtitles, stream status, and speech output outside AppShell
 * prevents 50ms caption flushes from re-rendering unrelated routes such as
 * HistoryPage or SettingsPage.
 */

import { useSyncExternalStore } from 'react'
import type {
  Direction,
  SpeechOutputData,
  StatusData,
  SubtitleCopyProgress,
  SubtitleEntry,
} from '../types'
import type { ResumableSession } from './sessionResume'

export interface LiveSessionSnapshot {
  liveSubtitles: Record<Direction, SubtitleEntry[]>
  streamStatus: Record<Direction, StatusData>
  speechOutput: SpeechOutputData | null
  copyProgress: Record<Direction, SubtitleCopyProgress>
  lastSessions: Record<Direction, ResumableSession | null>
}

const INITIAL_STATUS: Record<Direction, StatusData> = {
  receive: { direction: 'receive', status: 'Stopped', running: false },
  send: { direction: 'send', status: 'Stopped', running: false },
}

let snapshot: LiveSessionSnapshot = {
  liveSubtitles: { receive: [], send: [] },
  streamStatus: INITIAL_STATUS,
  speechOutput: null,
  copyProgress: {
    receive: { scope: 0, through: 0 },
    send: { scope: 0, through: 0 },
  },
  lastSessions: { receive: null, send: null },
}

const listeners = new Set<() => void>()

function emitChange(): void {
  for (const listener of listeners) {
    listener()
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getLiveSessionSnapshot(): LiveSessionSnapshot {
  return snapshot
}

export function setLiveSubtitlesForDirection(
  direction: Direction,
  entries: SubtitleEntry[],
): void {
  snapshot = {
    ...snapshot,
    liveSubtitles: {
      ...snapshot.liveSubtitles,
      [direction]: entries,
    },
  }
  emitChange()
}

export function setStreamStatusForDirection(
  direction: Direction,
  status: StatusData,
): void {
  snapshot = {
    ...snapshot,
    streamStatus: {
      ...snapshot.streamStatus,
      [direction]: status,
    },
  }
  emitChange()
}

export function setSpeechOutputState(speechOutput: SpeechOutputData | null): void {
  if (snapshot.speechOutput === speechOutput) return
  snapshot = {
    ...snapshot,
    speechOutput,
  }
  emitChange()
}

export function markCopyProgressForDirection(
  direction: Direction,
  scope: number,
  through: number,
): void {
  const current = snapshot.copyProgress[direction]
  if (current.scope !== scope || through <= current.through) return
  snapshot = {
    ...snapshot,
    copyProgress: {
      ...snapshot.copyProgress,
      [direction]: { scope, through },
    },
  }
  emitChange()
}

export function setLastSessionForDirection(
  direction: Direction,
  session: ResumableSession | null,
): void {
  if (snapshot.lastSessions[direction] === session) return
  snapshot = {
    ...snapshot,
    lastSessions: {
      ...snapshot.lastSessions,
      [direction]: session,
    },
  }
  emitChange()
}

export function resetDirectionSessionState(direction: Direction): void {
  const prevCopy = snapshot.copyProgress[direction]
  snapshot = {
    ...snapshot,
    liveSubtitles: {
      ...snapshot.liveSubtitles,
      [direction]: [],
    },
    copyProgress: {
      ...snapshot.copyProgress,
      [direction]: { scope: prevCopy.scope + 1, through: 0 },
    },
    lastSessions: {
      ...snapshot.lastSessions,
      [direction]: null,
    },
  }
  emitChange()
}

function getIsAppBusy(): boolean {
  const { streamStatus, speechOutput } = snapshot
  return (
    streamStatus.receive.running
    || streamStatus.send.running
    || ['queued', 'synthesizing', 'playing'].includes(speechOutput?.status || '')
  )
}

export function useLiveSubtitles(): Record<Direction, SubtitleEntry[]> {
  return useSyncExternalStore(
    subscribe,
    () => snapshot.liveSubtitles,
    () => snapshot.liveSubtitles,
  )
}

export function useStreamStatus(): Record<Direction, StatusData> {
  return useSyncExternalStore(
    subscribe,
    () => snapshot.streamStatus,
    () => snapshot.streamStatus,
  )
}

export function useSpeechOutput(): SpeechOutputData | null {
  return useSyncExternalStore(
    subscribe,
    () => snapshot.speechOutput,
    () => snapshot.speechOutput,
  )
}

export function useCopyProgress(): Record<Direction, SubtitleCopyProgress> {
  return useSyncExternalStore(
    subscribe,
    () => snapshot.copyProgress,
    () => snapshot.copyProgress,
  )
}

export function useLastSessions(): Record<Direction, ResumableSession | null> {
  return useSyncExternalStore(
    subscribe,
    () => snapshot.lastSessions,
    () => snapshot.lastSessions,
  )
}

export function useIsAppBusy(): boolean {
  return useSyncExternalStore(subscribe, getIsAppBusy, getIsAppBusy)
}
