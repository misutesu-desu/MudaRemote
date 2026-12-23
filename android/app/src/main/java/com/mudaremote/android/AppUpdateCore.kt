package com.mudaremote.android

import java.net.URL
import java.security.MessageDigest
import java.util.Locale

/**
 * The pure rules of the in-app APK updater (no Android classes, so JVM unit tests can run them):
 * which download addresses are allowed, which signing certificates are accepted, the cache file
 * names and the progress text.
 *
 * The repository and the release signer come from the build config ([BuildConfig.UPDATE_REPO],
 * [BuildConfig.RELEASE_SIGNER_SHA256]); they are passed in so the rules stay testable.
 */
object AppUpdateCore {
    const val PARTIAL_MAX_AGE_MS = 7L * 24L * 60L * 60L * 1000L
    private const val CACHE_PREFIX = "MudaRemote-update-"

    // ---------------------------------------------------------------- addresses

    /** The APK must be a release asset of [repo] on github.com, over https. */
    fun isAllowedApkUrl(url: String, repo: String): Boolean {
        if (repo.isBlank() || !isTrustedHost(url)) return false
        val prefix = "https://github.com/$repo/releases/download/"
        return url.startsWith(prefix) && url.length > prefix.length && !url.contains("..")
    }

    /** Every hop, also after a redirect, must stay on GitHub's own hosts. */
    fun isTrustedHost(url: String): Boolean {
        return try {
            val u = URL(url)
            val host = u.host.lowercase(Locale.US)
            u.protocol == "https" &&
                (host == "github.com" || host.endsWith(".githubusercontent.com"))
        } catch (e: Exception) {
            false
        }
    }

    // ---------------------------------------------------------------- signer

    fun hex(bytes: ByteArray): String {
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            val v = b.toInt() and 0xff
            sb.append("0123456789abcdef"[v shr 4])
            sb.append("0123456789abcdef"[v and 0x0f])
        }
        return sb.toString()
    }

    fun certDigestHex(certBytes: ByteArray): String = hex(MessageDigest.getInstance("SHA-256").digest(certBytes))

    /** "AE:FC:FD ..." or "aefcfd..." -> "aefcfd..."; blank when it is not a SHA-256 fingerprint. */
    fun normalizeFingerprint(text: String): String {
        val clean = text.replace(":", "").replace(" ", "").trim().lowercase(Locale.US)
        return if (Regex("^[0-9a-f]{64}$").matches(clean)) clean else ""
    }

    /**
     * The downloaded APK is accepted only when it is signed by exactly the installed app's
     * certificates and, when the build states the release signer, by exactly that one.
     */
    fun signersAccepted(installed: Set<String>, archive: Set<String>, releaseSigner: String): Boolean {
        if (archive.isEmpty() || installed != archive) return false
        val pinned = normalizeFingerprint(releaseSigner)
        return pinned.isEmpty() || archive == setOf(pinned)
    }

    // ---------------------------------------------------------------- cache files

    /** The cache name for one release ("v5.3.12" -> "MudaRemote-update-v5.3.12.apk"). */
    fun cacheNameFor(label: String): String {
        val safe = label.replace(Regex("[^0-9A-Za-z._-]+"), "_").trim('_', '.').ifBlank { "latest" }
        return "$CACHE_PREFIX$safe.apk"
    }

    /** True only for the updater's own files: the APK, its ".part" file and the progress record. */
    fun isUpdaterCacheFile(name: String): Boolean =
        name.startsWith(CACHE_PREFIX) && Regex("\\.apk(\\.part(\\.state(\\.tmp)?)?)?$").containsMatchIn(name)

    /** Downloads left more than a week are deleted; files the updater did not write never are. */
    fun isStaleCacheFile(name: String, lastModifiedMs: Long, nowMs: Long): Boolean =
        isUpdaterCacheFile(name) && nowMs - lastModifiedMs > PARTIAL_MAX_AGE_MS

    // ---------------------------------------------------------------- text

    fun formatMb(bytes: Long): String = String.format(Locale.US, "%.1f MB", bytes / 1048576.0)

    /** The download speed as "1.2 MB/s"; below 100 KB/s as "85 KB/s"; blank when not known yet. */
    fun formatSpeed(bytesPerSecond: Long): String = when {
        bytesPerSecond <= 0L -> ""
        bytesPerSecond < 100L * 1024L -> String.format(Locale.US, "%d KB/s", maxOf(1L, bytesPerSecond / 1024L))
        else -> String.format(Locale.US, "%.1f MB/s", bytesPerSecond / 1048576.0)
    }
}
