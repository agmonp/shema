package com.shema.app

import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.content.Context
import android.text.Editable
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextWatcher
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import java.util.Collections
import java.util.WeakHashMap

/**
 * The app in English (2026-11-29), the same way as the PC screen (server/ui/i18n.js).
 *
 * The phone's own language decides until the user picks (Hebrew phone -> Hebrew, any other -> English). Settings →
 * "🌐 English" / "🌐 עברית" (or the first-run welcome) switches; the choice is kept in SharedPreferences "shema_lang". The screens keep building their Hebrew text exactly as before, and this object
 * translates what reaches the screen: every TextView in an activity or an [LDialog] (text, hint, description,
 * and every later setText), plus toasts, notifications, tiles and menus, which call [t] directly.
 * Only UI wording is translated: what was said (transcripts, summaries, names) stays in its language.
 *   1. PAT: whole patterns where English word order differs ("לפני 5 דק׳" -> "5 min ago")
 *   2. phrases (2+ words) from assets/i18n_en.json, longest first, on whole Hebrew words only
 *   3. single words only when every Hebrew word left is a known label ("אני אשלח מחר" stays whole)
 *   A text that would keep more than 3 Hebrew words is left as it was: that is spoken content.
 * assets/i18n_en.json = the PC's dictionary + i18n_android.json (tools/build_i18n.py builds it).
 */
object Lang {
    private const val PREFS = "shema_lang"
    @Volatile var en = false
        private set
    @Volatile private var ready = false
    private var map: Map<String, String> = emptyMap()
    private var reMulti: Regex? = null
    private var reSingle: Regex? = null
    private val HEB = Regex("[\\u0590-\\u05FF]")
    private val HEB_WORDS = Regex("[\\u0590-\\u05FF][\\u0590-\\u05FF\"'/-]*")
    private val PAT = listOf(
        Regex("לפני (\\d+) שנ׳") to "$1 s ago",
        Regex("לפני (\\d+) דק׳") to "$1 min ago",
        Regex("לפני (\\d+) שעות") to "$1 h ago",
        Regex("לפני (\\d+) ימים") to "$1 days ago",
        Regex("עוד (\\d+) ימים") to "$1 days left",            // the trial pill (QC: it read "left: 14 days")
        Regex("(\\d+) משפטים ללמד") to "$1 lines to teach",
        Regex("(\\d+) שיחות") to "$1 conversations",
        Regex("חלק (\\d+) מתוך (\\d+)") to "Part $1 of $2",
        Regex("(\\d+) נבחרו") to "$1 selected",
        Regex("נבחרו (\\d+)") to "$1 selected",
        Regex("(^|[\\s(])מ-(?=[A-Za-z])") to "$1from ",
    )

    /** reads the choice (and the dictionary when English); cheap after the first call */
    fun init(c: Context) {
        if (ready) return
        synchronized(this) {
            if (ready) return
            // 2026-11-29: no choice yet -> the phone's language (Hebrew phone -> Hebrew, any other -> English);
            // the 🌐 button's choice is kept and always wins
            val sys = java.util.Locale.getDefault().language.let { it == "he" || it == "iw" }
            val saved = c.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("lang", null)
            en = (saved ?: if (sys) "he" else "en") == "en"
            if (en) load(c)
            ready = true
        }
    }

    fun set(c: Context, english: Boolean) {
        c.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString("lang", if (english) "en" else "he").apply()
        synchronized(this) { en = english; if (english && map.isEmpty()) load(c); ready = true }
    }

    /** the layout direction the screens use (they used to fix RTL) */
    val dir: Int get() = if (en) View.LAYOUT_DIRECTION_LTR else View.LAYOUT_DIRECTION_RTL

    /** the back arrow points to where the reading starts */
    val back: String get() = if (en) "←" else "→"

    private fun load(c: Context) {
        val m = HashMap<String, String>()
        try {
            val a = JSONArray(c.applicationContext.assets.open("i18n_en.json").bufferedReader(Charsets.UTF_8).readText())
            for (i in 0 until a.length()) {
                val p = a.getJSONArray(i); val k = p.getString(0)
                if (k.length >= 2 && !m.containsKey(k)) m[k] = p.getString(1)
            }
        } catch (e: Exception) { /* no dictionary: the screens stay in Hebrew */ }
        map = m
        val (multi, single) = m.keys.partition { HEB_WORDS.findAll(it).count() > 1 }
        // whole words: no Hebrew letter may touch a key's Hebrew edge (an edge that is punctuation, as in
        // ". הקש כדי…", may follow a Hebrew word)
        val letter = Regex("[\\u0591-\\u05EA]")
        fun edge(k: String) = (if (letter.matches(k.take(1))) "(?<![\\u0591-\\u05EA])" else "") + Regex.escape(k) +
            (if (letter.matches(k.takeLast(1))) "(?![\\u0591-\\u05EA])" else "")
        fun words(l: List<String>) = if (l.isEmpty()) null else
            Regex("(?:" + l.sortedByDescending { it.length }.joinToString("|") { edge(it) } + ")")
        reMulti = words(multi); reSingle = words(single)
    }

    private fun expand(rep: String, m: MatchResult) = Regex("\\$(\\d)").replace(rep) { g -> m.groupValues.getOrElse(g.groupValues[1].toInt()) { "" } }

    /** replace every match in place, last first, so spans (bold names, colours) keep their places */
    private fun apply(sb: SpannableStringBuilder, re: Regex, rep: (MatchResult) -> String?) {
        for (m in re.findAll(sb.toString()).toList().asReversed()) rep(m)?.let { sb.replace(m.range.first, m.range.last + 1, it) }
    }

    /** the English of a UI text (itself in Hebrew mode, or when it is spoken content) */
    fun t(s: CharSequence): CharSequence {
        if (!en || !HEB.containsMatchIn(s)) return s
        val str = s.toString(); val trimmed = str.trim()
        val sb = SpannableStringBuilder(s)
        val whole = map[trimmed]
        if (whole != null) {
            val i = str.indexOf(trimmed); sb.replace(i, i + trimmed.length, whole)
            return if (s is Spanned) sb else sb.toString()
        }
        for ((re, rep) in PAT) apply(sb, re) { expand(rep, it) }
        reMulti?.let { re -> apply(sb, re) { map[it.value] } }
        val left = HEB_WORDS.findAll(sb).count()
        if (left > 0) {
            val single = reSingle
            if (single != null && !HEB.containsMatchIn(single.replace(sb.toString(), ""))) apply(sb, single) { map[it.value] }
            else if (sb.toString() == str || left > 3) return s
        }
        return if (s is Spanned) sb else sb.toString()
    }

    fun s(s: String): String = t(s).toString()

    /** a quote of what was said: Hebrew gershayim, or English quote marks (״ is a right-to-left letter: in English it
     *  turned the whole line around, "”.about two weeks”") */
    fun q(s: String): String = if (en) "“$s”" else "״$s״"

    fun toast(c: Context, text: CharSequence, duration: Int): Toast { init(c); return Toast.makeText(c, t(text), duration) }
    fun toast(c: Context, resId: Int, duration: Int): Toast = Toast.makeText(c, resId, duration)

    // ------------------------------------------------------------ screens: translate what is drawn
    private val watched: MutableSet<TextView> = Collections.newSetFromMap(WeakHashMap())
    private var busy = false

    /** call right after super.onCreate: every view this activity ever shows is translated */
    fun attach(a: Activity) {
        init(a)
        Pal.init(a)
        // the bars around the app follow the palette (light paper: dark icons on it)
        a.window.statusBarColor = Pal.bg; a.window.navigationBarColor = Pal.bg
        if (android.os.Build.VERSION.SDK_INT >= 23) {
            var f = a.window.decorView.systemUiVisibility
            f = if (Pal.dark) f and View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR.inv() else f or View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
            if (android.os.Build.VERSION.SDK_INT >= 26)
                f = if (Pal.dark) f and View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR.inv() else f or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
            a.window.decorView.systemUiVisibility = f
        }
        a.window.decorView.setBackgroundColor(Pal.bg)
        if (!en) return
        root(a.window.decorView)
    }

    /** dialogs live in their own window */
    fun dialog(d: Dialog) {
        init(d.context)
        if (!en) return
        d.window?.decorView?.let { root(it) }
    }

    private fun root(v: View) {
        v.layoutDirection = dir
        v.viewTreeObserver.addOnGlobalLayoutListener { walk(v) }
    }

    private fun walk(v: View) {
        v.contentDescription?.let { d -> if (HEB.containsMatchIn(d)) t(d).let { if (it !== d) v.contentDescription = it } }
        if (v is TextView) watch(v)
        if (v is ViewGroup) for (i in 0 until v.childCount) walk(v.getChildAt(i))
    }

    private fun watch(tv: TextView) {
        tv.hint?.let { h -> if (HEB.containsMatchIn(h)) t(h).let { if (it !== h) tv.hint = it } }
        if (tv is EditText || !watched.add(tv)) return            // what the user types is theirs
        fix(tv)
        tv.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(e: Editable?) { if (!busy) fix(tv) }
        })
    }

    private fun fix(tv: TextView) {
        val cur = tv.text ?: return
        val out = t(cur)
        if (out !== cur && out.toString() != cur.toString()) {
            busy = true
            try { tv.text = out } finally { busy = false }
        }
    }
}

/** AlertDialog.Builder whose dialogs are translated like the screens */
class LDialog(c: Context) : AlertDialog.Builder(c) {
    override fun create(): AlertDialog = super.create().also { Lang.dialog(it) }
}
