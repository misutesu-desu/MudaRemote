package com.mudaremote.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdateCoreTest {

    private val repo = "misutesu-desu/MudaRemote"
    private val signer = "aefcfd68eae4fcddf789a654b90c4818fa128aca9e52bceb2767b39ff6587839"
    private val other = "0".repeat(64)

    @Test
    fun onlyReleaseAssetsOfTheRepositoryAreAllowed() {
        assertTrue(AppUpdateCore.isAllowedApkUrl("https://github.com/$repo/releases/download/v5.3.11/Mudaremote.apk", repo))
        assertFalse(AppUpdateCore.isAllowedApkUrl("http://github.com/$repo/releases/download/v5.3.11/Mudaremote.apk", repo))
        assertFalse(AppUpdateCore.isAllowedApkUrl("https://github.com/someone/else/releases/download/v1/app.apk", repo))
        assertFalse(AppUpdateCore.isAllowedApkUrl("https://example.com/$repo/releases/download/v1/app.apk", repo))
        assertFalse(AppUpdateCore.isAllowedApkUrl("https://github.com/$repo/releases/download/../../x.apk", repo))
        assertFalse(AppUpdateCore.isAllowedApkUrl("https://github.com/$repo/releases/download/v1/app.apk", ""))
    }

    @Test
    fun redirectsMayOnlyStayOnGitHubHosts() {
        assertTrue(AppUpdateCore.isTrustedHost("https://objects.githubusercontent.com/x"))
        assertTrue(AppUpdateCore.isTrustedHost("https://release-assets.githubusercontent.com/x"))
        assertFalse(AppUpdateCore.isTrustedHost("https://githubusercontent.com.evil.example/x"))
        assertFalse(AppUpdateCore.isTrustedHost("http://objects.githubusercontent.com/x"))
    }

    @Test
    fun signerMustMatchTheInstalledAppAndTheReleaseSigner() {
        assertTrue(AppUpdateCore.signersAccepted(setOf(signer), setOf(signer), signer))
        assertTrue(AppUpdateCore.signersAccepted(setOf(signer), setOf(signer), signer.uppercase().chunked(2).joinToString(":")))
        assertFalse(AppUpdateCore.signersAccepted(setOf(other), setOf(other), signer))
        assertFalse(AppUpdateCore.signersAccepted(setOf(signer), setOf(other), signer))
        assertFalse(AppUpdateCore.signersAccepted(setOf(signer), emptySet(), signer))
        // No release signer stated: the installed app's certificate decides alone.
        assertTrue(AppUpdateCore.signersAccepted(setOf(other), setOf(other), ""))
        assertFalse(AppUpdateCore.signersAccepted(setOf(signer), setOf(other), ""))
    }

    @Test
    fun cacheFilesAreNamedAndAgedOut() {
        assertEquals("MudaRemote-update-v5.3.11.apk", AppUpdateCore.cacheNameFor("v5.3.11"))
        assertEquals("MudaRemote-update-a_b.apk", AppUpdateCore.cacheNameFor("a/b"))
        assertTrue(AppUpdateCore.isUpdaterCacheFile("MudaRemote-update-v5.3.11.apk.part.state.tmp"))
        assertFalse(AppUpdateCore.isUpdaterCacheFile("something-else.apk"))
        val now = 100L * 24L * 3_600_000L
        assertTrue(AppUpdateCore.isStaleCacheFile("MudaRemote-update-v1.apk.part", 0L, now))
        assertFalse(AppUpdateCore.isStaleCacheFile("MudaRemote-update-v1.apk.part", now, now))
        assertFalse(AppUpdateCore.isStaleCacheFile("other.txt", 0L, now))
    }

    @Test
    fun speedText() {
        assertEquals("", AppUpdateCore.formatSpeed(0L))
        assertEquals("85 KB/s", AppUpdateCore.formatSpeed(85L * 1024L))
        assertEquals("1.5 MB/s", AppUpdateCore.formatSpeed(1_572_864L))
    }
}
