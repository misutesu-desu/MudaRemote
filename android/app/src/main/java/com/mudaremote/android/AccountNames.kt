package com.mudaremote.android

import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/**
 * Discord usernames of the accounts, as the bot records them at login
 * (mudae_core/account_names.py): account_state.json keeps, per Discord user,
 * {"discord_name": {"name": ..., "fp": ...}} where fp is the first 16 hex
 * characters of the token's SHA-256. The token itself is never stored there.
 */
object AccountNames {
    private const val STATE_FILE = "account_state.json"
    private const val SECTION = "discord_name"
    private const val FINGERPRINT_LENGTH = 16
    private const val MAX_NAME_LENGTH = 40

    fun fingerprint(token: String): String {
        val trimmed = token.trim()
        if (trimmed.isEmpty()) return ""
        val digest = MessageDigest.getInstance("SHA-256").digest(trimmed.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }.take(FINGERPRINT_LENGTH)
    }

    fun cleanName(value: String): String =
        value.replace(Regex("[\\x00-\\x1f\\x7f]+"), " ").trim().take(MAX_NAME_LENGTH).trim()

    /** fingerprint -> username from the text of account_state.json; empty when it cannot be read. */
    fun parse(stateJson: String): Map<String, String> {
        val found = HashMap<String, String>()
        val accounts = try {
            JSONObject(stateJson).optJSONObject("accounts")
        } catch (_: Exception) {
            null
        } ?: return found
        val keys = accounts.keys()
        while (keys.hasNext()) {
            val record = accounts.optJSONObject(keys.next().toString())?.optJSONObject(SECTION) ?: continue
            val name = cleanName(record.optString("name", ""))
            val fp = record.optString("fp", "")
            if (name.isNotEmpty() && fp.isNotEmpty()) found[fp] = name
        }
        return found
    }

    fun load(filesDir: File): Map<String, String> {
        val file = File(filesDir, STATE_FILE)
        return try {
            if (file.isFile) parse(file.readText(Charsets.UTF_8)) else emptyMap()
        } catch (_: Exception) {
            emptyMap()
        }
    }

    fun nameFor(names: Map<String, String>, token: String): String {
        if (names.isEmpty()) return ""
        return names[fingerprint(token)] ?: ""
    }
}
