package io.github.j7johnny.vidnom.core.link

import io.github.j7johnny.vidnom.core.strings
import org.json.JSONObject

/** 網站解析規則，與桌面版共用 rules.json。核心不寫死任何網站，內容由各版本提供。 */
class Rule(val key: String, private val own: JSONObject?, private val base: JSONObject) {
    private fun has(k: String) = own?.has(k) == true
    private fun text(k: String): String? { val o = if (has(k)) own!! else base; return if (o.isNull(k)) null else o.optString(k).ifEmpty { null } }
    private fun list(k: String) = (if (has(k)) own!! else base).optJSONArray(k).strings()
    private fun num(k: String, d: Int) = (if (has(k)) own!! else base).optInt(k, d)
    val label = text("label") ?: key
    val tokenSession = text("strategy") == "token-session"
    val tokenApi = text("token_api_path") ?: "/api/token/generate"
    val playerHost = text("player_frame_host")?.toRegex()
    val excludePaths = list("exclude_frame_paths").toSet()
    val playSelectors = list("play_selectors")
    val attempts = num("max_play_attempts", 8)
    val collectSeconds = num("collect_seconds", 5)
    val timeoutSeconds = num("timeout_seconds", 120)
}

class Rules(json: String) {
    private val root = JSONObject(json)
    private val base = root.getJSONObject("_generic")
    private val adHosts = base.optJSONArray("ad_hosts").strings()
    val generic = Rule("_generic", null, base)
    private val hosts: Map<String, Rule> = buildMap {
        for (k in root.keys()) if (!k.startsWith("_")) {
            val o = root.getJSONObject(k); val r = Rule(k, o, base)
            o.optJSONArray("hosts").strings().forEach { put(it.lowercase().removePrefix("www."), r) }
        }
    }
    val labels get() = hosts.values.map { it.label } + hosts.keys.map { it.substringBeforeLast('.') }

    fun of(host: String): Rule? = parents(host).firstNotNullOfOrNull { hosts[it] }
    fun isAd(host: String) = adHosts.any { host == it || host.endswith(".$it") }
    private fun String.endswith(s: String) = endsWith(s)
}

/** a.b.example.com → [a.b.example.com, b.example.com, example.com] */
internal fun parents(host: String): List<String> {
    val p = host.lowercase().removePrefix("www.").split('.')
    return (0..maxOf(0, p.size - 2)).map { p.drop(it).joinToString(".") }
}
