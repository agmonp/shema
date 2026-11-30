// One build, two pages: index.html (Hebrew, RTL) and en.html (English, LTR).
// The page's <html lang> decides which text every component shows.

export const EN = typeof document !== 'undefined' && document.documentElement.lang === 'en'

/** Pick the Hebrew or the English text for this page. */
export const L = <T,>(he: T, en: T): T => (EN ? en : he)
