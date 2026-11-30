package com.shema.app

import android.content.Context

/**
 * The app's colours (2026-11-29 redesign), the same as the PC screen (server/ui/home.html :root).
 *
 * Light warm paper by default; "soft dark" (lifted, never black) when chosen in Settings → 🌓. The choice is kept in
 * SharedPreferences "shema_theme" and read once per process ([init]); switching recreates the screen.
 * [accent] is the FILL (buttons, bars, with [accentInk] text on it); [accentTx] is the same hue dark enough for text.
 */
object Pal {
    private const val PREFS = "shema_theme"
    @Volatile var dark = false
        private set
    @Volatile private var ready = false

    fun init(c: Context) {
        if (ready) return
        dark = c.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("theme", "light") == "dark"
        ready = true
    }

    fun set(c: Context, d: Boolean) {
        c.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString("theme", if (d) "dark" else "light").apply()
        dark = d; ready = true
    }

    private fun p(light: Long, darkC: Long): Int = (if (dark) darkC else light).toInt()

    val bg get() = p(0xFFF6F3EE, 0xFF1D1A17)
    val surface get() = p(0xFFFFFFFF, 0xFF262220)
    val surface2 get() = p(0xFFF3EFE9, 0xFF2E2926)
    val surface3 get() = p(0xFFE9E3DA, 0xFF3A322B)
    val ink get() = p(0xFF1E1A16, 0xFFF1EAE2)
    val dim get() = p(0xFF4F473E, 0xFFC2B6A8)
    val faint get() = p(0xFF6B6157, 0xFFA99D90)
    val accent get() = p(0xFFE39A50, 0xFFEAA45E)
    val accentTx get() = p(0xFFA35410, 0xFFEFB47A)
    val accentInk get() = p(0xFF2A1A08, 0xFF1B130B)
    val sage get() = p(0xFF3B8062, 0xFF86BBA8)
    val rose get() = p(0xFFB9524A, 0xFFE48A7F)
    val sky get() = p(0xFF3D6FA8, 0xFF8FB3E0)
    val unk get() = p(0xFF8A8076, 0xFF7D7369)
    val line get() = p(0x1A3C2814, 0x1CFFECD6)          // card edges
    val line2 get() = p(0x2B3C2814, 0x33FFECD6)         // button / chip edges
    val line3 get() = p(0x4D3C2814, 0x55FFECD6)         // a stronger edge (unselected picker mark)
    val roseBg get() = p(0xFFFBE9E6, 0xFF3A1F1C)         // a warning card
    val accentA get() = p(0x33E39A50, 0x29EAA45E)       // a chosen part's start / end line
    val accentB get() = p(0x1FE39A50, 0x1AEAA45E)       // lines inside a chosen part
    val accentC get() = p(0x33E39A50, 0x2EEAA45E)       // the chosen window on the timeline
    val skyA get() = p(0x993D6FA8, 0x8C8FB3E0)          // background audio hatching
    /** one colour per speaker (names, timeline lanes). 2026-11-30 QA: the light paper needs the darker set (4.5:1 for
     *  the names, as on the PC screen); the soft dark keeps the light set it was made with */
    val people: List<Int> get() = if (dark) listOf(0xFFEAA45E, 0xFF86BBA8, 0xFF8FB3E0, 0xFFE48A7F, 0xFFC9A3E6, 0xFFD8C37A).map { it.toInt() }
        else listOf(0xFF8F4F12, 0xFF2C6A4F, 0xFF2E5A8C, 0xFF9B3F38, 0xFF6E4A99, 0xFF6B5A10).map { it.toInt() }
}
