package es.serrano.spotifree

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.Normalizer

data class StoredTrack(
    val id: String,
    val fingerprint: String,
    val title: String,
    val artist: String,
    val album: String,
    val year: Int?,
    val genre: String,
    val durationS: Double,
    val format: String,
    val audioExt: String,
    val sizeBytes: Long,
    val complete: Boolean?,
    val hasArtwork: Boolean,
    val artworkExt: String?,
    val hasLyrics: Boolean,
    val addedAt: Long,
)

class LibraryStore(private val context: Context) {
    private val lock = Any()
    val musicDir: File = File(context.filesDir, "music").apply { mkdirs() }
    private val indexFile: File = File(musicDir, "library.json")

    fun safeName(id: String): String =
        id.replace(Regex("[^a-zA-Z0-9._-]+"), "_").trim('_').ifEmpty { "track" }

    fun audioFile(id: String, ext: String): File {
        val cleanExt = if (ext.startsWith(".")) ext.lowercase() else ".${ext.lowercase()}"
        return File(musicDir, "${safeName(id)}$cleanExt")
    }

    fun artworkFile(id: String, ext: String?): File {
        val cleanExt = when {
            ext.isNullOrBlank() -> ".jpg"
            ext.startsWith(".") -> ext.lowercase()
            else -> ".${ext.lowercase()}"
        }
        return File(musicDir, "${safeName(id)}.art$cleanExt")
    }

    fun lyricsFile(id: String): File = File(musicDir, "${safeName(id)}.lrc")

    fun listTracks(): List<StoredTrack> = synchronized(lock) {
        readAllUnlocked().filter { audioFile(it.id, it.audioExt).exists() }
    }

    fun getTrack(id: String): StoredTrack? = synchronized(lock) {
        readAllUnlocked().firstOrNull { it.id == id }
    }

    fun upsertTrack(track: StoredTrack) = synchronized(lock) {
        val list = readAllUnlocked().toMutableList()
        val idx = list.indexOfFirst { it.id == track.id }
        if (idx >= 0) list[idx] = track else list.add(0, track)
        writeAllUnlocked(list)
    }

    fun deleteTrack(id: String): Boolean = synchronized(lock) {
        val list = readAllUnlocked().toMutableList()
        val existing = list.firstOrNull { it.id == id } ?: return false
        audioFile(existing.id, existing.audioExt).delete()
        if (existing.hasArtwork) artworkFile(existing.id, existing.artworkExt).delete()
        lyricsFile(existing.id).delete()
        list.removeAll { it.id == id }
        writeAllUnlocked(list)
        true
    }

    fun readLyrics(id: String): String? {
        val f = lyricsFile(id)
        return if (f.exists()) f.readText(Charsets.UTF_8) else null
    }

    fun toJsObject(t: StoredTrack): JSONObject {
        val af = audioFile(t.id, t.audioExt)
        val art = artworkFile(t.id, t.artworkExt)
        val lrc = lyricsFile(t.id)
        return JSONObject()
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
            .put("size_bytes", if (af.exists()) af.length() else t.sizeBytes)
            .put("complete", t.complete ?: JSONObject.NULL)
            .put("has_artwork", t.hasArtwork && art.exists())
            .put("artwork_path", if (t.hasArtwork && art.exists()) art.absolutePath else JSONObject.NULL)
            .put("has_lyrics", t.hasLyrics && lrc.exists())
            .put("audio_path", af.absolutePath)
            .put("added_at", t.addedAt)
    }

    private fun readAllUnlocked(): List<StoredTrack> {
        if (!indexFile.exists()) return emptyList()
        return try {
            val arr = JSONArray(indexFile.readText(Charsets.UTF_8))
            buildList {
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    add(
                        StoredTrack(
                            id = o.optString("id"),
                            fingerprint = o.optString("fingerprint"),
                            title = o.optString("title"),
                            artist = o.optString("artist"),
                            album = o.optString("album"),
                            year = if (o.isNull("year")) null else o.optInt("year"),
                            genre = o.optString("genre"),
                            durationS = o.optDouble("duration_s", 0.0),
                            format = o.optString("format", "opus"),
                            audioExt = o.optString("audio_ext", ".opus"),
                            sizeBytes = o.optLong("size_bytes", 0L),
                            complete = if (o.isNull("complete")) null else o.optBoolean("complete"),
                            hasArtwork = o.optBoolean("has_artwork", false),
                            artworkExt = if (o.isNull("artwork_ext")) null else o.optString("artwork_ext"),
                            hasLyrics = o.optBoolean("has_lyrics", false),
                            addedAt = o.optLong("added_at", 0L),
                        )
                    )
                }
            }
        } catch (_: Exception) {
            emptyList()
        }
    }

    private fun writeAllUnlocked(list: List<StoredTrack>) {
        val arr = JSONArray()
        for (t in list) {
            arr.put(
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
                    .put("size_bytes", t.sizeBytes)
                    .put("complete", t.complete ?: JSONObject.NULL)
                    .put("has_artwork", t.hasArtwork)
                    .put("artwork_ext", t.artworkExt ?: JSONObject.NULL)
                    .put("has_lyrics", t.hasLyrics)
                    .put("added_at", t.addedAt)
            )
        }
        val tmp = File(musicDir, "library.json.tmp")
        tmp.writeText(arr.toString(), Charsets.UTF_8)
        if (!tmp.renameTo(indexFile)) {
            indexFile.writeText(arr.toString(), Charsets.UTF_8)
            tmp.delete()
        }
    }

    companion object {
        private fun normText(s: String?): String {
            if (s.isNullOrBlank()) return ""
            val nfd = Normalizer.normalize(s, Normalizer.Form.NFD)
            val noMarks = nfd.replace(Regex("\\p{InCombiningDiacriticalMarks}+"), "")
            return noMarks.lowercase()
                .replace(Regex("[^a-z0-9 ]+"), " ")
                .replace(Regex("\\s+"), " ")
                .trim()
        }

        fun fingerprint(artist: String?, title: String?): String =
            "${normText(artist)}::${normText(title)}"
    }
}
