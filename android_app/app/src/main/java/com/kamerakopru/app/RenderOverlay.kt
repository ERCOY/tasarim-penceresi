package com.kamerakopru.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.opengl.GLES20
import android.opengl.GLUtils
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.concurrent.atomic.AtomicReference

/**
 * Hibrit render: Blender'ın gerçek görüntüsünü (saydam arka planlı) kamera görüntüsünün üzerine çizer.
 * Görüntü yalnızca istendiği sabit konum (id) için gösterilir; tablet hareket edince yumuşakça kaybolur.
 */
class RenderOverlay {

    /** Şu anki sabit konum isteğinin numarası (GL iş parçacığı yazar, ağ iş parçacığı okur). */
    @Volatile var activeId = -1
        private set

    private class Pending(val id: Int, val bitmap: Bitmap)
    private val pending = AtomicReference<Pending?>(null)

    private var program = 0
    private var aPos = 0
    private var aUv = 0
    private var uTex = 0
    private var uAlpha = 0
    private var texture = 0
    private var hasImage = false
    private var alpha = 0f
    private var target = 0f
    private var lastNs = 0L

    private val quad: FloatBuffer = floatBuffer(floatArrayOf(
        -1f, -1f, 0f, 1f,
        1f, -1f, 1f, 1f,
        -1f, 1f, 0f, 0f,
        1f, 1f, 1f, 0f,
    ))

    /** Render tamamen görünüyor mu (o zaman tabletin kendi çizdiği objeler çizilmez). */
    val covering: Boolean get() = hasImage && alpha >= 0.999f

    fun createOnGlThread() {
        program = GLES20.glCreateProgram()
        GLES20.glAttachShader(program, compile(GLES20.GL_VERTEX_SHADER, VERTEX))
        GLES20.glAttachShader(program, compile(GLES20.GL_FRAGMENT_SHADER, FRAGMENT))
        GLES20.glLinkProgram(program)
        aPos = GLES20.glGetAttribLocation(program, "a_Pos")
        aUv = GLES20.glGetAttribLocation(program, "a_Uv")
        uTex = GLES20.glGetUniformLocation(program, "u_Tex")
        uAlpha = GLES20.glGetUniformLocation(program, "u_Alpha")
        val t = IntArray(1)
        GLES20.glGenTextures(1, t, 0)
        texture = t[0]
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, texture)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        hasImage = false
        alpha = 0f; target = 0f
    }

    /** GL iş parçacığı: tablet sabitlendi, yeni istek numarası. */
    fun onStill(id: Int) {
        activeId = id
    }

    /** GL iş parçacığı: tablet hareket ediyor / takip yok / bağlantı yok. */
    fun onMoving() {
        activeId = -1
        target = 0f
    }

    /** GL iş parçacığı: bağlantı değişti; gösterilen görüntü kalkar (istek numarası korunur). */
    fun hide() {
        target = 0f
        pending.getAndSet(null)?.bitmap?.recycle()
    }

    /** Ağ iş parçacığı: tür-13 mesajı. Geçerli isteğe aitse çözülür ve GL iş parçacığına bırakılır. */
    fun offer(data: ByteArray) {
        val msg = parse(data) ?: return
        if (msg.id != activeId) return
        val opts = BitmapFactory.Options().apply { inPreferredConfig = Bitmap.Config.ARGB_8888 }
        val bmp = BitmapFactory.decodeByteArray(data, msg.offset, data.size - msg.offset, opts) ?: return
        if (msg.id != activeId) { bmp.recycle(); return }
        pending.getAndSet(Pending(msg.id, bmp))?.bitmap?.recycle()
    }

    /** GL iş parçacığı: kamera görüntüsünden (ve tabletin çizdiği objelerden) sonra çağrılır. */
    fun draw() {
        val now = System.nanoTime()
        val dt = if (lastNs == 0L) 0f else ((now - lastNs) / 1e9f).coerceAtMost(0.1f)
        lastNs = now

        pending.getAndSet(null)?.let { p ->
            if (p.id == activeId) {
                GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, texture)
                GLUtils.texImage2D(GLES20.GL_TEXTURE_2D, 0, p.bitmap, 0)
                hasImage = true
                target = 1f
            }
            p.bitmap.recycle()
        }
        // ~0,3 sn'de belir / kaybol
        val step = dt / 0.3f
        alpha = if (alpha < target) (alpha + step).coerceAtMost(target) else (alpha - step).coerceAtLeast(target)
        if (alpha <= 0f) {
            if (target == 0f) hasImage = false
            return
        }
        if (!hasImage) return

        GLES20.glDisable(GLES20.GL_DEPTH_TEST)
        GLES20.glDepthMask(false)
        GLES20.glEnable(GLES20.GL_BLEND)
        GLES20.glBlendFunc(GLES20.GL_ONE, GLES20.GL_ONE_MINUS_SRC_ALPHA)   // doku önceden çarpılmış (premultiplied)
        GLES20.glUseProgram(program)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, texture)
        GLES20.glUniform1i(uTex, 0)
        GLES20.glUniform1f(uAlpha, alpha)
        quad.position(0)
        GLES20.glVertexAttribPointer(aPos, 2, GLES20.GL_FLOAT, false, 16, quad)
        quad.position(2)
        GLES20.glVertexAttribPointer(aUv, 2, GLES20.GL_FLOAT, false, 16, quad)
        GLES20.glEnableVertexAttribArray(aPos)
        GLES20.glEnableVertexAttribArray(aUv)
        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
        GLES20.glDisableVertexAttribArray(aPos)
        GLES20.glDisableVertexAttribArray(aUv)
        GLES20.glDisable(GLES20.GL_BLEND)
        GLES20.glDepthMask(true)
        GLES20.glEnable(GLES20.GL_DEPTH_TEST)
    }

    private fun compile(type: Int, src: String): Int {
        val s = GLES20.glCreateShader(type)
        GLES20.glShaderSource(s, src)
        GLES20.glCompileShader(s)
        return s
    }

    class Header(val id: Int, val stage: Int, val final: Boolean, val w: Int, val h: Int, val offset: Int)

    companion object {
        /** [13][4B uzunluk][JSON][görüntü] başlığını okur. */
        fun parse(data: ByteArray): Header? {
            if (data.size < 5 || data[0].toInt() != 13) return null
            val len = ByteBuffer.wrap(data, 1, 4).order(ByteOrder.BIG_ENDIAN).int
            if (len <= 0 || 5 + len > data.size) return null
            val j = try { JSONObject(String(data, 5, len, Charsets.UTF_8)) } catch (e: Exception) { return null }
            return Header(j.optInt("id", -1), j.optInt("stage"), j.optBoolean("final"),
                j.optInt("w"), j.optInt("h"), 5 + len)
        }

        private const val VERTEX = """
            attribute vec2 a_Pos;
            attribute vec2 a_Uv;
            varying vec2 v_Uv;
            void main() { gl_Position = vec4(a_Pos, 0.0, 1.0); v_Uv = a_Uv; }
        """
        private const val FRAGMENT = """
            precision mediump float;
            varying vec2 v_Uv;
            uniform sampler2D u_Tex;
            uniform float u_Alpha;
            void main() {
                gl_FragColor = texture2D(u_Tex, v_Uv) * u_Alpha;   // önceden çarpılmış alfa
            }
        """

        private fun floatBuffer(d: FloatArray): FloatBuffer =
            ByteBuffer.allocateDirect(d.size * 4).order(ByteOrder.nativeOrder()).asFloatBuffer().apply { put(d); rewind() }
    }
}
