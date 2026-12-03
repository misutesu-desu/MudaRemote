package com.mudaremote.android

import android.Manifest
import android.app.ActivityManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebViewAssetLoader
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import com.chaquo.python.Python
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt
import java.io.ByteArrayInputStream
import java.io.IOException
import java.util.concurrent.Executors

/**
 * Hosts the new interface (ui/shared + ui/android, packed as assets under ui/) in a WebView.
 *
 * Security: pages come only from https://appassets.androidplatform.net/ui/ (WebViewAssetLoader);
 * every other request is refused, links to other sites open in the browser, file and content
 * access are off, and the page talks to the app only through an origin-restricted WebMessage
 * listener («MudaBridge»). Requests go to Python (android_bridge.ui_call -> mudae_core.ui_bridge)
 * on one background thread; what only Android can do (keep running, the APK updater, pickers,
 * clipboard) is answered here. The classic screen (MainActivity) stays one tap away. Tokens are written to the vault by Python; the only way one comes
 * back is secrets.reveal (the main token, when the user taps the eye of the «Account token» bar).
 */
class WebUiActivity : ComponentActivity() {

    private lateinit var webView: WebView
    private lateinit var frame: FrameLayout
    private val main = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "mudaremote-ui").apply { isDaemon = true }
    }
    private var reply: JavaScriptReplyProxy? = null
    private var resumed = false
    private var pollInFlight = false
    private var insets = JSONObject().put("top", 0).put("bottom", 0).put("left", 0).put("right", 0)
    private var statusBarPx = 0
    private var navBarPx = 0
    private var pendingNoticeResume = false

    // One picker at a time: the request id that waits for it, and the text to write for an export.
    private var pickerRequestId: Any? = null
    private var pickerMethod = ""
    private var exportText = ""
    private var exportCount = 0
    private var exportName = ""

    private val openPicker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val id = pickerRequestId
        val method = pickerMethod
        pickerRequestId = null
        if (uri == null) { replyOk(id, JSONObject().put("cancelled", true)); return@registerForActivityResult }
        val text = readUri(uri)
        if (text == null) { replyError(id, "io", "The file could not be read."); return@registerForActivityResult }
        val target = if (method == "secrets.import") "secrets.import_text" else "presets.import_text"
        forwardToPython(id, target, JSONObject().put("text", text))
    }

    private val exportPicker = registerForActivityResult(ActivityResultContracts.CreateDocument("text/plain")) { uri ->
        val id = pickerRequestId
        pickerRequestId = null
        val text = exportText
        exportText = ""
        if (uri == null) { replyOk(id, JSONObject().put("saved", false).put("count", 0)); return@registerForActivityResult }
        val ok = runCatching {
            contentResolver.openOutputStream(uri, "wt")?.use { it.write(text.toByteArray(Charsets.UTF_8)) } != null
        }.getOrDefault(false)
        if (ok) replyOk(id, JSONObject().put("saved", true).put("count", exportCount).put("name", exportName))
        else replyError(id, "io", "The file could not be written.")
    }

    private val pollTask = object : Runnable {
        override fun run() {
            if (!resumed) return
            pollPython()
            main.postDelayed(this, POLL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        clearSystemBarColors()
        // Icons follow the theme the page will start in (the page confirms it with app.theme).
        setSystemBarsDark(intent?.getStringExtra(EXTRA_THEME) != "light")
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 100)
        }
        if (!isSupported()) {
            // Too old a WebView for the origin-restricted bridge: the classic screen instead.
            openClassic(remember = false)
            return
        }
        frame = FrameLayout(this).apply { setBackgroundColor(UiTheme.BG_APP) }
        webView = WebView(this).apply { setBackgroundColor(UiTheme.BG_APP) }
        frame.addView(webView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(frame)
        configureWebView()
        ViewCompat.setOnApplyWindowInsetsListener(frame) { view, windowInsets ->
            val bars = windowInsets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = windowInsets.getInsets(WindowInsetsCompat.Type.ime())
            val imeOpen = ime.bottom > bars.bottom
            // The keyboard shrinks the WebView (edge-to-edge windows are not resized by Android);
            // the bars are passed to the page as CSS lengths, on every change (and again after each
            // hello, and on app.insets: the page may not be listening yet when this first runs).
            view.setPadding(0, 0, 0, if (imeOpen) ime.bottom else 0)
            statusBarPx = bars.top
            navBarPx = if (imeOpen) 0 else bars.bottom
            insets = UiLayout.insetsJson(bars.top, bars.bottom, bars.left, bars.right, ime.bottom, resources.displayMetrics.density)
            postEvent("insets", insets)
            WindowInsetsCompat.CONSUMED
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                // The page decides (closes a sheet, goes up a level); it answers app.exit when it has nothing to close.
                if (reply == null) finish() else postEvent("back", JSONObject())
            }
        })
        if (savedInstanceState == null && intent?.action == KeepAlive.ACTION_RESUME_FROM_NOTICE) {
            intent?.action = null
            pendingNoticeResume = true
        }
        val schemaText = runCatching {
            assets.open("android_schema.json").bufferedReader(Charsets.UTF_8).use { it.readText() }
        }.getOrDefault("{}")
        val appVersion = installedVersionName()
        val host = UiHost(applicationContext)
        executor.execute {
            runCatching {
                PythonRuntime.ensureStarted(applicationContext)
                val hello = Python.getInstance().getModule("android_bridge").callAttr(
                    "ui_init", host, schemaText, filesDir.absolutePath, appVersion, JSONArray(NATIVE_METHODS).toString()
                ).toString()
                // One line for logcat: versions only, never data.
                val python = runCatching { Python.getInstance().getModule("platform").callAttr("python_version").toString() }.getOrDefault("?")
                val info = runCatching { JSONObject(hello) }.getOrDefault(JSONObject())
                Log.i(LOG_TAG, "bridge ready python=$python api=${info.optInt("api", 0)} engine=${info.optString("engine_version")} app=$appVersion")
            }.onFailure { error ->
                Log.e(LOG_TAG, "bridge failed ${error.javaClass.name}: ${(error.message ?: "").take(400)}")
                main.post { toast("The engine did not start: ${error.message}") }
            }
        }
        AppUpdater.cleanup(applicationContext)
        webView.loadUrl(startUrl())
    }

    /** The start page; a route (e.g. «more/profiles») and a theme may be asked by intent. */
    private fun startUrl(): String {
        val theme = intent?.getStringExtra(EXTRA_THEME)?.takeIf { it == "light" || it == "dark" }
        val route = intent?.getStringExtra(EXTRA_ROUTE)?.takeIf { ROUTE_SHAPE.matches(it) }
        return START_URL + (theme?.let { "?theme=$it" } ?: "") + (route?.let { "#/$it" } ?: "")
    }

    private fun configureWebView() {
        val assetLoader = WebViewAssetLoader.Builder()
            .setDomain(ASSET_HOST)
            .addPathHandler("/ui/", UiAssetsHandler())
            .build()
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true          // the theme choice (localStorage) only
            allowFileAccess = false
            allowContentAccess = false
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
            setGeolocationEnabled(false)
            mediaPlaybackRequiresUserGesture = true
            builtInZoomControls = false
            displayZoomControls = false
            // Text follows the phone's font size (the page sizes its log rows from it and its buttons
            // wrap or stack when a label no longer fits).
            textZoom = (resources.configuration.fontScale * 100f).roundToInt().coerceIn(85, 200)
        }
        webView.isVerticalScrollBarEnabled = false
        webView.overScrollMode = View.OVER_SCROLL_NEVER
        webView.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                val url = request.url
                if (url.scheme == "https" && url.host == ASSET_HOST) {
                    return assetLoader.shouldInterceptRequest(url) ?: notFound()
                }
                return forbidden()   // no remote content, ever
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                if (url.scheme == "https" && url.host == ASSET_HOST) return false
                if (request.isForMainFrame && (url.scheme == "https" || url.scheme == "http")) {
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, url).addCategory(Intent.CATEGORY_BROWSABLE)) }
                }
                return true
            }
        }
        WebViewCompat.addWebMessageListener(webView, BRIDGE_NAME, setOf(ORIGIN)) { _, message, sourceOrigin, isMainFrame, replyProxy ->
            if (!isMainFrame || sourceOrigin.toString().trimEnd('/') != ORIGIN) return@addWebMessageListener
            reply = replyProxy
            val text = message.data ?: return@addWebMessageListener
            onPageMessage(text)
        }
    }

    override fun onResume() {
        super.onResume()
        if (!::webView.isInitialized) return
        resumed = true
        main.removeCallbacks(pollTask)
        main.post(pollTask)
        AppUpdater.listener = { snap -> postEvent("updates", appUpdateState(snap)) }
        val snap = AppUpdater.snapshot
        if (snap.phase == AppUpdater.Phase.NEEDS_PERMISSION && AppUpdater.canInstall(this)) {
            AppUpdater.launchInstall(this)   // back from «allow installs»: carry on
        }
        postEvent("keepalive", keepAliveState())
        if (pendingNoticeResume) {
            pendingNoticeResume = false
            resumeFromNotice()
        }
    }

    override fun onPause() {
        resumed = false
        main.removeCallbacks(pollTask)
        AppUpdater.listener = null
        super.onPause()
    }

    override fun onDestroy() {
        executor.shutdown()
        if (::webView.isInitialized) {
            reply = null
            webView.stopLoading()
            webView.destroy()
        }
        super.onDestroy()
    }

    private fun resumeFromNotice() {
        KeepAlive.clearTapToResume(this)
        if (MudaRemoteService.runtimeState != MudaRemoteService.RuntimeState.STOPPED) return
        if (!KeepAlive.shouldBeRunning(this)) {
            toast("Nothing to resume: the bot was stopped.")
            return
        }
        runCatching { MudaRemoteService.resume(this, KeepAlive.REASON_NOTICE) }
            .onSuccess { toast("Resuming the bot...") }
            .onFailure { error -> toast("Could not resume: ${error.message}") }
    }

    // ---------------------------------------------------------------- messages

    private fun onPageMessage(text: String) {
        val request = runCatching { JSONObject(text) }.getOrNull() ?: return
        val id = request.opt("id")
        val method = request.optString("method")
        val params = request.optJSONObject("params") ?: JSONObject()
        if (method == "hello") {
            Log.i(LOG_TAG, "page connected")
            // The page connected (again): the current bars follow the answer (never before it: the
            // answer goes through Python and a page cannot listen before its hello has resolved).
            forwardToPython(id, method, params) { postEvent("insets", insets) }
            return
        }
        if (method in NATIVE_METHODS) {
            runCatching { handleNative(id, method, params) }
                .onFailure { error -> replyError(id, "native", error.message ?: error.javaClass.simpleName) }
            return
        }
        forwardToPython(id, method, params)
    }

    private fun forwardToPython(id: Any?, method: String, params: JSONObject, after: (() -> Unit)? = null) {
        val body = JSONObject().put("v", 1).put("id", id ?: JSONObject.NULL).put("method", method).put("params", params).toString()
        executor.execute {
            val answer = runCatching {
                Python.getInstance().getModule("android_bridge").callAttr("ui_call", body).toString()
            }.getOrElse { error ->
                JSONObject().put("v", 1).put("id", id ?: JSONObject.NULL).put("ok", false)
                    .put("error", JSONObject().put("code", "internal").put("message", error.message ?: "error")).toString()
            }
            main.post { post(answer); after?.invoke() }
        }
    }

    private fun pollPython() {
        if (pollInFlight || reply == null) return
        pollInFlight = true
        executor.execute {
            val events = runCatching {
                JSONArray(Python.getInstance().getModule("android_bridge").callAttr("ui_poll").toString())
            }.getOrDefault(JSONArray())
            main.post {
                pollInFlight = false
                for (i in 0 until events.length()) events.optJSONObject(i)?.let { post(it.toString()) }
            }
        }
    }

    private fun post(text: String) {
        val proxy = reply ?: return
        runCatching { proxy.postMessage(text) }
    }

    private fun postEvent(event: String, data: JSONObject) {
        main.post { post(JSONObject().put("v", 1).put("event", event).put("data", data).toString()) }
    }

    private fun replyOk(id: Any?, result: Any) {
        main.post { post(JSONObject().put("v", 1).put("id", id ?: JSONObject.NULL).put("ok", true).put("result", result).toString()) }
    }

    private fun replyError(id: Any?, code: String, message: String) {
        main.post {
            post(JSONObject().put("v", 1).put("id", id ?: JSONObject.NULL).put("ok", false)
                .put("error", JSONObject().put("code", code).put("message", message)).toString())
        }
    }

    /** Calls one android_bridge function on the background thread and answers with its JSON text. */
    private fun replyFromBridge(id: Any?, function: String, vararg args: Any?, wrap: (JSONObject) -> Any = { it }) {
        executor.execute {
            runCatching {
                PythonRuntime.ensureStarted(applicationContext)
                JSONObject(Python.getInstance().getModule("android_bridge").callAttr(function, *args).toString())
            }.onSuccess { replyOk(id, wrap(it)) }
                .onFailure { error -> replyError(id, "engine", error.message ?: "error") }
        }
    }

    private fun handleNative(id: Any?, method: String, params: JSONObject) {
        when (method) {
            "app.exit" -> { replyOk(id, JSONObject()); finish() }
            "app.classic" -> { replyOk(id, JSONObject()); openClassic(remember = true) }
            "app.theme" -> {
                setSystemBarsDark(params.optBoolean("dark", true))
                replyOk(id, JSONObject())
                ViewCompat.requestApplyInsets(frame)
                postEvent("insets", insets)
            }
            "app.insets" -> replyOk(id, insets)
            "app.layout" -> {
                // One logcat line: where the page drew its title and tab bar against the real bars.
                Log.i(LOG_TAG, UiLayout.layoutLine(
                    params.optString("route"), params.optDouble("titleTop", -1.0), params.optDouble("tabBottom", 1e6),
                    params.optString("insets"), resources.displayMetrics.density,
                    statusBarPx, navBarPx, webView.width, webView.height, params.optInt("overflow", 0),
                ))
                replyOk(id, JSONObject())
            }
            "app.open_url" -> {
                val uri = Uri.parse(params.optString("url"))
                if (uri.scheme != "https") { replyError(id, "invalid", "Only https links open."); return }
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE)) }
                replyOk(id, JSONObject())
            }
            "clipboard.read" -> {
                // Only for the paste action of the «Account token» bar (a user tap); never logged.
                val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                val text = clipboard.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString().orEmpty()
                replyOk(id, JSONObject().put("text", text))
            }
            "clipboard.write" -> {
                val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                clipboard.setPrimaryClip(ClipData.newPlainText(params.optString("label", "MudaRemote"), params.optString("text")))
                replyOk(id, JSONObject().put("copied", true))
            }
            "presets.import", "secrets.import" -> {
                if (pickerRequestId != null) { replyError(id, "busy", "A file picker is already open."); return }
                pickerRequestId = id ?: JSONObject.NULL
                pickerMethod = method
                openPicker.launch(arrayOf("application/json", "text/plain", "application/octet-stream"))
            }
            "logs.export", "presets.export" -> {
                // The engine makes the text (presets: never a token), then the system save dialog writes it.
                if (pickerRequestId != null) { replyError(id, "busy", "A file picker is already open."); return }
                val textMethod = if (method == "presets.export") "presets.export_text" else "logs.export_text"
                val fallbackName = if (method == "presets.export") "MudaRemote-presets.txt" else "MudaRemote-logs.txt"
                val body = JSONObject().put("v", 1).put("id", 0).put("method", textMethod).put("params", params).toString()
                executor.execute {
                    val answer = runCatching {
                        JSONObject(Python.getInstance().getModule("android_bridge").callAttr("ui_call", body).toString())
                    }.getOrNull()
                    main.post {
                        val result = answer?.optJSONObject("result")
                        if (answer?.optBoolean("ok") != true || result == null) {
                            replyError(id, "engine", "The text to save could not be made."); return@post
                        }
                        exportText = result.optString("text")
                        exportCount = result.optInt("count")
                        pickerRequestId = id ?: JSONObject.NULL
                        exportName = result.optString("name", fallbackName)
                        exportPicker.launch(exportName)
                    }
                }
            }
            "keepalive.state" -> replyOk(id, keepAliveState())
            "keepalive.open" -> { openKeepAliveTarget(params.optString("target")); replyOk(id, JSONObject()) }
            "keepalive.set" -> {
                if (params.has("resume_after_boot")) KeepAlive.setResumeAfterBoot(this, params.optBoolean("resume_after_boot"))
                replyOk(id, keepAliveState())
            }
            "updates.state" -> {
                val app = appUpdateState(AppUpdater.snapshot)
                replyFromBridge(id, "get_runtime_info", filesDir.absolutePath) { engine ->
                    JSONObject().put("app", app).put("engine", engineState(engine))
                }
            }
            "updates.check" -> {
                if (params.optString("target", "app") == "engine") {
                    replyFromBridge(id, "check_and_apply_update", filesDir.absolutePath, false, 10.0, engineChannel())
                } else {
                    checkAppUpdate(id)
                }
            }
            "updates.install" -> {
                if (params.optString("target", "app") == "engine") {
                    val tag = params.optString("tag")
                    if (tag.isBlank()) replyFromBridge(id, "check_and_apply_update", filesDir.absolutePath, true, 10.0, engineChannel())
                    else replyFromBridge(id, "install_specific_version", filesDir.absolutePath, tag)
                    return
                }
                val snap = AppUpdater.snapshot
                val offer = appOffer
                when (snap.phase) {
                    AppUpdater.Phase.READY, AppUpdater.Phase.INSTALLER_OPENED -> AppUpdater.launchInstall(this)
                    AppUpdater.Phase.NEEDS_PERMISSION -> openInstallSettings()
                    AppUpdater.Phase.IDLE, AppUpdater.Phase.FAILED -> {
                        if (offer == null) { replyError(id, "invalid", "No app update is offered; check first."); return }
                        AppUpdater.startDownload(this, offer.url, "v" + offer.version)
                    }
                    else -> Unit
                }
                replyOk(id, appUpdateState(AppUpdater.snapshot))
            }
            "updates.cancel" -> { AppUpdater.cancel(); replyOk(id, appUpdateState(AppUpdater.snapshot)) }
            "updates.skip" -> {
                // The offer is forgotten until the next check (this branch keeps no skipped-version list).
                if (!AppUpdater.isBusy()) appOffer = null
                AppUpdater.dismiss()
                replyOk(id, appUpdateState(AppUpdater.snapshot))
            }
            "updates.set" -> {
                if (params.has("engine_channel")) {
                    val beta = params.optString("engine_channel") == "beta"
                    // The same switch as the classic screen's «Beta channel».
                    getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(PREF_BETA_CHANNEL, beta).apply()
                    replyFromBridge(id, "set_update_channel", filesDir.absolutePath, if (beta) "beta" else "main")
                } else {
                    replyOk(id, appUpdateState(AppUpdater.snapshot))
                }
            }
            "updates.versions" -> {
                val channel = params.optString("channel").ifBlank { null }
                replyFromBridge(id, "fetch_available_versions", "android", channel)
            }
            "updates.restore" -> replyFromBridge(id, "reset_to_bundled_code", filesDir.absolutePath)
            else -> replyError(id, "unknown_method", method)
        }
    }

    // ---------------------------------------------------------------- native state

    private fun keepAliveState(): JSONObject {
        val pm = getSystemService(PowerManager::class.java)
        val battery = runCatching { pm.isIgnoringBatteryOptimizations(packageName) }.getOrDefault(false)
        val notifications = runCatching { NotificationManagerCompat.from(this).areNotificationsEnabled() }.getOrDefault(true)
        val background = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            !runCatching { getSystemService(ActivityManager::class.java).isBackgroundRestricted }.getOrDefault(false)
        } else true
        val maker = KeepAlive.maker()
        return JSONObject()
            .put("battery_ok", battery)
            .put("notifications_ok", notifications)
            .put("background_ok", background)
            .put("resume_after_boot", KeepAlive.resumeAfterBoot(this))
            .put("maker", KeepAlive.makerTitle(maker))
            .put("maker_steps", JSONArray(KeepAlive.makerSteps(maker)))
    }

    private fun openKeepAliveTarget(target: String) {
        when (target) {
            "battery" -> {
                val pm = getSystemService(PowerManager::class.java)
                val opened = !pm.isIgnoringBatteryOptimizations(packageName) && runCatching {
                    startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).setData(Uri.parse("package:$packageName")))
                }.isSuccess
                if (!opened) {
                    runCatching { startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
                        .onFailure { runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) } }
                }
            }
            "notifications" -> runCatching {
                startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
            }.onFailure { openAppDetails() }
            "autostart" -> {
                for (component in KeepAlive.autoStartComponents(KeepAlive.maker())) {
                    val candidate = Intent().setComponent(component)
                    val resolvable = runCatching { candidate.resolveActivity(packageManager) != null }.getOrDefault(false)
                    if (resolvable && runCatching { startActivity(candidate) }.isSuccess) return
                }
                toast("No auto-start page found on this phone. Opening app info instead.")
                openAppDetails()
            }
            else -> openAppDetails()   // "background", "app_info"
        }
    }

    private fun openAppDetails() {
        runCatching {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).setData(Uri.parse("package:$packageName")))
        }.onFailure { runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) } }
    }

    private fun openInstallSettings() {
        try {
            startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
        } catch (e: ActivityNotFoundException) {
            toast("Open Settings > Apps > MudaRemote and allow installing apps.")
        }
    }

    /** The engine's update channel, as the classic screen keeps it. */
    private fun engineChannel(): String =
        if (getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(PREF_BETA_CHANNEL, true)) "beta" else "main"

    private fun installedVersionName(): String = runCatching {
        packageManager.getPackageInfo(packageName, 0).versionName ?: ""
    }.getOrDefault("")

    private fun installedVersionCode(): Long = runCatching {
        val info = packageManager.getPackageInfo(packageName, 0)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            @Suppress("DEPRECATION")
            info.versionCode.toLong()
        }
    }.getOrDefault(0L)

    /**
     * «Check now» for the app: reads the APK offer of the update manifest (android_bridge.check_app_update,
     * which never applies an engine update). An offer counts only when its version code is newer than
     * this build's, as on the classic screen.
     */
    private fun checkAppUpdate(id: Any?) {
        executor.execute {
            val result = runCatching {
                PythonRuntime.ensureStarted(applicationContext)
                JSONObject(Python.getInstance().getModule("android_bridge")
                    .callAttr("check_app_update", filesDir.absolutePath, 10.0, engineChannel()).toString())
            }
            main.post {
                lastAppCheckMs = System.currentTimeMillis()
                val out = JSONObject()
                val answer = result.getOrNull()
                if (answer == null || answer.optString("status") != "ok") {
                    val why = answer?.optString("error") ?: result.exceptionOrNull()?.message ?: "error"
                    out.put("result", "failed").put("kind", why.take(200))
                } else {
                    val apk = answer.optJSONObject("apk_update")
                    val code = apk?.optLong("version_code", 0L) ?: 0L
                    val url = apk?.optString("url").orEmpty()
                    appOffer = if (apk != null && url.isNotBlank() && code > installedVersionCode()) {
                        AppOffer(apk.optString("version"), url, apk.optString("notes"))
                    } else null
                    val offer = appOffer
                    if (offer != null) out.put("result", "available").put("version", offer.version)
                    else out.put("result", "up_to_date")
                }
                val state = appUpdateState(AppUpdater.snapshot)
                out.put("app", state)
                replyOk(id, out)
                postEvent("updates", state)
            }
        }
    }

    private fun appUpdateState(snap: AppUpdater.Snapshot): JSONObject {
        val offer = appOffer
        val phase = if (snap.phase == AppUpdater.Phase.IDLE) (if (offer != null) "offer" else "idle") else snap.phase.name.lowercase()
        val out = JSONObject()
            .put("installed", installedVersionName())
            .put("phase", phase)
            .put("last_check", lastAppCheckMs)
            .put("done", snap.done)
            .put("total", snap.total)
            .put("speed", snap.speed)
            .put("message", snap.message)
            .put("can_install", AppUpdater.canInstall(this))
        offer?.let { out.put("offer", JSONObject().put("version", it.version).put("notes", it.notes.take(4000))) }
        return out
    }

    private fun engineState(info: JSONObject): JSONObject = JSONObject()
        .put("version", info.optString("installed_version"))
        .put("bundled", info.optString("bundled_version"))
        .put("live", info.opt("live_version") ?: JSONObject.NULL)
        .put("staged", info.optBoolean("is_staged"))
        .put("updated", info.optBoolean("is_updated"))
        .put("channel", if (info.optString("channel") == "beta") "beta" else "stable")
        .put("running", info.optBoolean("running"))

    // ---------------------------------------------------------------- small helpers

    private fun openClassic(remember: Boolean) {
        if (remember) setClassic(this, true)
        startActivity(Intent(this, MainActivity::class.java).putExtra(EXTRA_CLASSIC, true))
        finish()
    }

    @Suppress("DEPRECATION")
    private fun clearSystemBarColors() {
        // Edge to edge: the page paints behind both bars (its own surface colour).
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
    }

    private fun setSystemBarsDark(dark: Boolean) {
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }
    }

    private fun readUri(uri: Uri): String? = runCatching {
        contentResolver.openInputStream(uri)?.use { stream ->
            val bytes = stream.readBytes()
            if (bytes.size > MAX_IMPORT_BYTES) null else String(bytes, Charsets.UTF_8)
        }
    }.getOrNull()

    private fun toast(message: String) {
        runOnUiThread { Toast.makeText(this, message, Toast.LENGTH_SHORT).show() }
    }

    private fun forbidden() = WebResourceResponse("text/plain", "utf-8", 403, "Forbidden", emptyMap(), ByteArrayInputStream(ByteArray(0)))

    private fun notFound() = WebResourceResponse("text/plain", "utf-8", 404, "Not Found", emptyMap(), ByteArrayInputStream(ByteArray(0)))

    /** Serves assets/ui/shared and assets/ui/android only (never ui/pc, ui/tools or any other asset). */
    private inner class UiAssetsHandler : WebViewAssetLoader.PathHandler {
        override fun handle(path: String): WebResourceResponse? {
            val clean = path.substringBefore('?').substringBefore('#')
            if (clean.isEmpty() || clean.contains("..") || clean.contains('\\') || clean.startsWith("/")) return null
            if (!(clean.startsWith("shared/") || clean.startsWith("android/"))) return null
            return try {
                val stream = assets.open("ui/$clean")
                val mime = mimeFor(clean)
                val textual = mime.startsWith("text/") || mime.endsWith("javascript") || mime.endsWith("json") || mime.endsWith("svg+xml")
                WebResourceResponse(mime, if (textual) "utf-8" else null, 200, "OK", RESPONSE_HEADERS, stream)
            } catch (e: IOException) {
                null
            }
        }
    }

    companion object {
        private const val ASSET_HOST = "appassets.androidplatform.net"
        private const val ORIGIN = "https://$ASSET_HOST"
        private const val START_URL = "$ORIGIN/ui/android/index.html"
        private const val BRIDGE_NAME = "MudaBridge"
        private const val POLL_MS = 500L
        private const val MAX_IMPORT_BYTES = 4 * 1024 * 1024
        private const val PREF_CLASSIC = "pref_ui_classic"
        const val EXTRA_CLASSIC = "com.mudaremote.android.CLASSIC"
        const val EXTRA_ROUTE = "com.mudaremote.android.ROUTE"
        const val EXTRA_THEME = "com.mudaremote.android.THEME"
        const val LOG_TAG = "MudaRemoteUi"
        private val ROUTE_SHAPE = Regex("^[a-z0-9-]{1,40}(/[a-z0-9-]{1,40})?$")
        private const val CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; " +
            "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        private val RESPONSE_HEADERS = mapOf(
            "Content-Security-Policy" to CSP,
            "X-Content-Type-Options" to "nosniff",
            "Referrer-Policy" to "no-referrer",
            "Cache-Control" to "no-cache",
        )

        /** Answered in Kotlin; everything else goes to Python (mudae_core/ui_bridge.py). */
        val NATIVE_METHODS = listOf(
            "app.exit", "app.classic", "app.theme", "app.insets", "app.layout", "app.open_url", "clipboard.read", "clipboard.write",
            "presets.import", "secrets.import", "logs.export", "presets.export",
            "keepalive.state", "keepalive.open", "keepalive.set",
            "updates.state", "updates.check", "updates.install", "updates.cancel", "updates.skip",
            "updates.set", "updates.versions", "updates.restore",
        )

        fun mimeFor(path: String): String = when (path.substringAfterLast('.', "").lowercase()) {
            "html" -> "text/html"
            "js", "mjs" -> "text/javascript"
            "css" -> "text/css"
            "json" -> "application/json"
            "svg" -> "image/svg+xml"
            "png" -> "image/png"
            "webp" -> "image/webp"
            "woff2" -> "font/woff2"
            else -> "application/octet-stream"
        }

        /** The origin-restricted WebMessage listener needs a recent WebView (Chrome 84+ provider). */
        fun isSupported(): Boolean = runCatching {
            WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)
        }.getOrDefault(false)

        private const val PREFS = "mudaremote_prefs"
        private const val PREF_BETA_CHANNEL = "pref_beta_channel"

        @Volatile
        private var appOffer: AppOffer? = null

        @Volatile
        private var lastAppCheckMs = 0L

        fun classicSelected(context: Context): Boolean =
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(PREF_CLASSIC, false)

        fun setClassic(context: Context, classic: Boolean) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(PREF_CLASSIC, classic).apply()
        }
    }
}

/** An APK the update manifest offers (kept for the process, like [AppUpdater.snapshot]). */
private class AppOffer(val version: String, val url: String, val notes: String)

/**
 * What Python (android_bridge._VaultStore / _ServiceRuntime) calls back. Public methods only;
 * Python finds them by name (minify is off in this build; keep them if R8 is ever turned on).
 */
class UiHost(private val context: Context) {
    private val vault = SecretVault(context)

    /** The stored text, null when missing; throws when the encrypted value cannot be read. */
    fun readVault(name: String): String? {
        val result = vault.read(name)
        result.exceptionOrNull()?.let { throw IllegalStateException("The secure storage could not be read.", it) }
        return result.getOrNull()
    }

    fun writeVault(name: String, value: String) {
        require(name == "profiles" || name == "tokens") { "Only profiles and tokens are written from the interface." }
        vault.put(name, value)
    }

    fun startRuntime(profilesJson: String, tokensJson: String) {
        MudaRemoteService.start(context, profilesJson, tokensJson)
    }

    fun stopRuntime() {
        MudaRemoteService.stop(context)
    }

    fun stopProfiles(namesJson: String) {
        MudaRemoteService.stopProfiles(context, namesJson)
    }

    fun applyLive(name: String, profileJson: String, tokensJson: String): Boolean {
        val array = JSONArray(tokensJson)
        val tokens = (0 until array.length()).map { array.optString(it) }.filter { it.isNotBlank() }
        return MudaRemoteService.applySavedProfile(context, name, JSONObject(profileJson), tokens)
    }

    fun serviceState(): String = MudaRemoteService.runtimeState.name
}
