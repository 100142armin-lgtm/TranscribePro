/**
 * Recording Safety Guard — pure state-evaluation helpers for:
 *   Defense 1: Shared-channel silence auto-stop (Cloud 3 min / Private 10 min)
 *   Defense 3: Cloud periodic confirmation (45 min)
 *
 * Keeping the timer logic pure makes edge cases (countdown windows, mode switches,
 * dual-channel shared activity, disabled thresholds) deterministically testable.
 */

export const SAFETY_WARNING_SECONDS = 30
/** Minimum RMS amplitude treated as potential speech (above typical fan/idle noise). */
export const SAFETY_SPEECH_RMS_THRESHOLD = 0.015
/** Require 2 RMS spikes within this window so a single desk bump doesn't reset silence. */
export const SAFETY_SPIKE_WINDOW_MS = 1500

export interface SafetyGuardConfig {
  capsuleEnabled: boolean
  cloudSilenceMinutes: number
  privateSilenceMinutes: number
  cloudConfirmMinutes: number
}

export const DEFAULT_SAFETY_GUARD_CONFIG: SafetyGuardConfig = {
  capsuleEnabled: true,
  cloudSilenceMinutes: 3,
  privateSilenceMinutes: 10,
  cloudConfirmMinutes: 45,
}

export type SafetyAlertReason = 'silence' | 'cloud_duration' | 'chinese_detected' | 'system_lock'

export interface SafetyAlertEvaluation {
  kind: 'none' | 'warn' | 'auto_stop'
  reason?: SafetyAlertReason
  secondsLeft?: number
  thresholdMinutes?: number
}

export interface SafetyEvaluationInput {
  nowMs: number
  active: boolean
  offlineMode: boolean
  lastActivityAtMs: number
  lastCloudConfirmAtMs: number
  activeAlertReason: SafetyAlertReason | null
  activeAlertStartedAtMs: number | null
  config: SafetyGuardConfig
}

export function normalizeSafetyConfig(raw?: Partial<{
  safety_capsule_enabled: boolean
  safety_cloud_silence_minutes: number
  safety_private_silence_minutes: number
  safety_cloud_confirm_minutes: number
}>): SafetyGuardConfig {
  const clamp = (val: unknown, fallback: number, max: number) => {
    const n = Number(val)
    if (!Number.isFinite(n)) return fallback
    return Math.max(0, Math.min(max, Math.round(n)))
  }
  return {
    capsuleEnabled: raw?.safety_capsule_enabled !== false,
    cloudSilenceMinutes: clamp(raw?.safety_cloud_silence_minutes, 3, 60),
    privateSilenceMinutes: clamp(raw?.safety_private_silence_minutes, 10, 120),
    cloudConfirmMinutes: clamp(raw?.safety_cloud_confirm_minutes, 45, 240),
  }
}

export function evaluateSafetyGuard(input: SafetyEvaluationInput): SafetyAlertEvaluation {
  const {
    nowMs,
    active,
    offlineMode,
    lastActivityAtMs,
    lastCloudConfirmAtMs,
    activeAlertReason,
    activeAlertStartedAtMs,
    config,
  } = input

  if (!active) return { kind: 'none' }

  const silenceMinutes = offlineMode ? config.privateSilenceMinutes : config.cloudSilenceMinutes
  const silenceLimitMs = silenceMinutes > 0 ? silenceMinutes * 60_000 : 0
  const warnWindowMs = SAFETY_WARNING_SECONDS * 1000

  // 1. If a cloud_duration confirmation is already on screen, tick its 30s countdown.
  if (activeAlertReason === 'cloud_duration') {
    if (offlineMode || config.cloudConfirmMinutes <= 0) {
      return { kind: 'none' }
    }
    const started = activeAlertStartedAtMs ?? nowMs
    const elapsed = Math.max(0, nowMs - started)
    const remainingSec = Math.ceil((warnWindowMs - elapsed) / 1000)
    if (remainingSec <= 0) {
      return { kind: 'auto_stop', reason: 'cloud_duration', thresholdMinutes: config.cloudConfirmMinutes }
    }
    return {
      kind: 'warn',
      reason: 'cloud_duration',
      secondsLeft: Math.min(SAFETY_WARNING_SECONDS, remainingSec),
      thresholdMinutes: config.cloudConfirmMinutes,
    }
  }

  // 2. Check Defense 1 (shared-channel silence auto-stop).
  if (silenceLimitMs > 0) {
    const silentMs = Math.max(0, nowMs - lastActivityAtMs)
    if (silentMs >= silenceLimitMs) {
      return { kind: 'auto_stop', reason: 'silence', thresholdMinutes: silenceMinutes }
    }
    const warnStartMs = Math.max(0, silenceLimitMs - warnWindowMs)
    if (silentMs >= warnStartMs) {
      const remainingSec = Math.max(1, Math.ceil((silenceLimitMs - silentMs) / 1000))
      return {
        kind: 'warn',
        reason: 'silence',
        secondsLeft: remainingSec,
        thresholdMinutes: silenceMinutes,
      }
    }
  }

  // 3. Check Defense 3 (Cloud periodic confirmation).
  if (!offlineMode && config.cloudConfirmMinutes > 0) {
    const confirmMs = config.cloudConfirmMinutes * 60_000
    if (nowMs - lastCloudConfirmAtMs >= confirmMs) {
      return {
        kind: 'warn',
        reason: 'cloud_duration',
        secondsLeft: SAFETY_WARNING_SECONDS,
        thresholdMinutes: config.cloudConfirmMinutes,
      }
    }
  }

  return { kind: 'none' }
}
