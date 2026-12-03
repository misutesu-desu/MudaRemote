package com.mudaremote.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UiLayoutTest {
    @Test
    fun insetsAreCssLengths() {
        val j = UiLayout.insetsJson(63, 126, 0, 0, 0, 2.625f)
        assertEquals(24.0, j.getDouble("top"), 0.001)
        assertEquals(48.0, j.getDouble("bottom"), 0.001)
    }

    @Test
    fun keyboardHidesTheBottomBar() {
        assertEquals(0.0, UiLayout.insetsJson(63, 126, 0, 0, 800, 2.625f).getDouble("bottom"), 0.001)
    }

    @Test
    fun goodLayoutPasses() {
        assertNull(UiLayout.layoutProblem(titleTop = 80, statusBar = 63, tabBottom = 2274, navBar = 126, viewportH = 2400))
        val line = UiLayout.layoutLine("settings/main-and-alts", 30.0, 866.0, "host", 2.625f, 63, 126, 1080, 2400)
        assertTrue(line, line.endsWith("insets=host verdict=ok"))
        assertTrue(line, line.contains("top=79 statusBar=63 tabBottom=2273 navBar=126 viewport=1080x2400"))
    }

    @Test
    fun pageUnderTheBarsFails() {
        // What the dark CI shots showed: the page ignored the bars (no insets reached it).
        assertEquals("title under the status bar", UiLayout.layoutProblem(8, 63, 2400, 126, 2400))
        assertEquals("tab bar under the navigation bar", UiLayout.layoutProblem(80, 63, 2400, 126, 2400))
        val line = UiLayout.layoutLine("logs", 2.0, 914.3, "fallback", 2.625f, 63, 126, 1080, 2400)
        assertTrue(line, line.endsWith("verdict=bad:title_under_the_status_bar"))
    }

    @Test
    fun overflowingElementsFail() {
        val ok = UiLayout.layoutLine("home", 30.0, 866.0, "host", 2.625f, 63, 126, 1080, 2400, 0)
        assertTrue(ok, ok.contains(" overflow=0 ") && ok.endsWith("verdict=ok"))
        val bad = UiLayout.layoutLine("home", 30.0, 866.0, "host", 2.625f, 63, 126, 1080, 2400, 3)
        assertTrue(bad, bad.contains(" overflow=3 ") && bad.endsWith("verdict=bad:3_elements_overflow"))
    }

    @Test
    fun routeIsNeverEchoedRaw() {
        assertTrue(UiLayout.layoutLine("a b<c>", 30.0, 800.0, "x", 1f, 0, 0, 1, 1).contains("route=? "))
    }
}
