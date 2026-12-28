package es.serrano.spotifree

import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import com.getcapacitor.JSArray
import com.getcapacitor.JSObject
import com.getcapacitor.PermissionState
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.CapacitorPlugin
import com.getcapacitor.annotation.Permission
import com.getcapacitor.annotation.PermissionCallback
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

@CapacitorPlugin(
    name = "Spotifree",
    permissions = [
        Permission(strings = ["android.permission.ACCESS_LOCAL_NETWORK"], alias = "localNetwork"),
    ],
)
class SpotifreePlugin : Plugin() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var store: LibraryStore
    private lateinit var shareServer: LocalShareServer
    @Volatile private var syncJob: Job? = null

    override fun load() {
        store = LibraryStore(context)
        shareServer = LocalShareServer(store) { st ->
            notifyListeners("shareProgress", JSObject.fromJSONObject(st))
        }
        PlaybackService.stateListener = { st ->
            notifyListeners("playbackState", JSObject.fromJSONObject(st))
        }
    }

    override fun handleOnDestroy() {
        syncJob?.cancel()
        shareServer.stop()
        PlaybackService.stateListener = null
        scope.cancel()
        super.handleOnDestroy()
    }

    // ---- Biblioteca ----
    @PluginMethod
    fun getLibrary(call: PluginCall) {
        val arr = JSArray()
        for (t in store.listTracks()) arr.put(store.toJsObject(t))
        call.resolve(JSObject().put("tracks", arr))
    }

    @PluginMethod
    fun deleteTrack(call: PluginCall) {
        val id = call.getString("id") ?: return call.resolve(JSObject().put("ok", false))
        val ok = store.deleteTrack(id)
        call.resolve(JSObject().put("ok", ok))
    }

    @PluginMethod
    fun getLyrics(call: PluginCall) {
        val id = call.getString("id") ?: return call.resolve(JSObject().put("synced", JSONObject.NULL))
        val txt = store.readLyrics(id)
        call.resolve(JSObject().put("synced", txt ?: JSONObject.NULL))
    }

    // ---- Escáner QR (Google Code Scanner, sin permiso de cámara) ----
    @PluginMethod
    fun scanQr(call: PluginCall) {
        activity.runOnUiThread {
            val opts = GmsBarcodeScannerOptions.Builder()
                .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
                .enableAutoZoom()
                .build()
            GmsBarcodeScanning.getClient(activity, opts).startScan()
                .addOnSuccessListener { call.resolve(JSObject().put("raw", it.rawValue ?: JSONObject.NULL)) }
                .addOnCanceledListener { call.resolve(JSObject().put("raw", JSONObject.NULL)) }
                .addOnFailureListener { call.reject("El lector QR no está listo. Inténtalo de nuevo en unos segundos.") }
        }
    }

    private fun needsLocalNetworkPermission(): Boolean =
        Build.VERSION.SDK_INT >= 37 &&
            ContextCompat.checkSelfPermission(context, "android.permission.ACCESS_LOCAL_NETWORK") !=
            PackageManager.PERMISSION_GRANTED

    private fun handleLocalNetworkDenied(call: PluginCall) {
        call.reject("Necesitas permitir el acceso a la red local (Dispositivos cercanos) para conectar por Wi-Fi.")
    }

    @PermissionCallback
    private fun onLocalNetworkPermissionForFetch(call: PluginCall) {
        if (getPermissionState("localNetwork") == PermissionState.GRANTED || !needsLocalNetworkPermission()) {
            doFetchManifest(call)
        } else {
            handleLocalNetworkDenied(call)
        }
    }

    @PermissionCallback
    private fun onLocalNetworkPermissionForSync(call: PluginCall) {
        if (getPermissionState("localNetwork") == PermissionState.GRANTED || !needsLocalNetworkPermission()) {
            doSyncTracks(call)
        } else {
            handleLocalNetworkDenied(call)
        }
    }

    @PermissionCallback
    private fun onLocalNetworkPermissionForShare(call: PluginCall) {
        if (getPermissionState("localNetwork") == PermissionState.GRANTED || !needsLocalNetworkPermission()) {
            doStartShare(call)
        } else {
            handleLocalNetworkDenied(call)
        }
    }

    // ---- Sincronización LAN (PC o amigo → este móvil) ----
    @PluginMethod
    fun fetchManifest(call: PluginCall) {
        if (needsLocalNetworkPermission()) {
            requestPermissionForAlias("localNetwork", call, "onLocalNetworkPermissionForFetch")
            return
        }
        doFetchManifest(call)
    }

    private fun doFetchManifest(call: PluginCall) {
        val baseUrl = (call.getString("url") ?: "").trim().trimEnd('/')
        val token = (call.getString("token") ?: "").trim()
        if (baseUrl.isEmpty() || token.isEmpty()) {
            call.reject("Falta la dirección o el token")
            return
        }
        scope.launch {
            try {
                val encTok = URLEncoder.encode(token, "UTF-8")
                val conn = (URL("$baseUrl/sync/manifest?token=$encTok").openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    connectTimeout = 8000
                    readTimeout = 12000
                    setRequestProperty("X-Spotifree-Token", token)
                }
                val code = conn.responseCode
                if (code != 200) {
                    call.reject("El servidor respondió HTTP $code")
                    return@launch
                }
                val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                conn.disconnect()
                call.resolve(JSObject.fromJSONObject(JSONObject(body)))
            } catch (e: Exception) {
                call.reject(e.message ?: "No se pudo conectar al emisor")
            }
        }
    }

    @PluginMethod
    fun syncTracks(call: PluginCall) {
        if (needsLocalNetworkPermission()) {
            requestPermissionForAlias("localNetwork", call, "onLocalNetworkPermissionForSync")
            return
        }
        doSyncTracks(call)
    }

    private fun doSyncTracks(call: PluginCall) {
        val baseUrl = (call.getString("url") ?: "").trim().trimEnd('/')
        val token = (call.getString("token") ?: "").trim()
        val tracks = call.getArray("tracks") ?: JSArray()
        if (baseUrl.isEmpty() || token.isEmpty()) {
            call.reject("Datos de conexión incompletos")
            return
        }
        syncJob?.cancel()
        syncJob = scope.launch {
            val total = tracks.length()
            var downloaded = 0
            var failed = 0
            val encTok = URLEncoder.encode(token, "UTF-8")

            for (i in 0 until total) {
                if (!isActive) {
                    notifyListeners(
                        "syncProgress",
                        JSObject().put("phase", "cancelled").put("index", i).put("total", total)
                            .put("downloaded", downloaded).put("failed", failed)
                    )
                    call.resolve(JSObject().put("downloaded", downloaded).put("failed", failed))
                    return@launch
                }
                val o = tracks.optJSONObject(i) ?: continue
                val id = o.optString("id")
                val title = o.optString("title", id)
                val artist = o.optString("artist")
                val audioExt = o.optString("audio_ext", ".opus")
                val hasArt = o.optBoolean("has_artwork", false)
                val artExt = if (o.isNull("artwork_ext")) ".jpg" else o.optString("artwork_ext", ".jpg")
                val hasLyrics = o.optBoolean("has_lyrics", false)
                val encId = URLEncoder.encode(id, "UTF-8").replace("+", "%20")

                notifyListeners(
                    "syncProgress",
                    JSObject()
                        .put("phase", "track_start")
                        .put("index", i + 1)
                        .put("total", total)
                        .put("trackId", id)
                        .put("title", title)
                        .put("artist", artist)
                )

                try {
                    val audioDest = store.audioFile(id, audioExt)
                    val okAudio = downloadToFile("$baseUrl/sync/audio/$encId?token=$encTok", token, audioDest)
                    if (!okAudio) {
                        failed += 1
                        continue
                    }

                    var savedArt = false
                    if (hasArt) {
                        val artDest = store.artworkFile(id, artExt)
                        savedArt = downloadToFile("$baseUrl/sync/artwork/$encId?token=$encTok", token, artDest)
                    }

                    var savedLrc = false
                    if (hasLyrics) {
                        val lrcDest = store.lyricsFile(id)
                        savedLrc = downloadToFile("$baseUrl/sync/lyrics/$encId?token=$encTok", token, lrcDest)
                    }

                    val fp = o.optString("fingerprint").ifBlank { LibraryStore.fingerprint(artist, title) }
                    val stored = StoredTrack(
                        id = id,
                        fingerprint = fp,
                        title = title,
                        artist = artist,
                        album = o.optString("album"),
                        year = if (o.isNull("year")) null else o.optInt("year"),
                        genre = o.optString("genre"),
                        durationS = o.optDouble("duration_s", 0.0),
                        format = o.optString("format", audioExt.trimStart('.')),
                        audioExt = audioExt,
                        sizeBytes = audioDest.length(),
                        complete = if (o.isNull("complete")) null else o.optBoolean("complete"),
                        hasArtwork = savedArt,
                        artworkExt = if (savedArt) artExt else null,
                        hasLyrics = savedLrc,
                        addedAt = System.currentTimeMillis(),
                    )
                    store.upsertTrack(stored)
                    downloaded += 1
                    notifyListeners(
                        "syncProgress",
                        JSObject().put("phase", "track_done").put("index", i + 1).put("total", total)
                            .put("trackId", id).put("title", title).put("artist", artist)
                    )
                } catch (e: Exception) {
                    failed += 1
                    notifyListeners(
                        "syncProgress",
                        JSObject().put("phase", "track_error").put("index", i + 1).put("total", total)
                            .put("trackId", id).put("title", title).put("error", e.message ?: "error")
                    )
                }
            }

            notifyListeners(
                "syncProgress",
                JSObject().put("phase", "done").put("index", total).put("total", total)
                    .put("downloaded", downloaded).put("failed", failed)
            )
            call.resolve(JSObject().put("downloaded", downloaded).put("failed", failed))
        }
    }

    @PluginMethod
    fun cancelSync(call: PluginCall) {
        syncJob?.cancel()
        call.resolve(JSObject().put("ok", true))
    }

    private fun downloadToFile(urlStr: String, token: String, dest: File): Boolean {
        val tmp = File(dest.parentFile, "${dest.name}.tmp")
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 8000
                readTimeout = 30000
                setRequestProperty("X-Spotifree-Token", token)
            }
            if (conn.responseCode != 200) return false
            conn.inputStream.use { input ->
                FileOutputStream(tmp).use { output ->
                    val buf = ByteArray(65536)
                    while (true) {
                        val n = input.read(buf)
                        if (n <= 0) break
                        output.write(buf, 0, n)
                    }
                    output.flush()
                }
            }
            if (dest.exists()) dest.delete()
            tmp.renameTo(dest)
        } catch (_: Exception) {
            tmp.delete()
            false
        } finally {
            conn?.disconnect()
        }
    }

    // ---- Compartir móvil ↔ móvil ----
    @PluginMethod
    fun startShare(call: PluginCall) {
        if (needsLocalNetworkPermission()) {
            requestPermissionForAlias("localNetwork", call, "onLocalNetworkPermissionForShare")
            return
        }
        doStartShare(call)
    }

    private fun doStartShare(call: PluginCall) {
        val idsArr = call.getArray("trackIds") ?: JSArray()
        val ids = buildList {
            for (i in 0 until idsArr.length()) {
                val s = idsArr.optString(i)
                if (!s.isNullOrBlank()) add(s)
            }
        }
        val senderName = call.getString("senderName") ?: "Mi Spotifree"
        val ip = call.getString("ip")
        scope.launch {
            try {
                val st = shareServer.start(ids, senderName, ip)
                call.resolve(JSObject.fromJSONObject(st))
            } catch (e: Exception) {
                call.reject(e.message ?: "No se pudo abrir el servidor local")
            }
        }
    }

    @PluginMethod
    fun stopShare(call: PluginCall) {
        val st = shareServer.stop()
        call.resolve(JSObject.fromJSONObject(st))
    }

    @PluginMethod
    fun getShareStatus(call: PluginCall) {
        call.resolve(JSObject.fromJSONObject(shareServer.status()))
    }

    // ---- Reproducción nativa Media3 ----
    @PluginMethod
    fun playQueue(call: PluginCall) {
        val idsArr: JSONArray = call.getArray("trackIds") ?: JSArray()
        val startIndex = call.getInt("startIndex", 0) ?: 0
        val autoPlay = call.getBoolean("autoPlay", true) ?: true
        val map = store.listTracks().associateBy { it.id }
        val items = buildList {
            for (i in 0 until idsArr.length()) {
                val id = idsArr.optString(i)
                val t = map[id] ?: continue
                add(PlaybackService.buildMediaItem(store, t))
            }
        }
        PlaybackService.ensureAndRun(context) { svc ->
            svc.loadQueue(items, startIndex, autoPlay)
        }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun togglePlay(call: PluginCall) {
        PlaybackService.ensureAndRun(context) { it.togglePlay() }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun pause(call: PluginCall) {
        PlaybackService.instance?.let { PlaybackService.ensureAndRun(context) { s -> s.pause() } }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun next(call: PluginCall) {
        PlaybackService.ensureAndRun(context) { it.next() }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun prev(call: PluginCall) {
        PlaybackService.ensureAndRun(context) { it.prev() }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun seekTo(call: PluginCall) {
        val pos = call.getLong("positionMs", 0L) ?: 0L
        PlaybackService.ensureAndRun(context) { it.seekTo(pos) }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun setShuffle(call: PluginCall) {
        val enabled = call.getBoolean("enabled", false) ?: false
        PlaybackService.ensureAndRun(context) { it.setShuffle(enabled) }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun setRepeat(call: PluginCall) {
        val mode = call.getInt("mode", 0) ?: 0
        PlaybackService.ensureAndRun(context) { it.setRepeat(mode) }
        call.resolve(JSObject().put("ok", true))
    }

    @PluginMethod
    fun getPlaybackState(call: PluginCall) {
        val svc = PlaybackService.instance
        if (svc == null) {
            call.resolve(
                JSObject()
                    .put("trackId", JSONObject.NULL)
                    .put("playing", false)
                    .put("positionMs", 0)
                    .put("durationMs", 0)
                    .put("queueIndex", -1)
                    .put("queueSize", 0)
                    .put("shuffle", false)
                    .put("repeatMode", 0)
            )
            return
        }
        activity.runOnUiThread {
            call.resolve(JSObject.fromJSONObject(svc.currentState()))
        }
    }
}
