package com.shema.app

import android.content.Context
import android.net.Uri

object Prefs {
    private fun p(c: Context) = c.getSharedPreferences("home_pro", Context.MODE_PRIVATE)

    fun server(c: Context) = p(c).getString("server", "")!!.trimEnd('/')
    fun token(c: Context) = p(c).getString("token", "")!!
    fun save(c: Context, server: String, token: String) =
        p(c).edit().putString("server", server.trim()).putString("token", token.trim()).apply()
    /** the PC's new home address, found on the Wi-Fi (Finder) and checked with the token */
    fun setServer(c: Context, server: String) = p(c).edit().putString("server", server.trim().trimEnd('/')).apply()

    /** the user pressed Start (and not Off): used after a restart to offer "tap to listen" */
    fun wanted(c: Context) = p(c).getBoolean("wanted", false)
    fun setWanted(c: Context, v: Boolean) = p(c).edit().putBoolean("wanted", v).apply()

    /** the home Wi-Fi (learnt the first time the PC answers on it) */
    fun homeSsid(c: Context) = p(c).getString("home_ssid", "")!!
    fun setHomeSsid(c: Context, v: String) = p(c).edit().putString("home_ssid", v).apply()
    fun autostartDone(c: Context) = p(c).getBoolean("autostart_done", false)
    fun setAutostartDone(c: Context) = p(c).edit().putBoolean("autostart_done", true).apply()

    /** "home": records only at home (the phone that stays). "wearer" (default): the personal phone that goes out with the user. */
    fun role(c: Context) = p(c).getString("role", "wearer")!!
    fun setRole(c: Context, v: String) = p(c).edit().putString("role", v).apply()

    /** private places: JSON [{"n":name,"lat":..,"lon":..,"r":metres}] -- no recording inside them */
    fun zones(c: Context): org.json.JSONArray =
        try { org.json.JSONArray(p(c).getString("zones", "[]")) } catch (e: Exception) { org.json.JSONArray() }
    fun setZones(c: Context, a: org.json.JSONArray) = p(c).edit().putString("zones", a.toString()).apply()

    /** a calendar event whose title has one of these words is private: no recording while it runs */
    fun calWords(c: Context) = p(c).getString("cal_words", "רופא,טיפול,פסיכולוג,עורך דין,רפואי,פרטי,doctor,therapy,lawyer,private")!!
    fun setCalWords(c: Context, v: String) = p(c).edit().putString("cal_words", v).apply()

    /** The PC's Tailscale address, e.g. http://100.x.y.z:8770 (used when the home address does not answer) */
    fun remote(c: Context) = p(c).getString("remote", "")!!.trimEnd('/')
    fun setRemote(c: Context, v: String) = p(c).edit().putString("remote", v.trim()).apply()

    /** the Tailscale address the PC offered in its status reply (PC 1.0.23+), to save only when this phone has none
     *  (one set by the QR or by hand always wins) and it looks like Tailscale's own range, http://100.64-127.x.y:port */
    fun learnRemote(current: String, offered: String): String? {
        if (current.isNotBlank()) return null
        val m = Regex("^http://100\\.(\\d+)\\.\\d+\\.\\d+:\\d+$").find(offered.trim()) ?: return null
        val second = m.groupValues[1].toInt()
        return if (second in 64..127) offered.trim() else null
    }

    /** the address to talk to right now: whichever answered last, else the home one */
    fun base(c: Context) = activeServer.ifEmpty { server(c) }
    /** set by ListenService; kept here so code that runs at boot never reaches the microphone service (Play's Android 15 check) */
    @Volatile var activeServer = ""                      // the address that answered last ("" = none)
    fun flag(c: Context, k: String) = p(c).getBoolean(k, false)
    fun setFlag(c: Context, k: String) = p(c).edit().putBoolean(k, true).apply()
    fun digestDay(c: Context) = p(c).getString("digest_day", "")!!
    fun setDigestDay(c: Context, v: String) = p(c).edit().putString("digest_day", v).apply()

    fun paired(c: Context) = server(c).isNotEmpty() && token(c).isNotEmpty()

    /** "השהה": nothing is recorded until the user resumes (kept across restarts) */
    fun paused(c: Context) = p(c).getBoolean("paused", false)
    fun setPaused(c: Context, v: Boolean) = p(c).edit().putBoolean("paused", v).apply()
    fun clearFlag(c: Context, k: String) = p(c).edit().putBoolean(k, false).apply()

    /** Commercial & Google Play Compliance preferences */
    fun isSubscribed(c: Context) = p(c).getBoolean("is_subscribed", false)
    fun setSubscribed(c: Context, v: Boolean) = p(c).edit().putBoolean("is_subscribed", v).apply()
    /** 2026-11-30: the paired PC holds a Shema Pro key from the website -> this phone is open too, until this time (ms) */
    fun pcProUntil(c: Context) = p(c).getLong("pc_pro_until", 0L)
    fun setPcProUntil(c: Context, v: Long) = p(c).edit().putLong("pc_pro_until", v).apply()

    /** the gift code this phone got (Gift.kt checks it every time) */
    fun gift(c: Context) = p(c).getString("gift_code", "")!!
    fun setGift(c: Context, v: String) = p(c).edit().putString("gift_code", v).apply()
    /** only for a phone without ANDROID_ID */
    fun fallbackId(c: Context): String = p(c).getString("fallback_id", null)
        ?: java.util.UUID.randomUUID().toString().also { p(c).edit().putString("fallback_id", it).apply() }

    fun firstInstallTime(c: Context): Long {
        val t = p(c).getLong("first_install_time", 0L)
        if (t == 0L) {
            val now = System.currentTimeMillis()
            p(c).edit().putLong("first_install_time", now).apply()
            return now
        }
        return t
    }

    /** Play In-App Review: asked right after reading a conversation, from the 3rd one and 3 days after install, at most
     *  once in 90 days (Play also limits how often its window appears; it may show nothing) */
    fun convOpens(c: Context) = p(c).getInt("conv_opens", 0)
    fun convOpened(c: Context) = p(c).edit().putInt("conv_opens", convOpens(c) + 1).apply()
    fun reviewDue(c: Context): Boolean {
        val now = System.currentTimeMillis(); val day = 86_400_000L
        return convOpens(c) >= 3 && now - firstInstallTime(c) >= 3 * day && now - p(c).getLong("review_at", 0L) >= 90 * day
    }
    fun setReviewAsked(c: Context) = p(c).edit().putLong("review_at", System.currentTimeMillis()).apply()

    fun isDisclosureAccepted(c: Context) = p(c).getBoolean("disclosure_accepted", false)
    fun setDisclosureAccepted(c: Context, v: Boolean) = p(c).edit().putBoolean("disclosure_accepted", v).apply()

    // ---- local-only attribution (2026-12-03). Kept on this phone only: never sent anywhere. The user sees it only in
    //      "Copy support & feedback info", which copies text to the clipboard and sends nothing by itself.
    /** the raw Google Play install referrer, e.g. "utm_source=lp-therapists&utm_medium=landing&utm_campaign=EXP-001" */
    fun installReferrer(c: Context) = p(c).getString("install_referrer", "")!!
    fun utmSource(c: Context) = p(c).getString("utm_source", "")!!
    fun utmMedium(c: Context) = p(c).getString("utm_medium", "")!!
    fun utmCampaign(c: Context) = p(c).getString("utm_campaign", "")!!
    /** stores the raw referrer and whatever utm_* values parse cleanly out of it */
    fun setInstallReferrer(c: Context, raw: String) {
        val u = parseReferrerUtm(raw)
        p(c).edit().putString("install_referrer", raw.take(512))
            .putString("utm_source", u["utm_source"] ?: "").putString("utm_medium", u["utm_medium"] ?: "")
            .putString("utm_campaign", u["utm_campaign"] ?: "").apply()
    }
    /** asked Google Play once (whatever the answer): never ask again */
    fun referrerChecked(c: Context) = p(c).getBoolean("referrer_checked", false)
    fun setReferrerChecked(c: Context) = p(c).edit().putBoolean("referrer_checked", true).apply()
    /** "How did you hear about Shema?": one of HEARD_FROM's codes, "skipped", or "" (not asked yet) */
    fun heardFrom(c: Context) = p(c).getString("heard_from", "")!!
    fun setHeardFrom(c: Context, v: String) = p(c).edit().putString("heard_from", v).apply()
    /** the answers (code -> Hebrew label; Lang translates the label). The PC uses the same codes. */
    val HEARD_FROM = linkedMapOf(
        "linkedin" to "LinkedIn", "facebook" to "קבוצת פייסבוק", "reddit_hn" to "Reddit / HN", "ivrit_ai" to "ivrit.ai",
        "friend" to "חבר / קולגה", "play_search" to "Google Play / חיפוש", "other" to "אחר")

    /** utm_source / utm_medium / utm_campaign out of a Play install referrer. Accepts the plain form
     *  ("utm_source=a&utm_campaign=b") and the URL-encoded one ("utm_source%3Da%26utm_campaign%3Db"); values are
     *  URL-decoded, trimmed, limited to 64 characters of letters, digits, '.', '_', '-' and spaces; anything else is dropped. */
    fun parseReferrerUtm(raw: String?): Map<String, String> {
        if (raw.isNullOrBlank()) return emptyMap()
        var s = raw.trim()
        if (!s.contains('=') && s.contains("%3D", ignoreCase = true)) s = dec(s) ?: return emptyMap()
        val out = LinkedHashMap<String, String>()
        for (part in s.split('&')) {
            val i = part.indexOf('=')
            if (i <= 0) continue
            val k = (dec(part.substring(0, i)) ?: continue).trim().lowercase()
            if (k != "utm_source" && k != "utm_medium" && k != "utm_campaign") continue
            val v = (dec(part.substring(i + 1)) ?: continue).trim()
            if (v.isEmpty() || v.length > 64 || !Regex("^[\\p{L}\\p{N}._\\- ]+$").matches(v)) continue
            if (k !in out) out[k] = v
        }
        return out
    }
    private fun dec(s: String): String? =
        try { java.net.URLDecoder.decode(s, "UTF-8") } catch (e: Exception) { null }

    /** shema://pair?server=http://<LAN-IP>:8770&remote=http://<tailscale-ip>:8770&token=<token> -> (server, remote, token) */
    fun parsePair(s: String?): Triple<String, String, String>? {
        if (s.isNullOrBlank()) return null
        return try {
            val u = Uri.parse(s.trim())
            if (u.scheme != "shema" || u.host != "pair") return null
            val server = u.getQueryParameter("server").orEmpty().trim().trimEnd('/')
            val remote = u.getQueryParameter("remote").orEmpty().trim().trimEnd('/')
            val token = u.getQueryParameter("token").orEmpty().trim()
            val okUrl = { x: String -> x.startsWith("http://") || x.startsWith("https://") }
            if (!okUrl(server) || token.isEmpty() || (remote.isNotEmpty() && !okUrl(remote))) null else Triple(server, remote, token)
        } catch (e: Exception) { null }
    }
}
