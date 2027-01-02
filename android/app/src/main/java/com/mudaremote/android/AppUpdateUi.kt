package com.mudaremote.android

import android.app.Activity
import android.app.AlertDialog
import android.content.DialogInterface
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import android.view.View
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast

/**
 * The screen side of the in-app APK updater: one confirmation and one progress dialog.
 * It draws whatever [AppUpdater.snapshot] says, so a rotated or re-opened screen shows the
 * same dialog again.
 */
class AppUpdateUi(private val activity: Activity) {
    private var dialog: AlertDialog? = null
    private var statusView: TextView? = null
    private var bar: ProgressBar? = null

    private fun dp(v: Int): Int = UiTheme.dp(activity, v)

    private fun toast(msg: String) {
        activity.runOnUiThread { Toast.makeText(activity, msg, Toast.LENGTH_SHORT).show() }
    }

    fun onResume() {
        AppUpdater.listener = { snap -> render(snap) }
        val snap = AppUpdater.snapshot
        if (snap.phase == AppUpdater.Phase.NEEDS_PERMISSION && AppUpdater.canInstall(activity)) {
            // Back from the "allow installs" page: carry on with the install.
            AppUpdater.launchInstall(activity)
            return
        }
        render(snap)
    }

    fun onPause() {
        AppUpdater.listener = null
        closeDialog()
    }

    /** Asks first; the download starts only on "Download". */
    fun offer(apkUrl: String, label: String) {
        if (AppUpdater.isBusy()) {
            toast("An APK download is already running.")
            render(AppUpdater.snapshot)
            return
        }
        AlertDialog.Builder(activity)
            .setTitle("Update the Android app")
            .setMessage(
                "Download the APK of $label and install it?\n\n" +
                    "The download can resume if it is interrupted. Before Android's installer opens, " +
                    "the file is checked: same app, newer than this one, signed with the release certificate."
            )
            .setPositiveButton("Download") { _, _ ->
                AppUpdater.startDownload(activity, apkUrl, label)
            }
            .setNeutralButton("Browser") { _, _ -> openInBrowser(apkUrl) }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun openInBrowser(url: String) {
        try {
            activity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (e: Exception) {
            toast("Could not open browser: ${e.message}")
        }
    }

    private fun closeDialog() {
        runCatching { dialog?.dismiss() }
        dialog = null
        statusView = null
        bar = null
    }

    private fun buildDialog(snap: AppUpdater.Snapshot) {
        val body = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(12), dp(20), 0)
        }
        statusView = TextView(activity).apply {
            textSize = 13f
            setTextColor(UiTheme.TEXT_PRIMARY)
        }
        body.addView(statusView)
        bar = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal).apply {
            max = 1000
        }
        body.addView(bar, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(10) })
        val d = AlertDialog.Builder(activity)
            .setTitle("App update ${snap.label}")
            .setView(body)
            .setCancelable(false)
            // Listeners are set after show() so a press does not close the dialog by itself.
            .setPositiveButton("Install", null)
            .setNeutralButton("Browser", null)
            .setNegativeButton("Cancel", null)
            .create()
        d.show()
        d.getButton(DialogInterface.BUTTON_POSITIVE).setOnClickListener {
            askedForInstallPermission = false
            AppUpdater.launchInstall(activity)
        }
        d.getButton(DialogInterface.BUTTON_NEUTRAL).setOnClickListener { openInBrowser(AppUpdater.snapshot.url) }
        d.getButton(DialogInterface.BUTTON_NEGATIVE).setOnClickListener {
            if (AppUpdater.isBusy()) {
                AppUpdater.cancel()
            } else {
                AppUpdater.dismiss()
                closeDialog()
            }
        }
        dialog = d
    }

    private fun render(snap: AppUpdater.Snapshot) {
        if (activity.isFinishing) return
        if (snap.phase == AppUpdater.Phase.IDLE) {
            closeDialog()
            return
        }
        if (dialog?.isShowing != true) buildDialog(snap)
        val d = dialog ?: return
        val text = when (snap.phase) {
            AppUpdater.Phase.DOWNLOADING -> {
                val sizes = if (snap.total > 0L) {
                    "${AppUpdateCore.formatMb(snap.done)} / ${AppUpdateCore.formatMb(snap.total)}"
                } else {
                    AppUpdateCore.formatMb(snap.done)
                }
                val speed = AppUpdateCore.formatSpeed(snap.speed)
                "Downloading... $sizes" + if (speed.isNotEmpty()) " ($speed)" else ""
            }
            AppUpdater.Phase.VERIFYING -> "Checking the downloaded app..."
            AppUpdater.Phase.READY -> "Downloaded and checked. Tap Install to open Android's installer."
            AppUpdater.Phase.NEEDS_PERMISSION -> {
                openInstallSettings()
                "Allow \"Install unknown apps\" for MudaRemote, then come back."
            }
            AppUpdater.Phase.INSTALLER_OPENED -> "Android's installer is open. Your settings and presets stay as they are."
            AppUpdater.Phase.FAILED -> snap.message
            AppUpdater.Phase.IDLE -> ""
        }
        statusView?.text = text
        bar?.let { progress ->
            progress.visibility = if (snap.phase == AppUpdater.Phase.DOWNLOADING || snap.phase == AppUpdater.Phase.VERIFYING) View.VISIBLE else View.GONE
            progress.isIndeterminate = snap.phase == AppUpdater.Phase.VERIFYING || snap.total <= 0L
            if (snap.total > 0L) progress.progress = ((snap.done * 1000L) / snap.total).toInt().coerceIn(0, 1000)
        }
        val busy = AppUpdater.isBusy()
        d.getButton(DialogInterface.BUTTON_POSITIVE)?.visibility =
            if (snap.phase == AppUpdater.Phase.READY || snap.phase == AppUpdater.Phase.NEEDS_PERMISSION ||
                snap.phase == AppUpdater.Phase.INSTALLER_OPENED
            ) View.VISIBLE else View.GONE
        d.getButton(DialogInterface.BUTTON_NEUTRAL)?.visibility =
            if (snap.phase == AppUpdater.Phase.FAILED) View.VISIBLE else View.GONE
        d.getButton(DialogInterface.BUTTON_NEGATIVE)?.text = if (busy) "Cancel" else "Close"
    }

    private var askedForInstallPermission = false

    private fun openInstallSettings() {
        if (askedForInstallPermission) return
        askedForInstallPermission = true
        runCatching {
            activity.startActivity(
                Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${activity.packageName}"))
            )
        }.onFailure { toast("Open Settings and allow MudaRemote to install unknown apps.") }
    }
}
