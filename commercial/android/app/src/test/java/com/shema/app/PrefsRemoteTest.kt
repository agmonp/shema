package com.shema.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** PC 1.0.23 sends its Tailscale address in the status reply; the phone keeps it only when it has none. */
class PrefsRemoteTest {
    @Test fun savesWhenNone() {
        assertEquals("http://100.84.233.10:8770", Prefs.learnRemote("", "http://100.84.233.10:8770"))
    }

    @Test fun neverReplacesOne() {
        assertNull(Prefs.learnRemote("http://100.1.2.3:8770", "http://100.84.233.10:8770"))
    }

    @Test fun onlyTailscaleRange() {
        assertNull(Prefs.learnRemote("", ""))
        assertNull(Prefs.learnRemote("", "http://192.168.1.5:8770"))
        assertNull(Prefs.learnRemote("", "http://100.12.0.1:8770"))       // public 100.x, not Tailscale
        assertNull(Prefs.learnRemote("", "http://100.64.0.1:8770/evil"))
        assertEquals("http://100.127.255.1:8771", Prefs.learnRemote("", "http://100.127.255.1:8771"))
    }
}
