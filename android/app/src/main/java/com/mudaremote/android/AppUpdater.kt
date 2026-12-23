package com.mudaremote.android

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import androidx.core.content.FileProvider
import java.io.File
import java.io.IOException
import java.net.ConnectException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Downloads a release APK of this app inside the app and hands it to Android's installer.
 *
 * The APK address comes from the existing release list or update manifest. It must be a release
 * asset of [BuildConfig.UPDATE_REPO]. The download ([RangeDownloader]) resumes a partial file and
 * uses several connections when the server allows it. Before the installer opens, the file must be
 * this app (same package), newer than the installed build, and signed by the installed app's
 * certificate and the release signer [BuildConfig.RELEASE_SIGNER_SHA256].
 *
 * State lives in the process, so a rotated or re-opened screen shows the same dialog again
 * ([AppUpdateUi] draws it from [snapshot]).
 */
object AppUpdater {
    enum class Phase { IDLE, DOWNLOADING, VERIFYING, READY, NEEDS_PERMISSION, INSTALLER_OPENED, FAILED }

    class Snapshot(
        val phase: Phase,
        val label: String,
        val url: String,
        val done: Long = 0L,
        val total: Long = 0L,
        val speed: Long = 0L,
        val message: String = "",
    )

    enum class InstallStart { STARTED, NEEDS_PERMISSION, FAILED }

    private const val PREFS = "mudaremote_prefs"
    private const val PREF_CACHE_FOR_CODE = "app_update_cache_for_code"
    private const val MAX_ATTEMPTS = 3

    private class FatalDownloadException(message: String) : Exception(message)
    private class CancelledException : Exception()

    private val main = Handler(Looper.getMainLooper())
    private val cancelFlag = AtomicBoolean(false)

    @Volatile
    var snapshot: Snapshot = Snapshot(Phase.IDLE, "", "")
        private set

    /** Called on the main thread whenever [snapshot] changes. */
    @Volatile
    var listener: ((Snapshot) -> Unit)? = null

    @Volatile
    private var worker: Thread? = null

    fun isBusy(): Boolean = snapshot.phase == Phase.DOWNLOADING || snapshot.phase == Phase.VERIFYING

    private fun set(snap: Snapshot) {
        snapshot = snap
        main.post { listener?.invoke(snap) }
    }

    /** Back to nothing pending (the dialog was closed). */
    fun dismiss() {
        if (isBusy()) return
        set(Snapshot(Phase.IDLE, "", ""))
    }

    fun cancel() {
        cancelFlag.set(true)
    }

    private fun updatesDir(context: Context): File {
        val dir = File(context.cacheDir, "updates")
        if (!dir.isDirectory) dir.mkdirs()
        return dir
    }

    private fun log(context: Context, message: String, level: String = "INFO") {
        runCatching {
            File(context.filesDir, MudaRemoteService.LOG_FILE).appendText("[$level] [UPDATER] $message\n")
        }
    }

    private fun installedCode(context: Context): Long = try {
        versionCodeOf(context.packageManager.getPackageInfo(context.packageName, 0))
    } catch (e: Exception) {
        0L
    }

    @Suppress("DEPRECATION")
    private fun versionCodeOf(info: PackageInfo): Long =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else info.versionCode.toLong()

    /**
     * Start-up housekeeping (background): once the installed build changed, earlier downloads are
     * useless and are deleted; partial downloads older than a week are deleted too.
     */
    fun cleanup(context: Context) {
        val app = context.applicationContext
        Thread {
            runCatching {
                val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                val code = installedCode(app)
                val wipe = prefs.getLong(PREF_CACHE_FOR_CODE, code) != code
                val now = System.currentTimeMillis()
                for (f in updatesDir(app).listFiles() ?: emptyArray()) {
                    if (!f.isFile || !AppUpdateCore.isUpdaterCacheFile(f.name)) continue
                    if (wipe || AppUpdateCore.isStaleCacheFile(f.name, f.lastModified(), now)) f.delete()
                }
                prefs.edit().putLong(PREF_CACHE_FOR_CODE, code).apply()
            }
        }.start()
    }

    // ---------------------------------------------------------------- the download

    fun startDownload(context: Context, url: String, label: String) {
        if (worker?.isAlive == true) return
        cancelFlag.set(false)
        val app = context.applicationContext
        val t = Thread { runDownload(app, url, label) }
        worker = t
        t.start()
    }

    private fun fail(app: Context, url: String, label: String, message: String) {
        log(app, "APK update $label failed: $message", "WARN")
        set(Snapshot(Phase.FAILED, label, url, message = message))
    }

    private fun runDownload(app: Context, url: String, label: String) {
        if (!AppUpdateCore.isAllowedApkUrl(url, BuildConfig.UPDATE_REPO)) {
            fail(app, url, label, "The APK address is not a release of ${BuildConfig.UPDATE_REPO}; refused.")
            return
        }
        val dir = updatesDir(app)
        val finalFile = File(dir, AppUpdateCore.cacheNameFor(label))
        val part = File(dir, finalFile.name + ".part")
        val state = File(dir, finalFile.name + ".part.state")
        try {
            set(Snapshot(Phase.DOWNLOADING, label, url))
            // A finished file from an earlier run is not reused: a release asset can be replaced.
            // An unfinished one is resumed only while the server's size and ETag still match.
            finalFile.delete()
            downloadWithRetry(app, url, label, part, state)
            if (!part.renameTo(finalFile)) throw IOException("Could not store the downloaded file.")
            state.delete()
            File(state.path + ".tmp").delete()
            set(Snapshot(Phase.VERIFYING, label, url, finalFile.length(), finalFile.length()))
            val problem = verifyArchive(app, finalFile)
            if (problem != null) {
                finalFile.delete()
                fail(app, url, label, problem)
                return
            }
            log(app, "APK update $label downloaded and verified (${AppUpdateCore.formatMb(finalFile.length())}).")
            set(Snapshot(Phase.READY, label, url, finalFile.length(), finalFile.length()))
        } catch (e: CancelledException) {
            log(app, "APK download cancelled; the partial file is kept for the next try.")
            set(Snapshot(Phase.IDLE, "", ""))
        } catch (e: FatalDownloadException) {
            fail(app, url, label, e.message ?: "Download refused.")
        } catch (e: Exception) {
            val offline = e is UnknownHostException || e is ConnectException || e is SocketTimeoutException
            fail(app, url, label, if (offline) "No connection. Try again when you are online." else "Download failed (${e.javaClass.simpleName}).")
        }
    }

    /** Connections for the download; redirects are followed (and checked) by [RangeDownloader]. */
    private val downloadOpener = RangeDownloader.Opener { target ->
        val c = target.openConnection() as HttpURLConnection
        c.instanceFollowRedirects = false
        c.connectTimeout = 15000
        c.readTimeout = 30000
        c.setRequestProperty("User-Agent", "MudaRemote-Updater")
        c.setRequestProperty("Accept", "application/octet-stream")
        c
    }

    private val downloadCheck = RangeDownloader.UrlCheck { target -> AppUpdateCore.isTrustedHost(target) }

    private fun downloadWithRetry(app: Context, url: String, label: String, part: File, state: File) {
        var attempt = 0
        while (true) {
            attempt++
            try {
                val result = RangeDownloader.fetch(
                    url, part, state, RangeDownloader.MAX_CONNECTIONS, downloadOpener, downloadCheck, cancelFlag,
                    RangeDownloader.Listener { done, size, speed ->
                        set(Snapshot(Phase.DOWNLOADING, label, url, done, size, speed))
                    },
                )
                if (result.resumed) log(app, "APK download went on from the earlier partial file.")
                return
            } catch (e: RangeDownloader.Cancelled) {
                throw CancelledException()
            } catch (e: RangeDownloader.Refused) {
                throw FatalDownloadException("A redirect left GitHub; refused.")
            } catch (e: RangeDownloader.Status) {
                if (e.code in 400..499 && !RangeDownloader.isRetryableStatus(e.code)) {
                    throw FatalDownloadException("The download was refused (HTTP ${e.code}).")
                }
                if (attempt >= MAX_ATTEMPTS) throw e
            } catch (e: IOException) {
                if (attempt >= MAX_ATTEMPTS) throw e
            }
            log(app, "APK download interrupted; retrying ($attempt/$MAX_ATTEMPTS).", "WARN")
            var waited = 0L
            while (waited < 2000L * attempt) {
                if (cancelFlag.get()) throw CancelledException()
                Thread.sleep(250L)
                waited += 250L
            }
        }
    }

    // ---------------------------------------------------------------- the APK's identity

    @Suppress("DEPRECATION")
    private fun signerSet(info: PackageInfo?): Set<String> {
        if (info == null) return emptySet()
        val sigs = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.signingInfo?.apkContentsSigners
        } else {
            info.signatures
        }
        return sigs?.map { AppUpdateCore.certDigestHex(it.toByteArray()) }?.toSet() ?: emptySet()
    }

    /** Null when the file is a newer build of this app with the accepted signer; else the reason. */
    @Suppress("DEPRECATION")
    private fun verifyArchive(app: Context, file: File): String? {
        return try {
            val pm = app.packageManager
            val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) PackageManager.GET_SIGNING_CERTIFICATES else PackageManager.GET_SIGNATURES
            val archive = pm.getPackageArchiveInfo(file.absolutePath, flags)
                ?: return "The downloaded file is not a readable app package."
            if (archive.packageName != app.packageName) {
                return "The downloaded app has a different package name; refused."
            }
            val installedInfo = pm.getPackageInfo(app.packageName, flags)
            if (versionCodeOf(archive) <= versionCodeOf(installedInfo)) {
                return "The downloaded app (${archive.versionName ?: "?"}) is not newer than the installed one; Android cannot install it over this version."
            }
            if (!AppUpdateCore.signersAccepted(signerSet(installedInfo), signerSet(archive), BuildConfig.RELEASE_SIGNER_SHA256)) {
                "The downloaded app is not signed with the release certificate of the installed app; refused."
            } else {
                null
            }
        } catch (e: Exception) {
            "The downloaded app could not be checked (${e.javaClass.simpleName}); refused."
        }
    }

    // ---------------------------------------------------------------- install

    fun canInstall(context: Context): Boolean = context.packageManager.canRequestPackageInstalls()

    /** Hands the verified APK to Android's installer (checked again first). */
    fun launchInstall(activity: Activity): InstallStart {
        val snap = snapshot
        val app = activity.applicationContext
        val file = File(updatesDir(app), AppUpdateCore.cacheNameFor(snap.label))
        if (!file.isFile) {
            fail(app, snap.url, snap.label, "The downloaded file is gone. Try again.")
            return InstallStart.FAILED
        }
        if (!canInstall(app)) {
            log(app, "Installing from this app is not allowed yet; asking for the setting.")
            set(Snapshot(Phase.NEEDS_PERMISSION, snap.label, snap.url))
            return InstallStart.NEEDS_PERMISSION
        }
        val problem = verifyArchive(app, file)
        if (problem != null) {
            file.delete()
            fail(app, snap.url, snap.label, problem)
            return InstallStart.FAILED
        }
        return try {
            val uri = FileProvider.getUriForFile(app, app.packageName + ".updates", file)
            val intent = Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            activity.startActivity(intent)
            log(app, "Installer opened for ${snap.label}.")
            set(Snapshot(Phase.INSTALLER_OPENED, snap.label, snap.url))
            InstallStart.STARTED
        } catch (e: ActivityNotFoundException) {
            fail(app, snap.url, snap.label, "No installer is available on this device.")
            InstallStart.FAILED
        } catch (e: Exception) {
            fail(app, snap.url, snap.label, "Could not open the installer (${e.javaClass.simpleName}).")
            InstallStart.FAILED
        }
    }
}
