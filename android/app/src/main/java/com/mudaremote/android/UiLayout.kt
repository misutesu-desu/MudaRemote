package com.mudaremote.android

import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * Pure helpers for the new interface's system-bar handling (unit-tested without a device).
 *
 * [insetsJson]: the bars as CSS lengths for the page's «insets» event.
 * [layoutLine]: one logcat line after each page (useful when walking the pages on an emulator):
 * where the page put its title and its tab bar, against the real bars. Numbers only, never data.
 */
object UiLayout {

    /** Bars in device px -> CSS px (dp). With the keyboard open the bottom bar is under it: 0. */
    fun insetsJson(top: Int, bottom: Int, left: Int, right: Int, imeBottom: Int, density: Float): JSONObject {
        val d = if (density > 0f) density else 1f
        val imeOpen = imeBottom > bottom
        return JSONObject()
            .put("top", (top / d).toDouble())
            .put("bottom", if (imeOpen) 0.0 else (bottom / d).toDouble())
            .put("left", (left / d).toDouble())
            .put("right", (right / d).toDouble())
    }

    /** Why the page's layout is wrong, or null when it is right (all values in device px). */
    fun layoutProblem(titleTop: Int, statusBar: Int, tabBottom: Int, navBar: Int, viewportH: Int): String? {
        if (titleTop + TOLERANCE_PX < statusBar) return "title under the status bar"
        if (tabBottom - TOLERANCE_PX > viewportH - navBar) return "tab bar under the navigation bar"
        return null
    }

    /**
     * «layout route=… top=… statusBar=… tabBottom=… navBar=… viewport=WxH overflow=N insets=host|fallback verdict=ok|bad:…».
     * Page values arrive in CSS px and are converted to device px with [density]. [overflow] is the page's
     * count of elements wider than their box or reaching past the screen's sides (0 when right).
     */
    fun layoutLine(
        route: String, titleTopCss: Double, tabBottomCss: Double, source: String,
        density: Float, statusBar: Int, navBar: Int, viewportW: Int, viewportH: Int, overflow: Int = 0,
    ): String {
        val d = if (density > 0f) density else 1f
        val top = (titleTopCss * d).roundToInt()
        val tab = (tabBottomCss * d).roundToInt()
        val safeRoute = route.takeIf { ROUTE.matches(it) } ?: "?"
        val safeSource = if (source == "host") "host" else "fallback"
        val over = overflow.coerceIn(0, 9999)
        val problem = layoutProblem(top, statusBar, tab, navBar, viewportH)
            ?: if (over > 0) "$over elements overflow" else null
        val verdict = if (problem == null) "ok" else "bad:" + problem.replace(' ', '_')
        return "layout route=$safeRoute top=$top statusBar=$statusBar tabBottom=$tab navBar=$navBar " +
            "viewport=${viewportW}x$viewportH overflow=$over insets=$safeSource verdict=$verdict"
    }

    private const val TOLERANCE_PX = 2
    private val ROUTE = Regex("[a-z0-9-]{1,32}(/[a-z0-9-]{1,32})?")
}
