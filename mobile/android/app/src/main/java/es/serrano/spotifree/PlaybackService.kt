package es.serrano.spotifree

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.core.content.ContextCompat
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import org.json.JSONObject

class PlaybackService : MediaSessionService() {
    private var mediaSession: MediaSession? = null
    private lateinit var player: ExoPlayer

    private val handler = Handler(Looper.getMainLooper())
    private val ticker = object : Runnable {
        override fun run() {
            if (this@PlaybackService::player.isInitialized && player.isPlaying) {
                emitState()
            }
            handler.postDelayed(this, 500)
        }
    }

    override fun onCreate() {
        super.onCreate()
        val attrs = AudioAttributes.Builder()
            .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
            .setUsage(C.USAGE_MEDIA)
            .build()
        player = ExoPlayer.Builder(this)
            .setAudioAttributes(attrs, true)
            .setHandleAudioBecomingNoisy(true)
            .build()

        player.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) = emitState()
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = emitState()
            override fun onPlaybackStateChanged(playbackState: Int) = emitState()
            override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) = emitState()
            override fun onRepeatModeChanged(repeatMode: Int) = emitState()
        })

        mediaSession = MediaSession.Builder(this, player).build()
        instance = this
        handler.postDelayed(ticker, 500)
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = mediaSession

    override fun onDestroy() {
        handler.removeCallbacks(ticker)
        if (instance === this) instance = null
        mediaSession?.run {
            player.release()
            release()
            mediaSession = null
        }
        super.onDestroy()
    }

    fun currentState(): JSONObject {
        val item = player.currentMediaItem
        val dur = if (player.duration > 0) player.duration else 0L
        return JSONObject()
            .put("trackId", item?.mediaId ?: JSONObject.NULL)
            .put("playing", player.isPlaying)
            .put("positionMs", maxOf(0L, player.currentPosition))
            .put("durationMs", dur)
            .put("queueIndex", player.currentMediaItemIndex)
            .put("queueSize", player.mediaItemCount)
            .put("shuffle", player.shuffleModeEnabled)
            .put("repeatMode", player.repeatMode)
    }

    private fun emitState() {
        val st = currentState()
        stateListener?.invoke(st)
    }

    fun loadQueue(items: List<MediaItem>, startIndex: Int, autoPlay: Boolean) {
        val safeIdx = if (items.isEmpty()) 0 else startIndex.coerceIn(0, items.lastIndex)
        player.setMediaItems(items, safeIdx, 0L)
        player.prepare()
        if (autoPlay) player.play()
        emitState()
    }

    fun togglePlay() {
        if (player.isPlaying) player.pause() else player.play()
        emitState()
    }

    fun pause() {
        player.pause()
        emitState()
    }

    fun next() {
        if (player.hasNextMediaItem()) player.seekToNextMediaItem()
        emitState()
    }

    fun prev() {
        if (player.currentPosition > 3000L || !player.hasPreviousMediaItem()) {
            player.seekTo(0L)
        } else {
            player.seekToPreviousMediaItem()
        }
        emitState()
    }

    fun seekTo(posMs: Long) {
        player.seekTo(maxOf(0L, posMs))
        emitState()
    }

    fun setShuffle(enabled: Boolean) {
        player.shuffleModeEnabled = enabled
        emitState()
    }

    fun setRepeat(mode: Int) {
        player.repeatMode = mode.coerceIn(0, 2)
        emitState()
    }

    companion object {
        @Volatile var instance: PlaybackService? = null
        @Volatile var stateListener: ((JSONObject) -> Unit)? = null

        private val mainHandler = Handler(Looper.getMainLooper())

        fun ensureAndRun(context: Context, action: (PlaybackService) -> Unit) {
            val svc = instance
            if (svc != null) {
                mainHandler.post { action(svc) }
                return
            }
            val intent = Intent(context, PlaybackService::class.java)
            try {
                ContextCompat.startForegroundService(context, intent)
            } catch (_: Exception) {
                context.startService(intent)
            }
            fun waitAndRun(tries: Int) {
                val ready = instance
                if (ready != null) {
                    action(ready)
                } else if (tries > 0) {
                    mainHandler.postDelayed({ waitAndRun(tries - 1) }, 80)
                }
            }
            mainHandler.postDelayed({ waitAndRun(30) }, 60)
        }

        fun buildMediaItem(store: LibraryStore, track: StoredTrack): MediaItem {
            val audioFile = store.audioFile(track.id, track.audioExt)
            val artFile = store.artworkFile(track.id, track.artworkExt)
            val metaBuilder = MediaMetadata.Builder()
                .setTitle(track.title)
                .setArtist(track.artist)
                .setAlbumTitle(track.album)
            if (track.hasArtwork && artFile.exists()) {
                try {
                    metaBuilder.setArtworkData(artFile.readBytes(), MediaMetadata.PICTURE_TYPE_FRONT_COVER)
                } catch (_: Exception) {}
            }
            return MediaItem.Builder()
                .setMediaId(track.id)
                .setUri(Uri.fromFile(audioFile))
                .setMediaMetadata(metaBuilder.build())
                .build()
        }
    }
}
