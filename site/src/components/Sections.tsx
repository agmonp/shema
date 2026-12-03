import type { ReactNode } from 'react'
import {
  AudioWaveform, Users, ListChecks, Languages, Lock, Search, Smartphone, Laptop,
  Scissors, Ear, Sunset, Star, TrendingUp, CloudOff, KeyRound, type LucideIcon,
} from 'lucide-react'
import DownloadButtons, { useReleaseMeta } from './DownloadButtons'
import AudioDemo from './AudioDemo'
import { CLASSIC_URL, PRICE_YEAR, PRIVACY_URL, SITE_URL, SOURCE_URL, SUPPORT_URL, TRIAL_DAYS, GOOGLE_PLAY_URL, WEB_BUY_URL } from '../config'
import { EN, L } from '../lang'

const ICON = { size: 26, strokeWidth: 1.25 } as const

function Tag({ children }: { children: ReactNode }) {
  return (
    <span className="hairline inline-flex items-center gap-2.5 rounded-full px-3.5 py-1 text-[12px] tracking-[.08em] text-mute">
      <span className="h-1 w-1 rounded-full bg-gold" />
      {children}
    </span>
  )
}

function H2({ a, b, className = '' }: { a: string; b: string; className?: string }) {
  return (
    <h2 className={`mt-6 font-display text-[clamp(34px,4.6vw,60px)] font-medium leading-[1.06] tracking-[-0.02em] text-bone ${className}`}>
      {a}<br /><span className="font-light text-bone/45">{b}</span>
    </h2>
  )
}

/** Bento cell: elevated surface, top-edge light, generous padding, a thin icon without a box. */
function Cell({ icon: Icon, title, children, className = '', accent = false }: {
  icon?: LucideIcon; title?: string; children?: ReactNode; className?: string; accent?: boolean
}) {
  return (
    <article data-reveal data-dense className={`surface flex flex-col rounded-[28px] p-7 md:p-9 ${className}`}>
      {Icon && <Icon {...ICON} className={accent ? 'text-gold' : 'text-bone/70'} aria-hidden="true" />}
      {title && <h3 className={`${Icon ? 'mt-6' : ''} font-display text-[21px] font-medium tracking-tight text-bone`}>{title}</h3>}
      {children}
    </article>
  )
}
const P = ({ children }: { children: ReactNode }) => <p className="mt-2.5 text-[15px] leading-relaxed text-mute">{children}</p>

// ---------------------------------------------------------------- 1. Hero
export function Hero() {
  const meta = useReleaseMeta()
  return (
    <section id="top" data-stage className="relative flex min-h-[100svh] items-end pb-16 pt-20 md:items-center md:pb-0">
      <div className="mx-auto grid w-full max-w-6xl px-4 md:grid-cols-[1.25fr_1fr] md:px-8">
        <div className="pt-[22vh] md:pt-0">
          <div data-hero><Tag>{L('זיכרון קולי פרטי · תמלול עברית על המחשב שלך', 'A private voice memory · transcription on your own PC')}</Tag></div>
          <h1 className="mt-7 font-display text-[clamp(42px,6.6vw,86px)] leading-[1.02] tracking-[-0.03em] text-bone">
            <span data-hero className="block font-semibold">{L('להקשיב לעומק.', 'Listen deeply.')}</span>
            <span data-hero className="block font-normal text-bone/70">{L('לסכם בשנייה.', 'Summarize in a second.')}</span>
            <span data-hero className="block font-light text-bone/45">{L('לצמוח מכל שיחה.', 'Grow from every conversation.')}</span>
          </h1>
          <p data-hero className="mt-7 max-w-[34rem] text-[17px] leading-relaxed text-mute md:text-[18px]">
            {L(
              'שמע מקליט בטלפון, מתמלל בעברית ומסכם על המחשב שלכם, בלי ענן. פגישות עבודה הופכות להחלטות ומשימות. שיחות היום־יום הופכות לתובנות עליכם.',
              'Shema records on your phone, then transcribes and summarizes on your own computer, in English or Hebrew, with no cloud. Work meetings become decisions and tasks. Everyday conversations become insight about yourself.',
            )}
          </p>
          <div data-hero id="hero-cta" className="mt-9">
            <DownloadButtons />
            <p className="mt-4 text-[13px] text-mute">
              {EN
                ? <>{meta && <>Version <bdi>{meta.ver}</bdi> · <bdi>{meta.mb}</bdi> · </>}{TRIAL_DAYS}-day free trial · then {PRICE_YEAR} a year</>
                : <>{meta && <>גרסה <bdi>{meta.ver}</bdi> · <bdi>{meta.mb}</bdi> · </>}{TRIAL_DAYS} ימי ניסיון חינם · אחר כך {PRICE_YEAR} לשנה</>}
            </p>
          </div>
        </div>
      </div>
      <a href="#clarity" className="absolute bottom-7 left-1/2 hidden -translate-x-1/2 flex-col items-center gap-2 text-[11px] tracking-[.24em] text-mute md:flex" aria-label={L('גללו למטה', 'Scroll down')}>
        {L('גללו', 'Scroll')}
        <span className="h-10 w-px bg-gradient-to-b from-bone/40 to-transparent" />
      </a>
    </section>
  )
}

// ---------------------------------------------------------------- 2. Noise -> clarity (asymmetric bento)
const TRANSCRIPT = L(
  [
    ['09:41', 'מיכל', 'בואו נעבור על הלו״ז של הרבעון'],
    ['09:41', 'אורי', 'הגרסה לבטא צריכה לצאת עד ה-15'],
    ['09:42', 'מיכל', 'אז ננעל פיצ׳רים ביום חמישי'],
  ],
  [
    ['09:41', 'Maya', "Let's go over this quarter's schedule"],
    ['09:41', 'Ben', 'The beta has to ship by the 15th'],
    ['09:42', 'Maya', 'Then we freeze features on Thursday'],
  ],
)

export function Clarity() {
  return (
    <section id="clarity" data-stage className="relative px-4 py-28 md:px-8 md:py-44">
      <div className="mx-auto max-w-6xl">
        <div data-reveal data-dense className="max-w-xl max-md:surface max-md:rounded-[28px] max-md:p-6 md:pb-[22vh]">
          <Tag>{L('מרעש לבהירות', 'From noise to clarity')}</Tag>
          <H2 a={L('דיבור חופשי נכנס.', 'Free talk goes in.')} b={L('מבנה ברור יוצא.', 'Clear structure comes out.')} />
          <p className="mt-6 text-[17px] leading-relaxed text-mute">
            {L(
              'שיחה אמיתית היא בלגן: אנשים מדברים יחד, קופצים בין נושאים, וחצי מהחשוב נאמר בדרך אגב. שמע מסדר אותה.',
              'A real conversation is a mess: people talk over each other, jump between topics, and half of what matters is said in passing. Shema puts it in order.',
            )}
          </p>
        </div>

        <div className="mt-[30vh] grid gap-4 md:mt-16 md:grid-cols-6">
          <Cell icon={AudioWaveform} title={L('תמלול עברית, על המחשב שלכם', 'Transcription on your own PC')} className="md:col-span-4 md:row-span-2">
            <P>
              {L(
                'מודל מבוסס ivrit.ai שמותאם לעברית מדוברת רץ אצלכם. בלי חיוב לפי דקה, בלי שליחה החוצה.',
                'Whisper-based models for English and for spoken Hebrew (ivrit.ai) run on your machine. No per-minute fees, nothing sent out.',
              )}
            </P>
            <div className="mt-auto space-y-3 pt-10 text-[14px]">
              {TRANSCRIPT.map(([tm, who, line]) => (
                <p key={line} className="flex items-baseline gap-4 border-t border-white/[.05] pt-3">
                  <span className="tabular-nums text-[12px] text-mute/70" dir="ltr">{tm}</span>
                  <span className="w-10 shrink-0 text-[12px] text-gold">{who}</span>
                  <span className="text-bone/80">{line}</span>
                </p>
              ))}
            </div>
          </Cell>
          <Cell icon={Users} title={L('מי אמר מה', 'Who said what')} className="md:col-span-2">
            <P>{L('מלמדים את שמע קול פעם אחת, והוא משייך משפטים לאנשים בכל השיחות הבאות.', 'Teach Shema a voice once, and it puts names on lines in every conversation after that.')}</P>
          </Cell>
          <Cell icon={Ear} title={L('בלי רעש ושקט', 'No noise, no silence')} className="md:col-span-2">
            <P>{L('הטלפון מזהה דיבור בעצמו ומשמיט שתיקות, טלוויזיה ורעשי רקע לפני שהוא שולח משהו.', 'The phone detects speech by itself and drops silence, TV and background noise before it sends anything.')}</P>
          </Cell>
          <Cell icon={ListChecks} title={L('רק מה שחשוב', 'Only what matters')} accent className="md:col-span-6">
            <div className="mt-3 grid gap-x-10 gap-y-2 text-[15px] text-mute md:grid-cols-[1fr_1fr_1fr]">
              <p>{L('כותרת ועיקרי הדברים, בכמה שורות.', 'A title and the key points, in a few lines.')}</p>
              <p>{L('מי התחייב למה, ועד מתי.', 'Who committed to what, and by when.')}</p>
              <p>{L('משימות שאפשר לסמן כבוצעו.', 'Tasks you can check off.')}</p>
            </div>
          </Cell>
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------- 3. Business + live demo (core on the right)
export function Business() {
  return (
    <section id="business" data-stage className="relative px-4 py-28 md:px-8 md:py-40">
      <div className="mx-auto grid max-w-6xl items-start gap-10 md:grid-cols-[1fr_1.2fr]">
        <div className="hidden md:block" />
        <div className="pt-[30vh] md:pt-0">
          <div data-reveal data-dense className="max-md:surface max-md:rounded-[28px] max-md:p-6">
            <Tag>{L('עסקי ועבודה', 'Business and work')}</Tag>
            <H2 a={L('הפגישה נגמרת.', 'The meeting ends.')} b={L('הסיכום כבר מוכן.', 'The summary is already there.')} />
            <p className="mt-6 max-w-xl text-[17px] leading-relaxed text-mute">
              {L(
                'לוחצים "הקלט פגישה" במחשב או בטלפון. בסוף מחכים לכם סיכום מנהלים, החלטות ומשימות עם שם של מי שאחראי. צריך רק חלק? בוחרים משפט פתיחה ומשפט סוף ומקבלים סיכום וקובץ שמע של הקטע הזה בלבד.',
                'Press "Record a meeting" on the PC or the phone. When it ends you get a summary, the decisions, and tasks with the name of whoever owns them. Need just part of it? Pick a first line and a last line to get a summary and a sound file of only that part.',
              )}
            </p>
          </div>
          <div data-reveal className="mt-10"><AudioDemo /></div>
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------- 4. Personal growth (warm shift, core on the left)
const ME = L(
  [
    { label: 'הקשבה', value: '58%', note: 'מהזמן בשיחות הקשבתם', bar: 0.58 },
    { label: 'טון חיובי', value: '+12%', note: 'לעומת השבוע שעבר', bar: 0.72 },
    { label: 'מילים חדשות', value: '34', note: 'שלא אמרתם החודש', bar: 0.4 },
  ],
  [
    { label: 'Listening', value: '58%', note: 'of your conversation time', bar: 0.58 },
    { label: 'Positive tone', value: '+12%', note: 'compared with last week', bar: 0.72 },
    { label: 'New words', value: '34', note: "you hadn't said this month", bar: 0.4 },
  ],
)

export function Personal() {
  return (
    <section id="personal" data-stage className="relative px-4 py-28 md:px-8 md:py-44">
      <div className="mx-auto grid max-w-6xl items-start gap-12 md:grid-cols-[1.15fr_1fr]">
        <div className="pt-[30vh] md:pt-0">
          <div data-reveal data-dense className="max-md:surface max-md:rounded-[28px] max-md:p-6">
            <Tag>{L('אישי ושיפור אישי', 'Personal growth')}</Tag>
            <H2 a={L('לשמוע את עצמכם.', 'Hear yourself.')} b={L('ולצמוח מזה.', 'And grow from it.')} />
            <p className="mt-6 max-w-xl text-[17px] leading-relaxed text-mute">
              {L(
                'בלשונית "אני" שמע מראה לכם איך אתם מדברים: כמה הקשבתם, באיזה טון, אילו מילים חוזרות, ועם מי השיחות שלכם הכי טובות. לפי יום, שבוע וחודש. בלי שיפוט, רק תמונה בהירה.',
                'The "Me" tab shows how you talk: how much you listened, in what tone, which words keep coming back, and who your best conversations are with. By day, week and month. No judgement, just a clear picture.',
              )}
            </p>
          </div>

          <div className="mt-10 grid gap-4 sm:grid-cols-5">
            <Cell className="sm:col-span-3">
              <div className="flex items-baseline justify-between">
                <p className="font-display text-[19px] font-medium text-bone">{L('השבוע שלי', 'My week')}</p>
                <span className="text-[11px] text-mute/70">{L('דוגמה להמחשה', 'Example')}</span>
              </div>
              <div className="mt-7 space-y-6">
                {ME.map((m) => (
                  <div key={m.label}>
                    <div className="flex items-baseline justify-between">
                      <span className="text-[14px] text-mute">{m.label}</span>
                      <span className="font-display text-[22px] font-light tabular-nums text-bone" dir="ltr">{m.value}</span>
                    </div>
                    <div className="mt-2 h-px bg-white/10">
                      <div data-bar className={`h-px bg-gold ${L('origin-right', 'origin-left')}`} style={{ width: `${m.bar * 100}%` }} />
                    </div>
                    <p className="mt-1.5 text-[12px] text-mute/70">{m.note}</p>
                  </div>
                ))}
              </div>
            </Cell>
            <div className="grid gap-4 sm:col-span-2">
              <Cell icon={Sunset} accent>
                <p className="mt-5 text-[15px] leading-relaxed text-bone/85">{L('בשיחות ערב עם המשפחה הקשבתם יותר, והטון היה רך יותר מבבוקר.', 'In evening talks with family you listened more, and your tone was softer than in the morning.')}</p>
              </Cell>
              <Cell icon={TrendingUp}>
                <p className="mt-5 text-[15px] leading-relaxed text-mute">{L('מגמות לאורך שבועות, ותמונה לפי כל אדם.', 'Trends over weeks, and a picture for each person.')}</p>
              </Cell>
            </div>
          </div>
        </div>
        <div className="hidden md:block" />
      </div>
    </section>
  )
}

/** Phone -> home network (pairing key) -> PC, with the cloud crossed out above the path. */
function PrivacyFlow() {
  const node = (Icon: LucideIcon, label: string, sub: string, gold = false) => (
    <div className="flex flex-col items-center gap-3 text-center">
      <div className={`grid h-16 w-16 place-items-center rounded-full border ${gold ? 'border-gold/45' : 'border-white/[.14]'} bg-obsidian/60`}>
        <Icon size={24} strokeWidth={1.25} className={gold ? 'text-gold' : 'text-bone/80'} aria-hidden="true" />
      </div>
      <div>
        <p className="text-[13px] text-bone/90">{label}</p>
        <p className="mt-0.5 text-[11.5px] text-mute">{sub}</p>
      </div>
    </div>
  )
  // the arrowhead points the way the recordings travel: leftward in Hebrew, rightward in English
  const link = (
    <div className="relative mt-8 flex-1 border-t border-dashed border-gold/55">
      <span className={`absolute top-1/2 h-1.5 w-1.5 -translate-y-1/2 rotate-45 border-gold/70 ${L('left-0 border-b border-l', 'right-0 border-r border-t')}`} />
    </div>
  )
  return (
    <figure className="my-10 md:my-12" aria-label={L('ההקלטות עוברות מהטלפון למחשב שלכם ברשת הביתית, בלי ענן', 'Recordings travel from the phone to your PC over your home network, with no cloud')}>
      <div className="mb-6 flex items-center justify-center gap-2 text-[12px] text-mute">
        <CloudOff size={16} strokeWidth={1.25} aria-hidden="true" />
        <span className="tracking-[.12em]">{L('בלי ענן באמצע', 'No cloud in between')}</span>
      </div>
      <div className="flex items-start justify-between gap-3">
        {node(Smartphone, L('טלפון', 'Phone'), L('מקליט ומסנן', 'Records and filters'))}
        {link}
        {node(KeyRound, L('רשת הבית', 'Home network'), L('מפתח צימוד', 'Pairing key'), true)}
        {link}
        {node(Laptop, L('המחשב שלכם', 'Your PC'), L('מתמלל ושומר', 'Transcribes and stores'))}
      </div>
    </figure>
  )
}

// ---------------------------------------------------------------- 5. Bento + final download
export function Features() {
  return (
    <section id="features" data-stage className="relative px-4 pb-10 pt-28 md:px-8 md:pt-44">
      <div className="mx-auto max-w-6xl">
        <div data-reveal className="max-w-xl">
          <Tag>{L('הכל במקום אחד', 'All in one place')}</Tag>
          <H2 a={L('בנוי לשקט נפשי.', 'Built for peace of mind.')} b={L('ולעבודה של כל יום.', 'And for everyday work.')} />
        </div>

        <div className="mt-14 grid gap-4 md:grid-cols-6">
          <Cell icon={Lock} accent title={L('פרטי מהיסוד. אפס ענן.', 'Private by design. Zero cloud.')} className="md:col-span-4 md:row-span-2">
            <P>
              {L(
                'ההקלטות, התמלילים, חתימות הקול והסיכומים נשמרים רק במחשב שלכם. כל מודלי ה-AI רצים אצלכם. לשמע אין שרת ענן שמקבל את המידע שלכם.',
                'Recordings, transcripts, voice prints and summaries are stored only on your PC. Every AI model runs on your machine. Shema has no cloud server that receives your data.',
              )}
            </P>
            <PrivacyFlow />
            <div className="mt-auto flex flex-wrap gap-2 pt-8 text-[13px] text-bone/70">
              {L(['פרטי לשעה', 'אזורים פרטיים', 'לא להקליט אדם מסוים', 'מחיקה בלחיצה'], ['Private for an hour', 'Private places', "Don't record a certain person", 'Delete in one click']).map((p) => (
                <span key={p} className="hairline rounded-full px-3.5 py-1.5">{p}</span>
              ))}
            </div>
          </Cell>
          <Cell icon={Languages} title={L('עברית מדוברת', 'English and Hebrew')} className="md:col-span-2">
            <P>{L('תמלול שמותאם לעברית של היום־יום, עם דוברים וחותמות זמן. בלי הגבלת דקות.', 'Transcription tuned for everyday speech, with speakers and timestamps. No minute limits.')}</P>
          </Cell>
          <Cell icon={Search} title={L('חפשו ושאלו', 'Search and ask')} className="md:col-span-2">
            <div className="mt-5 space-y-2 text-[14px]">
              <p className="me-auto w-fit rounded-2xl bg-white/[.05] px-3.5 py-2 text-bone/85">{L('מתי הבטחתי לשלוח את המסמך?', 'When did I promise to send the document?')}</p>
              <p className="ms-auto w-fit rounded-2xl border border-gold/25 px-3.5 py-2 text-bone/85">{L('ביום שלישי, בשיחה עם רון: "עד סוף השבוע".', 'On Tuesday, talking with Ron: "by the end of the week".')}</p>
            </div>
          </Cell>
          <Cell className="md:col-span-3">
            <div className="flex items-center gap-3 text-bone/70">
              <Smartphone {...ICON} aria-hidden="true" />
              <span className={`h-px w-8 from-gold/70 to-transparent ${L('bg-gradient-to-l', 'bg-gradient-to-r')}`} />
              <Laptop {...ICON} aria-hidden="true" />
            </div>
            <h3 className="mt-6 font-display text-[21px] font-medium tracking-tight text-bone">{L('טלפון ומחשב, מחוברים', 'Phone and PC, connected')}</h3>
            <P>{L('מחברים ב-QR ברשת הביתית. מחוץ לבית הטלפון שומר בתור ומעביר כשחוזרים, או מסנכרן דרך Tailscale.', 'Pair with a QR code on your home network. Away from home the phone queues recordings and sends them when you are back, or syncs through Tailscale.')}</P>
          </Cell>
          <Cell icon={Scissors} title={L('רק החלק שחשוב', 'Just the part that matters')} className="md:col-span-3">
            <P>{L('בוחרים קטע מתוך שיחה ומקבלים סיכום וקובץ שמע שלו. או משתפים משפט אחד.', 'Pick a part of a conversation and get its summary and a sound file. Or share a single line.')}</P>
            <p className="mt-4 flex items-center gap-2 text-[13px] text-mute"><Star size={15} strokeWidth={1.25} className="text-gold" /> {L('רגע שסימנתם נשמר לתמיד', 'A moment you starred is kept forever')}</p>
          </Cell>
          <Cell className="md:col-span-6 md:flex-row md:items-center md:justify-between">
            <div>
              <p className="font-display text-[34px] font-light tracking-tight text-bone">{PRICE_YEAR} <span className="text-[16px] text-mute">{L('לשנה', '/ year')}</span></p>
              <p className="mt-1 max-w-2xl text-[15px] text-mute">
                {L(
                  `${TRIAL_DAYS} ימי ניסיון חינם מלאים. ניהול המנוי דרך Google Play, ביטול בכל רגע.`,
                  `${TRIAL_DAYS} full days free. One subscription covers the whole home, the PC and the phone: subscribe on the website or in the Android app. Cancel anytime.`,
                )}
              </p>
            </div>
            {EN ? (
              <div className="mt-6 flex flex-wrap gap-3 md:mt-0 md:shrink-0">
                <a href={WEB_BUY_URL} target="_blank" rel="noopener noreferrer" data-shema-event="cta-polar-main" className="w-fit rounded-full bg-gold px-6 py-3 text-[15px] font-medium text-obsidian transition hover:bg-gold-soft">
                  Subscribe on the website
                </a>
                <a href={GOOGLE_PLAY_URL} target="_blank" rel="noopener noreferrer" data-shema-event="cta-play-main" className="w-fit rounded-full border border-gold/50 px-6 py-3 text-[15px] text-gold transition hover:bg-gold hover:text-obsidian">
                  Or on Google Play
                </a>
              </div>
            ) : (
              <a href={GOOGLE_PLAY_URL} target="_blank" rel="noopener noreferrer" data-shema-event="cta-play-main" className="mt-6 w-fit rounded-full border border-gold/50 px-6 py-3 text-[15px] text-gold transition hover:bg-gold hover:text-obsidian md:mt-0">
                להתחיל ניסיון חינם
              </a>
            )}
          </Cell>
        </div>

        {/* final download hub */}
        <div id="download" className="relative mt-36 pb-24 text-center md:mt-56">
          <div data-reveal>
            <h2 className="mx-auto max-w-3xl font-display text-[clamp(40px,6.4vw,80px)] font-medium leading-[1.04] tracking-[-0.03em] text-bone">
              {L('מוכנים לשמוע', 'Ready to hear')}<br /><span className="font-light text-bone/45">{L('את התמונה המלאה?', 'the whole picture?')}</span>
            </h2>
            <p className="mx-auto mt-6 max-w-xl text-[17px] text-mute">{L('שלושה צעדים: מתקינים במחשב, מתקינים בטלפון, וסורקים QR.', 'Three steps: install on the PC, install on the phone, and scan a QR code.')}</p>
            <DownloadButtons className="mt-10 justify-center" />
            <RequirementsNote />
          </div>
        </div>
      </div>
    </section>
  )
}

/** Always-visible, honest requirements + SmartScreen help under the final download buttons. */
function RequirementsNote() {
  const arrow = L('←', '→')
  return (
    <div data-dense className="hairline mx-auto mt-8 max-w-xl rounded-[20px] bg-obsidian/70 px-5 py-4 text-start text-[13.5px] leading-relaxed text-mute">
      <p>
        <span className="text-bone/85">{L('אנדרואיד ו-Windows בלבד.', 'Android + Windows only.')}</span>{' '}
        {L('צריך גם טלפון אנדרואיד וגם מחשב Windows עדכני (כרטיס מסך עוזר).', 'You need both an Android phone and a recent Windows PC (a GPU helps).')}
      </p>
      <p className="mt-2">
        {L('קובץ ההתקנה עוד לא חתום, אז Windows עשוי להציג אזהרת SmartScreen. כך ממשיכים: ', "The installer isn't code-signed yet, so Windows may show a SmartScreen warning. To continue: ")}
        <span className="rounded-md bg-white/[.06] px-1.5 py-0.5 text-bone">{L('מידע נוסף', 'More info')}</span>
        {` ${arrow} `}
        <span className="rounded-md bg-white/[.06] px-1.5 py-0.5 text-bone">{L('הפעל בכל זאת', 'Run anyway')}</span>
        {L('. או מחכים לגרסה החתומה.', '. Or wait for the signed version.')}
      </p>
      <p className="mt-2">
        {L(
          'ספרו לאנשים שאתם מדברים איתם ששמע פועל - זו ההקלטה שלכם, תשמרו על הוגנות.',
          'Tell the people you talk with that Shema is on - it is your recording, keep it fair.',
        )}
      </p>
    </div>
  )
}

// ---------------------------------------------------------------- 6. Objections FAQ (only what FACTS.md says)
const FAQ: { id: string; q: string; a: string }[] = L(
  [
    {
      id: 'platforms',
      q: 'למה רק אנדרואיד ו-Windows?',
      a: 'שמע בנוי משני חלקים: הטלפון מקליט, והמחשב בבית מתמלל ומסכם, כדי שלא יהיה צורך בענן. היום זה אנדרואיד ו-Windows בלבד, וצריך את שניהם.',
    },
    {
      id: 'smartscreen',
      q: 'מה זו האזהרה של Windows בהתקנה?',
      a: 'קובץ ההתקנה (ShemaSetup.exe) עוד לא חתום דיגיטלית, ולכן Windows או Edge עשויים להציג אזהרת SmartScreen. כדי להמשיך: "מידע נוסף" ← "הפעל בכל זאת". אפשר גם לחכות לגרסה החתומה.',
    },
    {
      id: 'privacy',
      q: 'לאן הולכות ההקלטות? ואיך מוחקים?',
      a: 'ההקלטות, התמלילים, חתימות הקול והסיכומים נשמרים רק במחשב שלכם, וכל מודלי ה-AI רצים אצלכם. לשמע אין שרת ענן שמקבל את המידע שלכם. מוחקים הקלטות במכשירים שלכם, בלחיצה.',
    },
    {
      id: 'consent',
      q: 'ומה עם האנשים שאני מדבר איתם?',
      a: 'ספרו לאנשים שאתם מדברים איתם ששמע פועל - זו ההקלטה שלכם, תשמרו על הוגנות. אפשר גם לסמן "פרטי לשעה", אזורים פרטיים, ולא להקליט אדם מסוים.',
    },
    {
      id: 'away',
      q: 'מה קורה מחוץ לבית, או כשהמחשב כבוי?',
      a: 'הטלפון שומר את ההקלטות בתור ומעביר אותן כשחוזרים לרשת הביתית. אפשר גם לסנכרן דרך Tailscale, לבחירתכם.',
    },
    {
      id: 'hardware',
      q: 'איזה מחשב צריך? וכמה זה מהיר?',
      a: 'מחשב Windows עדכני. כרטיס מסך עוזר. המהירות תלויה במחשב, אז לא נבטיח זמן קבוע. ההתקנה מורידה את מודלי התמלול (כמה GB).',
    },
    {
      id: 'names',
      q: 'שמע תמיד יודע מי דיבר?',
      a: 'מלמדים את שמע קול פעם אחת, והוא משייך שמות לשורות בשיחות הבאות. שמות יכולים להיות שגויים או חסרים: שמע מעדיף להשאיר שורה בלי שם מאשר לתת שם לא נכון.',
    },
    {
      id: 'price',
      q: 'כמה זה עולה? ואיך מבטלים?',
      a: '14 ימי ניסיון חינם, ואחר כך $29 לשנה באתר (Polar), או ₪99.90 לשנה ב-Google Play בישראל. מנוי אחד מכסה את הבית, המחשב והטלפון. בלי תשלום לפי דקה. ביטול בכל רגע.',
    },
  ],
  [
    {
      id: 'platforms',
      q: 'Why Android + Windows only?',
      a: 'Shema has two parts: the phone records, and your home PC transcribes and summarizes, so no cloud is needed. Today it is Android + Windows only, and you need both.',
    },
    {
      id: 'smartscreen',
      q: 'What is the Windows warning during setup?',
      a: 'The installer (ShemaSetup.exe) is not code-signed yet, so Windows or Edge may show a SmartScreen warning. To continue: "More info" → "Run anyway". Or wait for the signed version.',
    },
    {
      id: 'privacy',
      q: 'Where do my recordings go? How do I delete them?',
      a: 'Recordings, transcripts, voice prints and summaries are stored only on your PC, and every AI model runs on your machine. Shema has no cloud server that receives your data. You delete recordings on your own devices, in one click.',
    },
    {
      id: 'consent',
      q: 'What about the people I talk with?',
      a: 'Tell the people you talk with that Shema is on - it is your recording, keep it fair. You can also turn on "Private for an hour", set private places, or choose not to record a certain person.',
    },
    {
      id: 'away',
      q: 'What happens away from home, or when the PC is off?',
      a: 'The phone queues recordings and sends them when you are back on your home Wi-Fi. You can also sync through Tailscale, if you choose to.',
    },
    {
      id: 'hardware',
      q: 'What PC do I need? How fast is it?',
      a: 'A recent Windows PC. A GPU helps. Speed depends on your machine, so we do not promise a fixed time. Setup downloads the transcription models (a few GB).',
    },
    {
      id: 'names',
      q: 'Does Shema always know who spoke?',
      a: 'Teach Shema a voice once, and it puts names on lines in later conversations. Names can be wrong or missing: Shema prefers no name over a wrong name.',
    },
    {
      id: 'price',
      q: 'What does it cost? How do I cancel?',
      a: '14-day free trial, then $29 a year on the website (Polar), or ₪99.90 a year on Google Play in Israel. One subscription covers the home, the PC and the phone. No per-minute fees. Cancel anytime.',
    },
  ],
)

export function Faq() {
  return (
    <section id="faq" className="relative px-4 pb-28 pt-10 md:px-8 md:pb-40">
      <div className="mx-auto max-w-3xl">
        <div data-reveal>
          <Tag>{L('שאלות נפוצות', 'FAQ')}</Tag>
          <H2 a={L('שאלות כנות.', 'Honest questions.')} b={L('תשובות ישירות.', 'Straight answers.')} />
        </div>
        <div data-reveal data-dense className="surface mt-12 rounded-[28px] px-6 md:px-9">
          {FAQ.map((f, i) => (
            <details key={f.id} className={`group py-5 ${i ? 'border-t border-white/[.06]' : ''}`}>
              <summary
                data-shema-event="cta-faq-main"
                data-shema-event-title={`FAQ ${f.id}`}
                className="flex cursor-pointer list-none items-center justify-between gap-6 font-display text-[17px] font-medium tracking-tight text-bone marker:hidden [&::-webkit-details-marker]:hidden"
              >
                {f.q}
                <span className="hairline grid h-7 w-7 shrink-0 place-items-center rounded-full text-[15px] text-gold transition group-open:rotate-45" aria-hidden="true">+</span>
              </summary>
              <p className="mt-3 max-w-2xl text-[15px] leading-relaxed text-mute">{f.a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  )
}

export function Footer() {
  return (
    <footer className="relative border-t border-white/[.06] px-4 py-8 text-[13px] text-mute md:px-8">
      <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-4 md:flex-row">
        <p>© 2026 {L('שמע', 'Shema')} · <a href={SITE_URL} className="hover:text-bone" dir="ltr">shema.agmonp.com</a></p>
        <nav className="flex flex-wrap justify-center gap-x-6 gap-y-2">
          <a href={PRIVACY_URL} className="hover:text-bone">{L('מדיניות פרטיות', 'Privacy policy')}</a>
          <a href={CLASSIC_URL} data-shema-event="cta-faq-main" className="hover:text-bone">{L('שאלות נפוצות ופרטים', 'FAQ and details')}</a>
          <a href={SUPPORT_URL} target="_blank" rel="noopener noreferrer" data-shema-event="cta-github-main" className="hover:text-bone">{L('יצירת קשר ותמיכה', 'Contact and support')}</a>
          <a href={SOURCE_URL} target="_blank" rel="noopener noreferrer" className="hover:text-bone">{L('קוד מקור', 'Source code')}</a>
        </nav>
      </div>
    </footer>
  )
}
