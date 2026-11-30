// Every outward link on the page lives here. Change a URL once, it changes everywhere.
import { L } from './lang'

/** Windows installer (newest GitHub release). */
export const DESKTOP_DOWNLOAD_URL =
  'https://github.com/agmonp/shema/releases/latest/download/ShemaSetup.exe'

/** Shema Pro on Google Play. */
export const GOOGLE_PLAY_URL =
  'https://play.google.com/store/apps/details?id=app.shema.listener'

/** Shema Pro on the website (Polar checkout, $29/yr); the English page offers it next to Google Play. */
export const WEB_BUY_URL =
  'https://buy.polar.sh/polar_cl_uxXzW8eGWDl9Az6Sh6j3xcp30zE90IzPYTlM51Ec69a'

export const SITE_URL = L('https://shema.agmonp.com/', 'https://shema.agmonp.com/en.html')
export const PRIVACY_URL = L('privacy.html', 'privacy-en.html')
/** The longer page with the FAQ and install notes. */
export const CLASSIC_URL = L('classic.html', 'en-classic.html')
/** The same page in the other language; ?lang= remembers the choice (see the script in index.html / en.html). */
export const OTHER_LANG_URL = L('en.html?lang=en', 'index.html?lang=he')
export const SUPPORT_URL = 'https://github.com/agmonp/shema/issues'
export const SOURCE_URL = 'https://github.com/agmonp/shema'
export const RELEASES_API = 'https://api.github.com/repos/agmonp/shema/releases/latest'

export const PRICE_YEAR = L('₪99.90', '$29')
export const TRIAL_DAYS = 14
