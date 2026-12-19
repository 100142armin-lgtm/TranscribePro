import { describe, expect, it } from 'vitest'
import {
  DEFAULT_SAFETY_GUARD_CONFIG,
  SAFETY_WARNING_SECONDS,
  evaluateSafetyGuard,
  normalizeSafetyConfig,
} from './recordingSafetyGuard'

describe('recordingSafetyGuard', () => {
  it('returns none when inactive', () => {
    const res = evaluateSafetyGuard({
      nowMs: 999_999,
      active: false,
      offlineMode: false,
      lastActivityAtMs: 0,
      lastCloudConfirmAtMs: 0,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(res.kind).toBe('none')
  })

  it('warns 30s before Cloud 3-minute silence limit and auto-stops at 3 minutes', () => {
    const start = 1_000_000
    // At 2m29s: still quiet, no warning yet
    expect(evaluateSafetyGuard({
      nowMs: start + 149_000,
      active: true,
      offlineMode: false,
      lastActivityAtMs: start,
      lastCloudConfirmAtMs: start,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    }).kind).toBe('none')

    // At 2m35s: 25s left -> warn
    const warn = evaluateSafetyGuard({
      nowMs: start + 155_000,
      active: true,
      offlineMode: false,
      lastActivityAtMs: start,
      lastCloudConfirmAtMs: start,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(warn).toEqual({
      kind: 'warn',
      reason: 'silence',
      secondsLeft: 25,
      thresholdMinutes: 3,
    })

    // At 3m00s: auto_stop
    const stop = evaluateSafetyGuard({
      nowMs: start + 180_000,
      active: true,
      offlineMode: false,
      lastActivityAtMs: start,
      lastCloudConfirmAtMs: start,
      activeAlertReason: 'silence',
      activeAlertStartedAtMs: start + 150_000,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(stop).toEqual({
      kind: 'auto_stop',
      reason: 'silence',
      thresholdMinutes: 3,
    })
  })

  it('uses relaxed 10-minute silence limit and never triggers periodic confirm in Private Mode', () => {
    const start = 1_000_000
    // 50 minutes running, active speech 1 minute ago -> still none in Private Mode
    const res = evaluateSafetyGuard({
      nowMs: start + 50 * 60_000,
      active: true,
      offlineMode: true,
      lastActivityAtMs: start + 49 * 60_000,
      lastCloudConfirmAtMs: start,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(res.kind).toBe('none')

    // 9m40s silent in Private Mode -> 20s warning
    const warn = evaluateSafetyGuard({
      nowMs: start + 580_000,
      active: true,
      offlineMode: true,
      lastActivityAtMs: start,
      lastCloudConfirmAtMs: start,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(warn).toEqual({
      kind: 'warn',
      reason: 'silence',
      secondsLeft: 20,
      thresholdMinutes: 10,
    })
  })

  it('triggers Cloud 45-minute confirmation and auto-stops after 30s without user response', () => {
    const start = 1_000_000
    const at45m = start + 45 * 60_000
    const warn = evaluateSafetyGuard({
      nowMs: at45m,
      active: true,
      offlineMode: false,
      lastActivityAtMs: at45m - 2_000,
      lastCloudConfirmAtMs: start,
      activeAlertReason: null,
      activeAlertStartedAtMs: null,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(warn).toEqual({
      kind: 'warn',
      reason: 'cloud_duration',
      secondsLeft: SAFETY_WARNING_SECONDS,
      thresholdMinutes: 45,
    })

    // 10s into countdown
    const mid = evaluateSafetyGuard({
      nowMs: at45m + 10_000,
      active: true,
      offlineMode: false,
      lastActivityAtMs: at45m + 9_000,
      lastCloudConfirmAtMs: start,
      activeAlertReason: 'cloud_duration',
      activeAlertStartedAtMs: at45m,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(mid.kind).toBe('warn')
    expect(mid.secondsLeft).toBe(20)

    // 30s elapsed -> auto_stop
    const stop = evaluateSafetyGuard({
      nowMs: at45m + 30_000,
      active: true,
      offlineMode: false,
      lastActivityAtMs: at45m + 29_000,
      lastCloudConfirmAtMs: start,
      activeAlertReason: 'cloud_duration',
      activeAlertStartedAtMs: at45m,
      config: DEFAULT_SAFETY_GUARD_CONFIG,
    })
    expect(stop).toEqual({
      kind: 'auto_stop',
      reason: 'cloud_duration',
      thresholdMinutes: 45,
    })
  })

  it('clamps and normalizes safety config defaults safely', () => {
    expect(normalizeSafetyConfig(undefined)).toEqual(DEFAULT_SAFETY_GUARD_CONFIG)
    expect(normalizeSafetyConfig({
      safety_capsule_enabled: false,
      safety_cloud_silence_minutes: -5,
      safety_private_silence_minutes: 999,
      safety_cloud_confirm_minutes: 30,
    })).toEqual({
      capsuleEnabled: false,
      cloudSilenceMinutes: 0,
      privateSilenceMinutes: 120,
      cloudConfirmMinutes: 30,
    })
  })
})
