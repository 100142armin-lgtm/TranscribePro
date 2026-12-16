/**
 * ASR/MT language codes + i18n helpers.
 * UI labels come from translation keys `lang.{code}` so the app language stays consistent.
 */

export const LANGUAGE_CODES = [
  'auto',
  'zh',
  'en',
  'ja',
  'ko',
  'fr',
  'de',
  'es',
  'ru',
  'pt-PT',
  'pt-BR',
  'it',
  'vi',
  'th',
  'ar',
  'hi',
  'id',
  'ms',
  'tr',
  'nl',
  'pl',
  'sv',
  'da',
  'fi',
  'no',
  'cs',
  'mg',
  'sw',
  'fil',
  'uk',
  'ne',
  'ro',
  'bg',
  'my',
  'hu',
  'el',
  'sr',
  'sk',
  'mn',
  'hmn',
  'he',
  'km',
  'lo',
  'hr',
  'ka',
  'hy',
  'lt',
  'ht',
] as const;

export type LanguageCode = (typeof LANGUAGE_CODES)[number];

/** @deprecated Prefer LANGUAGE_CODES + langLabel(); kept for gradual migration */
export const LANGUAGES: { code: string; label: string }[] = LANGUAGE_CODES.map((code) => ({
  code,
  label: code,
}));

export type TranslateFn = (key: string, fallback?: string, params?: Record<string, string | number>) => string;

/** English fallbacks when a locale file is missing a key */
const LANG_FALLBACKS: Record<string, string> = {
  auto: 'Auto-detect',
  zh: 'Chinese (Simplified)',
  en: 'English',
  ja: 'Japanese',
  ko: 'Korean',
  fr: 'French',
  de: 'German',
  es: 'Spanish',
  ru: 'Russian',
  pt: 'Portuguese (European / African)',
  'pt-PT': 'Portuguese (European / African)',
  'pt-BR': 'Portuguese (Brazil)',
  it: 'Italian',
  vi: 'Vietnamese',
  th: 'Thai',
  ar: 'Arabic',
  hi: 'Hindi',
  id: 'Indonesian',
  ms: 'Malay',
  tr: 'Turkish',
  nl: 'Dutch',
  pl: 'Polish',
  sv: 'Swedish',
  da: 'Danish',
  fi: 'Finnish',
  no: 'Norwegian',
  cs: 'Czech',
  mg: 'Malagasy',
  sw: 'Swahili',
  fil: 'Filipino',
  uk: 'Ukrainian',
  ne: 'Nepali',
  ro: 'Romanian',
  bg: 'Bulgarian',
  my: 'Burmese',
  hu: 'Hungarian',
  el: 'Greek',
  sr: 'Serbian',
  sk: 'Slovak',
  mn: 'Mongolian',
  hmn: 'Hmong',
  he: 'Hebrew',
  km: 'Khmer',
  lo: 'Lao',
  hr: 'Croatian',
  ka: 'Georgian',
  hy: 'Armenian',
  lt: 'Lithuanian',
  ht: 'Haitian Creole',
  general: 'General',
};

export function normalizeUiLangCode(code: string | undefined | null, fallback = ''): string {
  const raw = String(code || '').trim();
  if (!raw) return fallback;
  const lowered = raw.toLowerCase().replace('_', '-');
  if (lowered === 'pt' || lowered === 'pt-pt') return 'pt-PT';
  if (lowered === 'pt-br') return 'pt-BR';
  return raw;
}

export function langLabel(t: TranslateFn, code: string): string {
  const key = code === '' || code === 'general' ? 'lang.general' : `lang.${code}`;
  const fallback = LANG_FALLBACKS[code || 'general'] || code;
  return t(key, fallback);
}

export function languageOptions(t: TranslateFn, opts?: { includeAuto?: boolean; includeGeneral?: boolean }) {
  const includeAuto = opts?.includeAuto !== false;
  const includeGeneral = opts?.includeGeneral === true;
  const codes = LANGUAGE_CODES.filter((c) => includeAuto || c !== 'auto');
  const list = codes.map((code) => ({ code, label: langLabel(t, code) }));
  if (includeGeneral) {
    return [{ code: '', label: langLabel(t, 'general') }, ...list.filter((l) => l.code !== 'auto')];
  }
  return list;
}

export const COLOR_OPTION_KEYS = [
  { key: 'color.white', value: '#ececec', fallback: 'White' },
  { key: 'color.blue', value: '#4fc3f7', fallback: 'Blue' },
  { key: 'color.yellow', value: '#ffd54f', fallback: 'Yellow' },
  { key: 'color.green', value: '#81c784', fallback: 'Green' },
  { key: 'color.pink', value: '#f06292', fallback: 'Pink' },
  { key: 'color.purple', value: '#ba68c8', fallback: 'Purple' },
] as const;

export function colorOptions(t: TranslateFn) {
  return COLOR_OPTION_KEYS.map((c) => ({
    label: t(c.key, c.fallback),
    value: c.value,
  }));
}
