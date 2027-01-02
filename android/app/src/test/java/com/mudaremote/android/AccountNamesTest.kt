package com.mudaremote.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AccountNamesTest {

    @Test
    fun fingerprintMatchesThePythonSide() {
        // hashlib.sha256(b"token-A").hexdigest()[:16]
        assertEquals("ee718602fc388f86", AccountNames.fingerprint(" token-A "))
        assertEquals("", AccountNames.fingerprint("  "))
    }

    @Test
    fun namesAreReadByFingerprint() {
        val state = """{"version": 1, "accounts": {
            "1": {"discord_name": {"name": "alice", "fp": "ee718602fc388f86"}},
            "2": {"discord_name": {"name": "", "fp": "ffff"}},
            "3": {"fast_setup": {"done": true}}}}"""
        val names = AccountNames.parse(state)
        assertEquals(mapOf("ee718602fc388f86" to "alice"), names)
        assertEquals("alice", AccountNames.nameFor(names, "token-A"))
        assertEquals("", AccountNames.nameFor(names, "token-B"))
    }

    @Test
    fun unreadableStateGivesNoNames() {
        assertTrue(AccountNames.parse("not json").isEmpty())
        assertTrue(AccountNames.parse("{}").isEmpty())
    }
}
