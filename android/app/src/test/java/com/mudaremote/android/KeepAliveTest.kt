package com.mudaremote.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.assertFalse
import org.junit.Test

class KeepAliveTest {

    @Test
    fun restartedTextWithoutReason() {
        assertEquals(
            "Android closed MudaRemote at 10:15. It started again at 10:30.",
            KeepAlive.restartedText("10:15", "10:30", null)
        )
    }

    @Test
    fun restartedTextAddsHintForPhoneRestrictions() {
        val text = KeepAlive.restartedText("10:15", "10:30", "killed by the system")
        assertTrue(text.contains("Reason: killed by the system."))
        assertTrue(text.contains("Battery Guide"))
    }

    @Test
    fun restartedTextHasNoHintForCrashes() {
        val text = KeepAlive.restartedText("10:15", "10:30", "app crash")
        assertTrue(text.contains("Reason: app crash."))
        assertFalse(text.contains("Battery Guide"))
    }
}
