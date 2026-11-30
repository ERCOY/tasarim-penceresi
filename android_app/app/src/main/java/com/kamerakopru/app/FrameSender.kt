package com.kamerakopru.app

import android.graphics.Bitmap
import android.media.Image
import com.google.ar.core.Camera
import com.google.ar.core.Frame
import com.google.ar.core.Pose
import com.google.ar.core.exceptions.NotYetAvailableException
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.atan2
import kotlin.math.roundToInt

/**
 * Kamera görüntüsünü (CPU görüntüsü) ekran yönüne çevirip JPEG olarak Blender'a yollar.
 *
 * İkili mesaj biçimi: [1 bayt tür=1][4 bayt başlık uzunluğu, big-endian][başlık JSON][JPEG]
 * Başlıkta o kareye ait poz ve lens (iç parametre) değerleri bulunur; böylece Blender
 * arka plan görüntüsü ile kamera konumunu birebir eşleyebilir.
 */
class FrameSender {

    @Volatile var fps = 12
    @Volatile var quality = 70
    @Volatile var enabled = true
    val sentCount = AtomicInteger(0)

    /** Deklanşöre basıldı: bir sonraki kare beklemeden, "fotoğraf" işaretiyle gönderilir. */
    @Volatile var captureRequested = false

    private val executor = Executors.newSingleThreadExecutor { r -> Thread(r, "KareKodlayici").apply { priority = Thread.NORM_PRIORITY - 1 } }
    @Volatile private var busy = false
    private var lastSentNs = 0L

    // Kodlayıcı iş parçacığında yeniden kullanılan tamponlar
    private var argb = IntArray(0)
    private val jpegOut = Bytes(256 * 1024)
    private var bmp: Bitmap? = null      // her karede yeni Bitmap ayrılmaz
    private var lastYuv: Yuv? = null     // GL iş parçacığında: bir önceki kare kopyası

    /** İçindeki diziyi kopyalamadan hedefe yazabilen bayt akışı. */
    private class Bytes(size: Int) : ByteArrayOutputStream(size) {
        fun copyTo(dst: ByteArray, off: Int) = System.arraycopy(buf, 0, dst, off, count)
    }

    fun maybeSend(frame: Frame, camera: Camera, bridge: BridgeClient) {
        if (busy || !bridge.isOpen) return
        val now = System.nanoTime()
        val capture = captureRequested
        if (!capture) {
            if (!enabled) return
            if (now - lastSentNs < 1_000_000_000L / fps.coerceAtLeast(1)) return
            // Ağ yetişemiyorsa kare atla: kuyrukta birkaç kareden fazlası beklemesin ki gecikme birikmesin.
            if (bridge.queueSize() > 600_000L) return
        }

        val image = try {
            frame.acquireCameraImage()
        } catch (e: NotYetAvailableException) {
            return
        } catch (e: Exception) {
            return
        }
        // busy=false iken kodlayıcı önceki kopyayla işini bitirmiştir: dizileri yeniden kullanılabilir
        val yuv = try { Yuv.copyOf(image, lastYuv) } finally { image.close() }
        lastYuv = yuv
        lastSentNs = now
        if (capture) captureRequested = false

        val intr = camera.imageIntrinsics
        val focal = intr.focalLength
        val pp = intr.principalPoint
        val displayPose = camera.displayOrientedPose
        val turns = quarterTurns(camera.pose, displayPose)
        val poseJson = poseJson(displayPose)
        val ts = frame.timestamp
        val q = quality

        busy = true
        executor.execute {
            try {
                val msg = encode(yuv, turns, focal, pp, poseJson, ts, q, capture)
                bridge.sendBinary(msg)
                sentCount.incrementAndGet()
            } catch (e: Exception) {
                // tek bir karenin hatası akışı durdurmamalı
            } finally {
                busy = false
            }
        }
    }

    private fun encode(
        yuv: Yuv, turns: Int, focal: FloatArray, pp: FloatArray,
        poseJson: JSONObject, ts: Long, quality: Int, capture: Boolean,
    ): ByteArray {
        val w = yuv.width
        val h = yuv.height
        val dw = if (turns % 2 == 0) w else h
        val dh = if (turns % 2 == 0) h else w
        if (argb.size != w * h) argb = IntArray(w * h)
        yuv.toArgbRotated(turns, argb)

        // Lens değerlerini de aynı dönüşe göre çevir.
        val intr = rotatedIntrinsics(turns, focal, pp, w, h)

        var b = bmp
        if (b == null || b.width != dw || b.height != dh) {
            b?.recycle()
            b = Bitmap.createBitmap(dw, dh, Bitmap.Config.ARGB_8888)
            bmp = b
        }
        b!!.setPixels(argb, 0, dw, 0, 0, dw, dh)
        jpegOut.reset()
        b.compress(Bitmap.CompressFormat.JPEG, quality, jpegOut)

        val header = JSONObject()
            .put("ts", ts)
            .put("pose", poseJson)
            .put("rot", turns)
            .put("intr", JSONObject()
                .put("fx", intr[0].toDouble()).put("fy", intr[1].toDouble())
                .put("cx", intr[2].toDouble()).put("cy", intr[3].toDouble())
                .put("w", dw).put("h", dh))
            .apply { if (capture) put("capture", true) }
            .toString().toByteArray(Charsets.UTF_8)

        val out = ByteArray(5 + header.size + jpegOut.size())
        ByteBuffer.wrap(out).put(1.toByte()).putInt(header.size).put(header)
        jpegOut.copyTo(out, 5 + header.size)
        return out
    }

    companion object {
        /** Sensör pozundan ekran yönlü poza geçmek için Z ekseni etrafındaki çeyrek tur sayısı. */
        fun quarterTurns(sensorPose: Pose, displayPose: Pose): Int {
            val rel = sensorPose.inverse().compose(displayPose)
            val x = rel.xAxis
            val deg = Math.toDegrees(atan2(x[1].toDouble(), x[0].toDouble()))
            return (((deg / 90.0).roundToInt() % 4) + 4) % 4
        }

        /** Sensör görüntüsünün lens değerleri (fx, fy, cx, cy) -> turns × 90° döndürülmüş görüntününkiler. */
        fun rotatedIntrinsics(turns: Int, focal: FloatArray, pp: FloatArray, w: Int, h: Int): FloatArray {
            val fx = focal[0]; val fy = focal[1]; val cx = pp[0]; val cy = pp[1]
            return when (turns) {
                1 -> floatArrayOf(fy, fx, h - cy, cx)
                2 -> floatArrayOf(fx, fy, w - cx, h - cy)
                3 -> floatArrayOf(fy, fx, cy, w - cx)
                else -> floatArrayOf(fx, fy, cx, cy)
            }
        }

        fun poseJson(p: Pose): JSONObject = JSONObject()
            .put("t", JSONArray().put(p.tx().toDouble()).put(p.ty().toDouble()).put(p.tz().toDouble()))
            .put("q", JSONArray().put(p.qx().toDouble()).put(p.qy().toDouble()).put(p.qz().toDouble()).put(p.qw().toDouble()))
    }
}

/** YUV_420_888 görüntünün kopyası (ARCore görüntüsü hemen geri verilebilsin diye). */
class Yuv(
    val width: Int, val height: Int,
    private val y: ByteArray, private val yRow: Int,
    private val u: ByteArray, private val v: ByteArray,
    private val uvRow: Int, private val uvPixel: Int,
) {
    /**
     * RGB'ye çevirir ve [turns] × 90° saat yönünde döndürür.
     * turns=1: (u,v) -> (H-1-v, u)   turns=2: (W-1-u, H-1-v)   turns=3: (v, W-1-u)
     */
    fun toArgbRotated(turns: Int, out: IntArray) =
        convert(turns) { di, r, g, b -> out[di] = (0xFF shl 24) or (r shl 16) or (g shl 8) or b }

    /** Aynı çevirme, OpenCV'nin BGR sırasıyla (kâğıt bulma): piksel başına 3 bayt. */
    fun toBgrRotated(turns: Int, out: ByteArray) =
        convert(turns) { di, r, g, b ->
            val o = 3 * di
            out[o] = b.toByte(); out[o + 1] = g.toByte(); out[o + 2] = r.toByte()
        }

    /**
     * Hedef konum satır başında bir kez hesaplanır ve adımla ilerler (piksel başına dönüş
     * seçimi yok); renk farkları iki komşu piksel için bir kez hesaplanır. Sonuç eskisiyle birebir aynı.
     */
    private inline fun convert(turns: Int, put: (di: Int, r: Int, g: Int, b: Int) -> Unit) {
        val w = width; val h = height
        val dw = if (turns % 2 == 0) w else h
        for (row in 0 until h) {
            var di: Int
            val step: Int
            when (turns) {
                1 -> { di = h - 1 - row; step = dw }
                2 -> { di = (h - 1 - row) * dw + (w - 1); step = -1 }
                3 -> { di = (w - 1) * dw + row; step = -dw }
                else -> { di = row * dw; step = 1 }
            }
            val yOff = row * yRow
            val uvOff = (row shr 1) * uvRow
            var col = 0
            while (col < w) {
                val uvi = uvOff + (col shr 1) * uvPixel
                val cb = (u[uvi].toInt() and 0xFF) - 128
                val cr = (v[uvi].toInt() and 0xFF) - 128
                val rd = (1436 * cr) shr 10
                val gd = (352 * cb + 731 * cr) shr 10
                val bd = (1815 * cb) shr 10
                var yy = y[yOff + col].toInt() and 0xFF
                put(di, clamp(yy + rd), clamp(yy - gd), clamp(yy + bd))
                di += step
                if (col + 1 < w) {
                    yy = y[yOff + col + 1].toInt() and 0xFF
                    put(di, clamp(yy + rd), clamp(yy - gd), clamp(yy + bd))
                    di += step
                }
                col += 2
            }
        }
    }

    @Suppress("NOTHING_TO_INLINE")
    private inline fun clamp(x: Int) = if (x < 0) 0 else if (x > 255) 255 else x

    companion object {
        /** reuse: önceki kopya; boyutlar aynıysa dizileri yeniden kullanılır (her karede bellek ayrılmaz). */
        fun copyOf(image: Image, reuse: Yuv? = null): Yuv {
            val planes = image.planes
            return Yuv(
                image.width, image.height,
                bytes(planes[0].buffer, reuse?.y), planes[0].rowStride,
                bytes(planes[1].buffer, reuse?.u), bytes(planes[2].buffer, reuse?.v),
                planes[1].rowStride, planes[1].pixelStride,
            )
        }

        private fun bytes(buf: ByteBuffer, reuse: ByteArray?): ByteArray {
            buf.rewind()
            val arr = if (reuse != null && reuse.size == buf.remaining()) reuse else ByteArray(buf.remaining())
            buf.get(arr)
            return arr
        }
    }
}
