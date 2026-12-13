import { describe, expect, it } from 'vitest'
import {
  canUseSendLocalMonitor,
  isVirtualCableOutputLabel,
  shouldWarnSonarMicInput,
} from './virtualAudio'

describe('virtualAudio helpers', () => {
  it('recognizes VB-CABLE and SteelSeries Sonar Aux outputs', () => {
    expect(isVirtualCableOutputLabel('CABLE Input (VB-Audio Virtual Cable)')).toBe(true)
    expect(isVirtualCableOutputLabel('CABLE In 16ch (VB-Audio Virtual Cable)')).toBe(true)
    expect(isVirtualCableOutputLabel('SteelSeries Sonar - Aux (SteelSeries Sonar Virtual Audio Device)')).toBe(true)
    expect(isVirtualCableOutputLabel('Speakers (Realtek(R) Audio)')).toBe(false)
    expect(isVirtualCableOutputLabel('SteelSeries Sonar - Gaming (SteelSeries Sonar Virtual Audio Device)')).toBe(false)
  })

  it('unlocks local monitor for auto, vb-cable, and explicitly selected Sonar Aux', () => {
    const outputs = [
      { val: 'default', label: 'Auto' },
      { val: '5', label: 'SteelSeries Sonar - Aux (SteelSeries Sonar Virtual Audio Device)' },
      { val: '8', label: 'Speakers (Realtek(R) Audio)' },
    ]
    expect(canUseSendLocalMonitor(false, 'default', outputs)).toBe(true)
    expect(canUseSendLocalMonitor(false, 'vb-cable', outputs)).toBe(true)
    expect(canUseSendLocalMonitor(false, '5', outputs)).toBe(true)
    expect(canUseSendLocalMonitor(false, '8', outputs)).toBe(false)
    expect(canUseSendLocalMonitor(true, '8', outputs)).toBe(true)
  })

  it('warns when Sonar Microphone is selected or hijacks default mic', () => {
    const micsWithSonar = [
      { val: 'mic:default', label: 'Default Microphone' },
      { val: 'mic:1', label: 'Microphone Array (Intel Smart Sound)' },
      { val: 'mic:2', label: 'SteelSeries Sonar - Microphone (SteelSeries Sonar Virtual Audio Device)' },
    ]
    const micsWithoutSonar = [
      { val: 'mic:default', label: 'Default Microphone' },
      { val: 'mic:1', label: 'Microphone Array (Intel Smart Sound)' },
    ]
    expect(shouldWarnSonarMicInput(false, 'mic:2', micsWithSonar)).toBe(true)
    expect(shouldWarnSonarMicInput(false, 'mic:default', micsWithSonar)).toBe(true)
    expect(shouldWarnSonarMicInput(false, 'mic:1', micsWithSonar)).toBe(false)
    expect(shouldWarnSonarMicInput(false, 'mic:default', micsWithoutSonar)).toBe(false)
    expect(shouldWarnSonarMicInput(false, 'app:1234', micsWithSonar)).toBe(false)
    expect(shouldWarnSonarMicInput(true, 'mic:default', micsWithSonar)).toBe(false)
  })
})
