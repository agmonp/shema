package com.shema.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The Play install referrer -> utm_* (local only; see InstallAttribution). Links from shema-ops measurement-plan.md. */
class AttributionTest {
    private val therapists = mapOf("utm_source" to "lp-therapists", "utm_medium" to "landing", "utm_campaign" to "EXP-001")

    @Test fun plainReferrer() {
        assertEquals(therapists, Prefs.parseReferrerUtm("utm_source=lp-therapists&utm_medium=landing&utm_campaign=EXP-001"))
    }

    @Test fun urlEncodedReferrer() {   // as written in the landing page's Play link: &referrer=utm_source%3D...
        assertEquals(therapists, Prefs.parseReferrerUtm("utm_source%3Dlp-therapists%26utm_medium%3Dlanding%26utm_campaign%3DEXP-001"))
        assertEquals(mapOf("utm_source" to "lp-lawyers", "utm_medium" to "landing", "utm_campaign" to "EXP-002"),
            Prefs.parseReferrerUtm("utm_source%3Dlp-lawyers%26utm_medium%3Dlanding%26utm_campaign%3DEXP-002"))
        assertEquals("lp-self-improvement",
            Prefs.parseReferrerUtm("utm_source%3Dlp-self-improvement%26utm_medium%3Dlanding%26utm_campaign%3DEXP-003")["utm_source"])
    }

    @Test fun encodedValuesInsidePlainForm() {
        assertEquals(mapOf("utm_source" to "facebook group", "utm_campaign" to "EXP-001"),
            Prefs.parseReferrerUtm("utm_source=facebook%20group&utm_campaign=EXP-001"))
    }

    @Test fun organicPlayInstall() {
        assertEquals(mapOf("utm_source" to "google-play", "utm_medium" to "organic"),
            Prefs.parseReferrerUtm("utm_source=google-play&utm_medium=organic"))
    }

    @Test fun emptyAndBlank() {
        assertTrue(Prefs.parseReferrerUtm(null).isEmpty())
        assertTrue(Prefs.parseReferrerUtm("").isEmpty())
        assertTrue(Prefs.parseReferrerUtm("   ").isEmpty())
        assertTrue(Prefs.parseReferrerUtm("utm_source=&utm_campaign=").isEmpty())
    }

    @Test fun malformed() {
        assertTrue(Prefs.parseReferrerUtm("garbage").isEmpty())
        assertTrue(Prefs.parseReferrerUtm("=x&&=&utm_source").isEmpty())
        assertTrue(Prefs.parseReferrerUtm("utm_source=%E0%A4%A").isEmpty())              // broken % escape
        assertTrue(Prefs.parseReferrerUtm("utm_source=<script>alert(1)</script>").isEmpty())
        assertTrue(Prefs.parseReferrerUtm("utm_source=" + "a".repeat(65)).isEmpty())
        assertEquals(mapOf("utm_campaign" to "EXP-003"), Prefs.parseReferrerUtm("gclid=abc&utm_campaign=EXP-003&utm_term=x"))
    }

    @Test fun firstValueWins() {
        assertEquals(mapOf("utm_source" to "a"), Prefs.parseReferrerUtm("utm_source=a&utm_source=b"))
    }
}
