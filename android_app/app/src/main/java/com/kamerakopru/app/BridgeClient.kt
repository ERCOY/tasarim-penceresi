package com.kamerakopru.app

import android.os.Build
import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** Blender eklentisine WebSocket bağlantısı. Koparsa kendiliğinden yeniden bağlanır. */
class BridgeClient(
    private val listener: Listener,
    /** hello mesajına eklenecek cihaz bilgisi (bellek, ekran, ekran kartı, cihaz adı). */
    private val deviceInfo: () -> JSONObject = { JSONObject() },
) {

    enum class State { DISCONNECTED, CONNECTING, CONNECTED }

    interface Listener {
        fun onBridgeState(state: State, detail: String)
        fun onSettings(imageFps: Int, jpegQuality: Int, sendImages: Boolean)
        /** Sahne mesajı: xform / remove / lights / scene_reset (ağ iş parçacığında çağrılır). */
        fun onSceneText(msg: JSONObject)
        /** İkili obje şekli (tür 10) (ağ iş parçacığında çağrılır). */
        fun onSceneMesh(data: ByteArray)
        /** İkili ortam ışığı (tür 11) (ağ iş parçacığında çağrılır). */
        fun onSceneEnv(data: ByteArray)
        /** İkili hibrit render görüntüsü (tür 13) (ağ iş parçacığında çağrılır). */
        fun onRender(data: ByteArray)
        /** Sunum paketi ({"type":"save"}) (ağ iş parçacığında çağrılır). */
        fun onSave(msg: JSONObject)
        /** Kısa bildirim ({"type":"notice","text"}), ör. "2. kâğıt eklendi" (ağ iş parçacığında çağrılır). */
        fun onNotice(text: String)
        /** Yeni kâğıt ({"type":"candidate","p":[12 sayı: 4 köşe ARCore'da]} ya da "p"siz: yok). */
        fun onCandidate(corners: FloatArray?)
    }

    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .pingInterval(5, TimeUnit.SECONDS)
        .build()
    private val main = Handler(Looper.getMainLooper())

    @Volatile private var ws: WebSocket? = null
    @Volatile var isOpen = false
        private set
    @Volatile private var wanted = false
    private var url = ""

    fun connect(address: String) {
        url = toUrl(address)
        wanted = true
        open()
    }

    fun disconnect() {
        wanted = false
        main.removeCallbacksAndMessages(null)
        isOpen = false
        ws?.close(1000, "kullanici")
        ws = null
        listener.onBridgeState(State.DISCONNECTED, "")
    }

    fun sendText(text: String) {
        if (isOpen) ws?.send(text)
    }

    fun sendBinary(bytes: ByteArray) {
        if (isOpen) ws?.send(bytes.toByteString())
    }

    fun queueSize(): Long = ws?.queueSize() ?: 0L

    private fun open() {
        if (!wanted) return
        listener.onBridgeState(State.CONNECTING, url)
        val request = try {
            Request.Builder().url(url).build()
        } catch (e: IllegalArgumentException) {
            wanted = false
            listener.onBridgeState(State.DISCONNECTED, "Adres geçersiz: $url")
            return
        }
        ws = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (webSocket !== ws) return
                isOpen = true
                val hello = JSONObject()
                    .put("type", "hello")
                    .put("device", "${Build.MANUFACTURER} ${Build.MODEL}")
                    .put("model", Build.MODEL)
                    .put("app", BuildInfo.VERSION)
                    .put("present", true)   // sunum kaydı destekleniyor
                try {
                    val extra = deviceInfo()
                    for (k in extra.keys()) hello.put(k, extra.get(k))
                } catch (e: Exception) {}
                webSocket.send(hello.toString())
                listener.onBridgeState(State.CONNECTED, url)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val msg = try { JSONObject(text) } catch (e: Exception) { return }
                when (msg.optString("type")) {
                    "settings" -> listener.onSettings(
                        msg.optInt("image_fps", 12),
                        msg.optInt("jpeg_quality", 70),
                        msg.optBoolean("send_images", true),
                    )
                    "xform", "remove", "lights", "scene_reset" -> try { listener.onSceneText(msg) } catch (e: Exception) {}
                    "save" -> try { listener.onSave(msg) } catch (e: Exception) {}
                    "candidate" -> try { listener.onCandidate(candidateCorners(msg)) } catch (e: Exception) {}
                    "notice" -> msg.optString("text").takeIf { it.isNotEmpty() }?.let {
                        try { listener.onNotice(it) } catch (e: Exception) {}
                    }
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: okio.ByteString) {
                if (bytes.size == 0) return
                when (bytes[0]) {
                    10.toByte() -> try { listener.onSceneMesh(bytes.toByteArray()) } catch (e: Exception) {}
                    11.toByte() -> try { listener.onSceneEnv(bytes.toByteArray()) } catch (e: Exception) {}
                    13.toByte() -> try { listener.onRender(bytes.toByteArray()) } catch (e: Exception) {}
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = lost(webSocket, "Bağlantı kapandı")

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
                lost(webSocket, t.message ?: t.javaClass.simpleName)
        })
    }

    private fun lost(socket: WebSocket, why: String) {
        if (socket !== ws) return
        isOpen = false
        if (wanted) {
            listener.onBridgeState(State.CONNECTING, "Yeniden deneniyor… ($why)")
            main.postDelayed({ open() }, 2000)
        } else {
            listener.onBridgeState(State.DISCONNECTED, why)
        }
    }

    companion object {
        const val DEFAULT_PORT = 47800

        fun toUrl(address: String): String {
            var a = address.trim()
            if (!a.startsWith("ws://") && !a.startsWith("wss://")) a = "ws://$a"
            val hostPart = a.substringAfter("://").substringBefore('/')
            if (!hostPart.contains(':')) {
                a = a.replaceFirst(hostPart, "$hostPart:$DEFAULT_PORT")
            }
            return a
        }

        /** "candidate" mesajının köşeleri (4 × xyz, ARCore dünyası); yoksa ya da bozuksa null. */
        fun candidateCorners(msg: JSONObject): FloatArray? {
            val p = msg.optJSONArray("p") ?: return null
            if (p.length() != 12) return null
            return FloatArray(12) { p.getDouble(it).toFloat() }
        }
    }
}

object BuildInfo {
    const val VERSION = "1.0.0"
}
