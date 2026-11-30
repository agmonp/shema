// Real screenshots of Shema, served from the repo's docs/ folder (the same files the old page used).
// The English page shows the English screenshots (docs/*-en.png).
import { EN } from './lang'

const BASE = 'https://raw.githubusercontent.com/agmonp/shema/main/docs/'

export type Shot = { src: string; title: string; caption: string; w: number; h: number }

const DESKTOP_HE: Shot[] = [
  { src: BASE + 'pc-day.png', title: 'היום ושיחות', caption: 'סיכום יומי וציר זמן של כל השיחות, עם מי ומתי.', w: 1100, h: 1260 },
  { src: BASE + 'pc-conversation.png', title: 'שיחה אחת', caption: 'תמלול מלא עם שמות הדוברים, סיכום, החלטות ומשימות.', w: 1100, h: 1290 },
  { src: BASE + 'pc-search.png', title: 'חיפוש ומשימות', caption: 'חיפוש חופשי ושאלות על כל מה שנאמר, לפי תאריכים.', w: 1100, h: 1100 },
  { src: BASE + 'pc-teach.png', title: 'ללמד קולות', caption: 'משייכים משפט קצר לאדם, ושמע לומד לזהות את הקול.', w: 1100, h: 820 },
  { src: BASE + 'pc-people.png', title: 'אנשים', caption: 'זמני דיבור, שותפים לשיחה ומגמות לאורך זמן.', w: 1100, h: 800 },
  { src: BASE + 'pc-privacy.png', title: 'פרטיות', caption: 'מה נשמר, מה נמחק, ומי ביקש לא להיות מוקלט.', w: 1100, h: 1080 },
]

const MOBILE_HE: Shot[] = [
  { src: BASE + 'phone-segment-pick.png', title: 'בוחרים קטע', caption: 'משפט פתיחה ומשפט סוף, וכל גבול זז ב־5 שניות.', w: 540, h: 1110 },
  { src: BASE + 'phone-segment-summary.png', title: 'סיכום של הקטע', caption: 'סיכום רק של מה שנאמר בקטע, עם שמות הדוברים.', w: 540, h: 1110 },
  { src: BASE + 'phone-line-share.png', title: 'משפט אחד', caption: 'מתקנים מי אמר, או משתפים את הסאונד של השורה.', w: 540, h: 1110 },
]

const DESKTOP_EN: Shot[] = [
  { src: BASE + 'pc-day-en.png', title: 'Today', caption: 'A daily summary and a timeline of every conversation: who, and when.', w: 1440, h: 900 },
  { src: BASE + 'pc-conversation-en.png', title: 'One conversation', caption: 'The full transcript with speaker names, a summary, decisions and tasks.', w: 1440, h: 900 },
  { src: BASE + 'pc-conversation2-en.png', title: 'Who said what', caption: 'Teach a voice once, and later lines by that person get their name.', w: 1440, h: 900 },
  { src: BASE + 'pc-search-en.png', title: 'Search and ask', caption: 'Search everything that was said, or ask a question, by date.', w: 1440, h: 900 },
  { src: BASE + 'pc-people-en.png', title: 'People', caption: 'Talk time, who you talk with, and trends over time.', w: 1440, h: 900 },
]

const MOBILE_EN: Shot[] = [
  { src: BASE + 'phone-segment-pick-en.png', title: 'Pick a part', caption: 'A first line and a last line; each edge moves by 5 seconds.', w: 540, h: 1200 },
  { src: BASE + 'phone-segment-summary-en.png', title: "The part's summary", caption: 'A summary of just what was said in that part, with speaker names.', w: 540, h: 1200 },
  { src: BASE + 'phone-line-share-en.png', title: 'One line', caption: 'Fix who said it, or share the sound of that line.', w: 540, h: 1200 },
]

export const DESKTOP_SCREENSHOTS: Shot[] = EN ? DESKTOP_EN : DESKTOP_HE
export const MOBILE_SCREENSHOTS: Shot[] = EN ? MOBILE_EN : MOBILE_HE
