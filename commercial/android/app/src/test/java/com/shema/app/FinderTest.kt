package com.shema.app

import org.junit.Assert.assertEquals
import org.junit.Test

class FinderTest {
    /** must match server/discovery.py pair_id("test-token-123") */
    @Test fun pairIdMatchesServer() {
        assertEquals("dd28283f04e0b66d", Finder.pairId("test-token-123"))
    }
}
