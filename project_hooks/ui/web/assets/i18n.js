export const LANGUAGE_KEY = "workflow-monitor.language";
export const DEFAULT_LANGUAGE = "zh-CN";

export function normalizeLanguage(value) {
  return value === "en" ? "en" : DEFAULT_LANGUAGE;
}

export function loadLanguage(storage = globalThis.localStorage) {
  try {
    return normalizeLanguage(storage?.getItem(LANGUAGE_KEY));
  } catch {
    return DEFAULT_LANGUAGE;
  }
}

export function saveLanguage(language, storage = globalThis.localStorage) {
  const normalized = normalizeLanguage(language);
  try {
    storage?.setItem(LANGUAGE_KEY, normalized);
  } catch {
    // WebView storage can be unavailable in hardened or transient profiles.
  }
  return normalized;
}
