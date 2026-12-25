/**
 * Product / distribution constants shared by UI (About, Support, updates copy).
 * Override at build/runtime via env where noted in config.py / electron main.
 */
export const APP_VERSION = '2.1.1'
export const APP_DISPLAY_NAME = 'TranscribePro2.0'

/** GitHub owner/repo used for Releases + Issues links (override with TRANSCRIBEPRO_GITHUB_REPO). */
export const DEFAULT_GITHUB_REPO = '100142armin-lgtm/TranscribePro'

export function githubRepo(): string {
  // Vite injects only VITE_* at build; keep a single default for BYO open-source links.
  const fromEnv = (import.meta as any)?.env?.VITE_GITHUB_REPO as string | undefined
  return (fromEnv || DEFAULT_GITHUB_REPO).trim() || DEFAULT_GITHUB_REPO
}

export function githubReleasesUrl(): string {
  return `https://github.com/${githubRepo()}/releases`
}

export function githubIssuesUrl(): string {
  return `https://github.com/${githubRepo()}/issues`
}

export function githubRepoUrl(): string {
  return `https://github.com/${githubRepo()}`
}

export function githubLatestApiUrl(): string {
  return `https://api.github.com/repos/${githubRepo()}/releases/latest`
}
