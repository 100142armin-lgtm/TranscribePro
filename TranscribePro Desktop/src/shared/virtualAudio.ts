export interface DeviceSelectOption {
  label: string
  val: string
}

/** Mirror backend core/receive_playback.py isolated virtual playback detection. */
export function isVirtualCableOutputLabel(name: string): boolean {
  const normalized = String(name || '').trim().toLowerCase()
  if (!normalized) return false
  if ((normalized.startsWith('cable input (') || normalized.startsWith('cable in 16ch (')) && normalized.includes('vb-audio virtual')) {
    return true
  }
  return normalized.startsWith('steelseries sonar - aux')
}

/** True when the chosen SEND output is an isolated virtual cable eligible for local monitor. */
export function canUseSendLocalMonitor(
  macAudio: boolean,
  outputDevice: string,
  outputDevices: DeviceSelectOption[],
): boolean {
  if (macAudio || outputDevice === 'vb-cable' || outputDevice === 'default') return true
  const selected = outputDevices.find((device) => device.val === outputDevice)
  return Boolean(selected && isVirtualCableOutputLabel(selected.label))
}

/** Warn when Windows SEND input may route through SteelSeries Sonar's noise-gated virtual mic. */
export function shouldWarnSonarMicInput(
  macAudio: boolean,
  inputDevice: string,
  sendDevices: DeviceSelectOption[],
): boolean {
  if (macAudio || !inputDevice.startsWith('mic:')) return false
  const isSonarMic = (label: string) => label.toLowerCase().includes('steelseries sonar - microphone')
  if (inputDevice === 'mic:default') {
    return sendDevices.some((device) => device.val !== 'mic:default' && isSonarMic(device.label))
  }
  const selected = sendDevices.find((device) => device.val === inputDevice)
  return Boolean(selected && isSonarMic(selected.label))
}
