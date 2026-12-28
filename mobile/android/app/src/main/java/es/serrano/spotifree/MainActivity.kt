package es.serrano.spotifree

import android.os.Bundle
import androidx.activity.addCallback
import androidx.activity.enableEdgeToEdge
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import com.getcapacitor.BridgeActivity

class MainActivity : BridgeActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        installSplashScreen()
        registerPlugin(SpotifreePlugin::class.java)
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        onBackPressedDispatcher.addCallback(this) {
            val web = bridge?.webView
            if (web == null) {
                moveTaskToBack(true)
            } else {
                web.evaluateJavascript("window.spotifreeBack ? window.spotifreeBack() : false") {
                    if (it != "true") moveTaskToBack(true)
                }
            }
        }
    }
}
