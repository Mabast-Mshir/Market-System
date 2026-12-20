import i18next from "i18next";
import { initReactI18next } from "react-i18next";
import ar from "./locales/ar.json";
import en from "./locales/en.json";

export const RTL_LANGUAGES = ["ar", "ckb", "dv", "fa", "he", "ps", "sd", "ug", "ur", "yi"];

function languageOf(locale: string): string {
  return locale.split(/[-_]/)[0].toLowerCase();
}

export function isRtl(locale: string): boolean {
  return RTL_LANGUAGES.includes(languageOf(locale));
}

export function applyDocumentDirection(locale: string): void {
  document.documentElement.lang = locale;
  document.documentElement.dir = isRtl(locale) ? "rtl" : "ltr";
}

/** Initialises i18next on first call; later calls switch language. Always sets <html lang dir>
 * from the resolved UI language. */
export async function initI18n(locale: string): Promise<void> {
  if (i18next.isInitialized) {
    await i18next.changeLanguage(locale);
  } else {
    await i18next.use(initReactI18next).init({
      lng: locale,
      fallbackLng: "en",
      resources: { en: { translation: en }, ar: { translation: ar } },
      interpolation: { escapeValue: false }, // React escapes
      returnNull: false,
    });
  }
  // Layout must match the text: follow the language actually shown, not the requested one.
  applyDocumentDirection(i18next.resolvedLanguage ?? "en");
}

/** Translated message for an API error: `errors.<code>`, else the server's message. */
export function errorMessage(err: { code: string; message: string }): string {
  return i18next.t(`errors.${err.code}`, { defaultValue: err.message });
}
