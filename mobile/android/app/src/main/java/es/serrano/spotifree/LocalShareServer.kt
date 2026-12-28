package es.serrano.spotifree

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.BufferedReader
import java.io.File
import java.io.FileInputStream
import java.io.InputStreamReader
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64

class LocalShareServer(
    private val store: LibraryStore,
    private val onProgress: (JSONObject) -> Unit,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()

    @Volatile private var serverSocket: ServerSocket? = null
    private var acceptJob: Job? = null
    private var token: String? = null
    private var uri: String? = null
    private var ip: String? = null
    private var ips: JSONArray = JSONArray()
    private var port: Int = 0
    private var senderName: String = "Mi Spotifree"
    private var snapshot: Map<String, StoredTrack> = emptyMap()
    private var manifestJson: String = "{}"
    private var totalTracks: Int = 0
    private var totalBytes: Long = 0L
    private var manifestRequests: Int = 0
    private var audioSent: Int = 0
    private var bytesSent: Long = 0L
    private var lastTrackTitle: String? = null

    fun start(trackIds: List<String>, name: String, ipOverride: String?): JSONObject {
        stop()

        val all = store.listTracks()
        val idSet = trackIds.toSet()
        val chosen = if (idSet.isEmpty()) all else all.filter { it.id in idSet }
        val snap = chosen.associateBy { it.id }

        val cleanName = name.trim().ifEmpty { "Mi Spotifree" }
        val ipList = getLanIps()
        val validIps = ipList.map { it.optString("ip") }.toSet()
        val chosenIp = if (!ipOverride.isNullOrBlank() && ipOverride in validIps) {
            ipOverride
        } else {
            ipList.firstOrNull()?.optString("ip") ?: "127.0.0.1"
        }

        val tracksArr = JSONArray()
        var sumBytes = 0L
        for (t in chosen) {
            val af = store.audioFile(t.id, t.audioExt)
            val sz = if (af.exists()) af.length() else t.sizeBytes
            sumBytes += sz
            val art = store.artworkFile(t.id, t.artworkExt)
            val lrc = store.lyricsFile(t.id)
            tracksArr.put(
                JSONObject()
                    .put("id", t.id)
                    .put("fingerprint", t.fingerprint)
                    .put("title", t.title)
                    .put("artist", t.artist)
                    .put("album", t.album)
                    .put("year", t.year ?: JSONObject.NULL)
                    .put("genre", t.genre)
                    .put("duration_s", t.durationS)
                    .put("format", t.format)
                    .put("audio_ext", t.audioExt)
                    .put("size_bytes", sz)
                    .put("complete", t.complete ?: JSONObject.NULL)
                    .put("has_artwork", t.hasArtwork && art.exists())
                    .put("artwork_ext", if (t.hasArtwork && art.exists()) (t.artworkExt ?: ".jpg") else JSONObject.NULL)
                    .put("has_lyrics", t.hasLyrics && lrc.exists())
            )
        }

        val manifest = JSONObject()
            .put("protocol", 1)
            .put("sender_name", cleanName)
            .put("sender_type", "android")
            .put("total_tracks", chosen.size)
            .put("total_bytes", sumBytes)
            .put("tracks", tracksArr)

        val tokBytes = ByteArray(18)
        SecureRandom().nextBytes(tokBytes)
        val tok = Base64.getUrlEncoder().withoutPadding().encodeToString(tokBytes)

        val sock = ServerSocket(0)
        val localPort = sock.localPort
        val baseUrl = "http://$chosenIp:$localPort"
        val encUrl = URLEncoder.encode(baseUrl, "UTF-8")
        val encName = URLEncoder.encode(cleanName, "UTF-8")
        val syncUri = "spotifree://sync?v=1&url=$encUrl&token=$tok&name=$encName"

        val ipsJson = JSONArray()
        ipList.forEach { ipsJson.put(it) }

        synchronized(lock) {
            serverSocket = sock
            token = tok
            uri = syncUri
            ip = chosenIp
            ips = ipsJson
            port = localPort
            senderName = cleanName
            snapshot = snap
            manifestJson = manifest.toString()
            totalTracks = chosen.size
            totalBytes = sumBytes
            manifestRequests = 0
            audioSent = 0
            bytesSent = 0L
            lastTrackTitle = null
        }

        acceptJob = scope.launch {
            while (isActive && !sock.isClosed) {
                try {
                    val client = sock.accept()
                    launch { handleClient(client) }
                } catch (_: Exception) {
                    break
                }
            }
        }

        val st = status()
        onProgress(st)
        return st
    }

    fun stop(): JSONObject {
        val sock: ServerSocket?
        synchronized(lock) {
            sock = serverSocket
            serverSocket = null
            token = null
            uri = null
            snapshot = emptyMap()
            manifestJson = "{}"
            totalTracks = 0
            totalBytes = 0L
            manifestRequests = 0
            audioSent = 0
            bytesSent = 0L
            lastTrackTitle = null
        }
        try { sock?.close() } catch (_: Exception) {}
        acceptJob?.cancel()
        acceptJob = null
        val st = status()
        onProgress(st)
        return st
    }

    fun status(): JSONObject = synchronized(lock) {
        JSONObject()
            .put("active", serverSocket != null && token != null)
            .put("uri", uri ?: JSONObject.NULL)
            .put("ip", ip ?: JSONObject.NULL)
            .put("ips", ips)
            .put("port", if (port > 0) port else JSONObject.NULL)
            .put("token", token ?: JSONObject.NULL)
            .put("senderName", senderName)
            .put("totalTracks", totalTracks)
            .put("totalBytes", totalBytes)
            .put("manifestRequests", manifestRequests)
            .put("audioSent", audioSent)
            .put("bytesSent", bytesSent)
            .put("lastTrackTitle", lastTrackTitle ?: JSONObject.NULL)
    }

    private fun constantTimeEquals(a: String, b: String): Boolean =
        MessageDigest.isEqual(a.toByteArray(Charsets.UTF_8), b.toByteArray(Charsets.UTF_8))

    private fun parseQuery(query: String?): Map<String, String> {
        if (query.isNullOrBlank()) return emptyMap()
        return query.split("&").mapNotNull { part ->
            val idx = part.indexOf('=')
            if (idx <= 0) null
            else URLDecoder.decode(part.substring(0, idx), "UTF-8") to URLDecoder.decode(part.substring(idx + 1), "UTF-8")
        }.toMap()
    }

    private fun handleClient(socket: Socket) {
        socket.use { client ->
            try {
                client.soTimeout = 30000
                val reader = BufferedReader(InputStreamReader(client.getInputStream(), Charsets.UTF_8))
                val out = BufferedOutputStream(client.getOutputStream())
                val requestLine = reader.readLine() ?: return
                val parts = requestLine.split(" ")
                if (parts.size < 2) return
                val method = parts[0].uppercase()
                val rawTarget = parts[1]

                val headers = mutableMapOf<String, String>()
                while (true) {
                    val line = reader.readLine() ?: break
                    if (line.isEmpty()) break
                    val colon = line.indexOf(':')
                    if (colon > 0) {
                        headers[line.substring(0, colon).trim().lowercase()] = line.substring(colon + 1).trim()
                    }
                }

                if (method == "OPTIONS") {
                    writeSimple(out, 204, "No Content", "text/plain", ByteArray(0))
                    return
                }
                if (method != "GET") {
                    writeSimple(out, 405, "Method Not Allowed", "application/json", """{"error":"method"}""".toByteArray())
                    return
                }

                val qIdx = rawTarget.indexOf('?')
                val path = if (qIdx >= 0) rawTarget.substring(0, qIdx) else rawTarget
                val query = if (qIdx >= 0) parseQuery(rawTarget.substring(qIdx + 1)) else emptyMap()

                if (!path.startsWith("/sync/")) {
                    writeSimple(out, 404, "Not Found", "application/json", """{"error":"not_found"}""".toByteArray())
                    return
                }

                val expected = synchronized(lock) { token }
                val provided = query["token"] ?: headers["x-spotifree-token"] ?: ""
                if (expected.isNullOrEmpty() || provided.isEmpty() || !constantTimeEquals(provided, expected)) {
                    writeSimple(out, 401, "Unauthorized", "application/json", """{"error":"unauthorized"}""".toByteArray())
                    return
                }

                if (path == "/sync/manifest") {
                    val jsonBytes: ByteArray
                    synchronized(lock) {
                        jsonBytes = manifestJson.toByteArray(Charsets.UTF_8)
                        manifestRequests += 1
                    }
                    onProgress(status())
                    writeSimple(out, 200, "OK", "application/json; charset=utf-8", jsonBytes)
                    return
                }

                val segs = path.trim('/').split('/')
                if (segs.size == 3 && segs[0] == "sync") {
                    val kind = segs[1]
                    val id = URLDecoder.decode(segs[2], "UTF-8")
                    val track = synchronized(lock) { snapshot[id] }
                    if (track == null) {
                        writeSimple(out, 404, "Not Found", "application/json", """{"error":"track_not_found"}""".toByteArray())
                        return
                    }
                    when (kind) {
                        "audio" -> {
                            val file = store.audioFile(track.id, track.audioExt)
                            val mime = mimeForExt(track.audioExt)
                            streamFile(out, file, mime, headers["range"], countAudio = true, trackTitle = track.title)
                        }
                        "artwork" -> {
                            val file = store.artworkFile(track.id, track.artworkExt)
                            val mime = mimeForExt(track.artworkExt ?: ".jpg")
                            streamFile(out, file, mime, headers["range"], countAudio = false, trackTitle = null)
                        }
                        "lyrics" -> {
                            val file = store.lyricsFile(track.id)
                            streamFile(out, file, "text/plain; charset=utf-8", null, countAudio = false, trackTitle = null)
                        }
                        else -> writeSimple(out, 404, "Not Found", "application/json", """{"error":"not_found"}""".toByteArray())
                    }
                } else {
                    writeSimple(out, 404, "Not Found", "application/json", """{"error":"not_found"}""".toByteArray())
                }
            } catch (_: Exception) {
                // Desconexión normal del cliente
            }
        }
    }

    private fun writeSimple(out: BufferedOutputStream, code: Int, reason: String, contentType: String, body: ByteArray) {
        val head = buildString {
            append("HTTP/1.1 $code $reason\r\n")
            append("Content-Type: $contentType\r\n")
            append("Content-Length: ${body.size}\r\n")
            append("Access-Control-Allow-Origin: *\r\n")
            append("Access-Control-Allow-Headers: X-Spotifree-Token, Content-Type\r\n")
            append("Access-Control-Allow-Methods: GET, OPTIONS\r\n")
            append("Cache-Control: no-store\r\n")
            append("Connection: close\r\n\r\n")
        }
        out.write(head.toByteArray(Charsets.UTF_8))
        if (body.isNotEmpty()) out.write(body)
        out.flush()
    }

    private fun streamFile(
        out: BufferedOutputStream,
        file: File,
        mime: String,
        rangeHdr: String?,
        countAudio: Boolean,
        trackTitle: String?,
    ) {
        if (!file.exists() || !file.isFile) {
            writeSimple(out, 404, "Not Found", "application/json", """{"error":"file_not_found"}""".toByteArray())
            return
        }
        val size = file.length()
        var start = 0L
        var end = size - 1L
        var isRange = false
        if (!rangeHdr.isNullOrBlank()) {
            val m = Regex("bytes=(\\d*)-(\\d*)").find(rangeHdr.trim())
            if (m != null) {
                val sRaw = m.groupValues[1]
                val eRaw = m.groupValues[2]
                start = if (sRaw.isNotEmpty()) sRaw.toLong() else 0L
                end = if (eRaw.isNotEmpty()) eRaw.toLong() else size - 1L
                if (start >= size || end < start) {
                    val head = "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */$size\r\nAccess-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n"
                    out.write(head.toByteArray(Charsets.UTF_8))
                    out.flush()
                    return
                }
                end = minOf(end, size - 1L)
                isRange = true
            }
        }
        val length = end - start + 1L
        val head = buildString {
            append(if (isRange) "HTTP/1.1 206 Partial Content\r\n" else "HTTP/1.1 200 OK\r\n")
            append("Content-Type: $mime\r\n")
            append("Accept-Ranges: bytes\r\n")
            if (isRange) append("Content-Range: bytes $start-$end/$size\r\n")
            append("Content-Length: $length\r\n")
            append("Access-Control-Allow-Origin: *\r\n")
            append("Access-Control-Allow-Headers: X-Spotifree-Token, Content-Type\r\n")
            append("Cache-Control: no-store\r\n")
            append("Connection: close\r\n\r\n")
        }
        out.write(head.toByteArray(Charsets.UTF_8))

        val buf = ByteArray(65536)
        var sent = 0L
        FileInputStream(file).use { fis ->
            if (start > 0) fis.skip(start)
            var rem = length
            while (rem > 0) {
                val toRead = minOf(buf.size.toLong(), rem).toInt()
                val n = fis.read(buf, 0, toRead)
                if (n <= 0) break
                out.write(buf, 0, n)
                sent += n
                rem -= n
            }
        }
        out.flush()

        if (countAudio && sent == length && !isRange) {
            synchronized(lock) {
                audioSent += 1
                bytesSent += sent
                if (!trackTitle.isNullOrBlank()) lastTrackTitle = trackTitle
            }
            onProgress(status())
        }
    }

    private fun mimeForExt(ext: String): String = when (ext.lowercase().trimStart('.')) {
        "opus", "ogg" -> "audio/ogg; codecs=opus"
        "flac" -> "audio/flac"
        "mp3" -> "audio/mpeg"
        "jpg", "jpeg" -> "image/jpeg"
        "png" -> "image/png"
        "webp" -> "image/webp"
        "lrc" -> "text/plain; charset=utf-8"
        else -> "application/octet-stream"
    }

    private fun getLanIps(): List<JSONObject> {
        val out = mutableListOf<Pair<Int, JSONObject>>()
        try {
            val ifaces = NetworkInterface.getNetworkInterfaces() ?: return emptyList()
            for (iface in ifaces) {
                if (!iface.isUp || iface.isLoopback) continue
                val name = iface.name.lowercase()
                val prio = when {
                    name.startsWith("wlan") || name.startsWith("ap") || name.startsWith("swlan") -> 0
                    name.startsWith("eth") -> 1
                    else -> 2
                }
                for (addr in iface.inetAddresses) {
                    if (addr is Inet4Address && !addr.isLoopbackAddress) {
                        val ipStr = addr.hostAddress ?: continue
                        if (ipStr.startsWith("169.254.")) continue
                        out.add(prio to JSONObject().put("ip", ipStr).put("iface", iface.name).put("primary", false))
                    }
                }
            }
        } catch (_: Exception) {}
        out.sortBy { it.first }
        if (out.isNotEmpty()) out[0].second.put("primary", true)
        return out.map { it.second }
    }
}
