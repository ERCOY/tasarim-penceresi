package com.kamerakopru.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.opengl.Matrix
import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.nio.IntBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue

/**
 * Blender'dan gelen objeleri, ortam ışığını ve sahne ışıklarını saklar. Ağ iş parçacığı yazar,
 * GL iş parçacığı okur. Tablet yalnızca gösterir; şekil, malzeme ve ışık tamamen Blender'dan gelir.
 */
class SceneStore {

    /** Ek doku (normal map, pürüzlülük, metal, saydamlık, ışık verme). */
    class TexMap(
        val kind: Int,
        var bitmap: Bitmap?,
        val uvm: FloatArray,
        val channel: Int,
        val remapA: Float,
        val remapB: Float,
        val strength: Float,
    ) {
        var tex = 0
    }

    /** Malzeme (Blender'daki Principled BSDF'in tablette gösterilebilen kısmı). */
    class Material(
        val uvm: FloatArray = IDENTITY_UV.copyOf(),
        val texAlpha: Boolean = false,
        val rough: Float = 0.5f,
        val metal: Float = 0f,
        val spec: Float = 0.5f,
        val alpha: Float = 1f,
        val trans: Float = 0f,
        val emit: FloatArray = floatArrayOf(0f, 0f, 0f),
        val mode: Int = MODE_OPAQUE,
        val maps: List<TexMap> = emptyList(),
    ) {
        fun map(kind: Int): TexMap? = maps.firstOrNull { it.kind == kind }
    }

    /** Bir malzemeye ait üçgen grubu. GPU kaynakları GL iş parçacığında oluşturulur. */
    class SubMesh(
        val positions: FloatBuffer,
        val normals: FloatBuffer,
        val uvs: FloatBuffer?,
        val indices: IntBuffer,
        val indexCount: Int,
        val color: FloatArray,
        var texture: Bitmap?,
        val material: Material = Material(),
    ) {
        // GL kaynakları (0 = henüz yüklenmedi)
        var vboPos = 0; var vboNrm = 0; var vboUv = 0; var ibo = 0; var tex = 0
        var uploaded = false
    }

    /** Şeklin bir örneği: OpenGL sütun sıralı model matrisi (ARCore dünyası) ve normal matrisi
     *  (model 3x3'ün ters-devriği, sütun sıralı). */
    class Instance(val model: FloatArray, val normalMat: FloatArray)

    /** Bir şekil ve çizildiği yerler. Alt+D kopyalar gibi aynı şekli kullanan objeler tek şekil +
     *  çok örnek olarak gelir; şekil GPU'ya bir kez yüklenir. */
    class SceneObject(val id: String, val subs: List<SubMesh>) {
        @Volatile var instances: Array<Instance> = arrayOf(Instance(identity(), floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 1f)))
        /** İlk örneğin model matrisi. */
        val model: FloatArray get() = instances[0].model
    }

    /** Ortam: Blender World'ünden çıkarılmış küçük panorama + ışınım katsayıları. */
    class Env(val w: Int, val h: Int, val data: FloatArray, val sh: FloatArray, val rot: FloatArray)

    /** Sahne ışıkları (ARCore dünyasında). pos: xyz + tür, dir: xyz + dış koni cos. */
    class Lights(
        val count: Int,
        val pos: FloatArray,
        val dir: FloatArray,
        val col: FloatArray,
        val inner: FloatArray,
        val exposure: Float,
        val view: Int,
    )

    val objects = ConcurrentHashMap<String, SceneObject>()
    /** GL iş parçacığında silinecek GPU kaynakları. */
    val toRelease = ConcurrentLinkedQueue<SubMesh>()
    private val pendingMatrix = ConcurrentHashMap<String, Array<Instance>>()

    @Volatile var env: Env? = null
        private set
    @Volatile var envVersion = 0
        private set
    @Volatile var lights: Lights = DEFAULT_LIGHTS
        private set

    val count: Int get() = objects.size

    // ------------------------------------------------------------------ metin mesajları
    fun handleText(msg: JSONObject) {
        when (msg.optString("type")) {
            "xform" -> {
                val id = msg.getString("id")
                // "ms": bütün örneklerin matrisleri; yoksa tek matris "m"
                val ms = msg.optJSONArray("ms")
                val rows = if (ms != null) List(ms.length()) { ms.getJSONArray(it) } else listOf(msg.getJSONArray("m"))
                val inst = Array(rows.size) { i ->
                    val arr = rows[i]
                    instanceOf(FloatArray(16) { arr.getDouble(it).toFloat() })
                }
                if (inst.isEmpty()) return
                val obj = objects[id]
                if (obj != null) obj.instances = inst else pendingMatrix[id] = inst
            }
            "remove" -> {
                val id = msg.getString("id")
                objects.remove(id)?.let { o -> o.subs.forEach { toRelease.add(it) } }
                pendingMatrix.remove(id)
            }
            "lights" -> lights = parseLights(msg)
            "scene_reset" -> clear()
        }
    }

    fun clear() {
        for (o in objects.values) o.subs.forEach { toRelease.add(it) }
        objects.clear()
        pendingMatrix.clear()
    }

    private fun instanceOf(r: FloatArray): Instance {
        // Satır sıralı -> OpenGL sütun sıralı
        val col = FloatArray(16)
        for (row in 0 until 4) for (c in 0 until 4) col[c * 4 + row] = r[row * 4 + c]
        return Instance(col, normalMatrix(col))
    }

    // ------------------------------------------------------------------ ikili şekil mesajı (tür 10)
    fun handleMesh(data: ByteArray) {
        val bb = ByteBuffer.wrap(data)
        if (bb.get() != 10.toByte()) return
        val hlen = bb.int
        val header = JSONObject(String(data, 5, hlen, Charsets.UTF_8))
        bb.position(5 + hlen)
        bb.order(ByteOrder.LITTLE_ENDIAN)
        val id = header.getString("id")
        val subsJson = header.getJSONArray("sub")
        val parsed = ArrayList<Triple<JSONObject, Array<Any?>, Bitmap?>>(subsJson.length())
        for (i in 0 until subsJson.length()) {
            val s = subsJson.getJSONObject(i)
            val nv = s.getInt("verts")
            val nt = s.getInt("tris")
            val hasUv = s.optBoolean("uv", false)
            val texLen = s.optInt("tex", 0)
            val pos = readFloats(bb, nv * 3)
            val nrm = readFloats(bb, nv * 3)
            val uv = if (hasUv) readFloats(bb, nv * 2) else null
            val idx = readInts(bb, nt * 3)
            var bmp: Bitmap? = null
            if (texLen > 0) {
                val start = bb.position()
                bmp = decodeTexture(data, start, texLen)
                bb.position(start + texLen)
            }
            parsed.add(Triple(s, arrayOf(pos, nrm, uv, idx, nt * 3), bmp))
        }
        // Ek dokular mesajın sonunda, alt parça sırasıyla
        val subs = ArrayList<SubMesh>(parsed.size)
        for ((s, arr, bmp) in parsed) {
            val maps = ArrayList<TexMap>()
            val mj = s.optJSONArray("maps")
            if (mj != null) for (k in 0 until mj.length()) {
                val m = mj.getJSONObject(k)
                val len = m.optInt("len", 0)
                val start = bb.position()
                if (len <= 0 || start + len > data.size) continue
                val kind = KINDS.indexOf(m.optString("k"))
                val mb = if (kind >= 0) decodeTexture(data, start, len) else null
                bb.position(start + len)
                if (kind < 0) continue
                val rm = m.optJSONArray("rm")
                maps.add(TexMap(kind, mb, uvm(m.optJSONArray("uvm")), m.optInt("ch", 0),
                    rm?.optDouble(0, 0.0)?.toFloat() ?: 0f, rm?.optDouble(1, 1.0)?.toFloat() ?: 1f,
                    m.optDouble("s", 1.0).toFloat()))
            }
            val c = s.optJSONArray("color")
            val color = if (c != null && c.length() >= 3)
                floatArrayOf(c.getDouble(0).toFloat(), c.getDouble(1).toFloat(), c.getDouble(2).toFloat(),
                    if (c.length() > 3) c.getDouble(3).toFloat() else 1f)
            else floatArrayOf(0.8f, 0.8f, 0.8f, 1f)
            val e = s.optJSONArray("emit")
            val mat = Material(
                uvm = uvm(s.optJSONArray("uvm")),
                texAlpha = s.optBoolean("talpha", false) && bmp != null,
                rough = s.optDouble("rough", 0.5).toFloat(),
                metal = s.optDouble("metal", 0.0).toFloat(),
                spec = s.optDouble("spec", 0.5).toFloat(),
                alpha = s.optDouble("alpha", 1.0).toFloat(),
                trans = s.optDouble("trans", 0.0).toFloat(),
                emit = if (e != null && e.length() >= 3) FloatArray(3) { e.getDouble(it).toFloat() } else floatArrayOf(0f, 0f, 0f),
                mode = s.optInt("mode", MODE_OPAQUE),
                maps = maps,
            )
            @Suppress("UNCHECKED_CAST")
            subs.add(SubMesh(arr[0] as FloatBuffer, arr[1] as FloatBuffer, arr[2] as FloatBuffer?,
                arr[3] as IntBuffer, arr[4] as Int, color, bmp, mat))
        }
        val obj = SceneObject(id, subs)
        // Önceki matrisi koru (şekil değişince konum aynı kalır)
        objects[id]?.let { old ->
            obj.instances = old.instances
            old.subs.forEach { toRelease.add(it) }
        }
        pendingMatrix.remove(id)?.let { obj.instances = it }
        objects[id] = obj
    }

    // ------------------------------------------------------------------ ortam mesajı (tür 11)
    /** rotOverride: kayıtlı sunumda ortamın hizalamasız dönüşü (ARCore -> Blender, satır sıralı 9). */
    fun handleEnv(data: ByteArray, rotOverride: FloatArray? = null) {
        val bb = ByteBuffer.wrap(data)
        if (bb.get() != 11.toByte()) return
        val hlen = bb.int
        val header = JSONObject(String(data, 5, hlen, Charsets.UTF_8))
        val w = header.getInt("w"); val h = header.getInt("h")
        if (w <= 0 || h <= 0 || 5 + hlen + w * h * 12 > data.size) return
        bb.position(5 + hlen)
        bb.order(ByteOrder.LITTLE_ENDIAN)
        val px = FloatArray(w * h * 3)
        bb.asFloatBuffer().get(px)
        val sh = floats(header.optJSONArray("sh"), 27) ?: return
        val rot = rotOverride ?: floats(header.optJSONArray("rot"), 9) ?: DEFAULT_ROT
        env = Env(w, h, px, sh, rot)
        envVersion++
    }

    private fun parseLights(msg: JSONObject): Lights {
        val arr = msg.optJSONArray("lights") ?: JSONArray()
        val n = minOf(arr.length(), MAX_LIGHTS)
        val pos = FloatArray(MAX_LIGHTS * 4); val dir = FloatArray(MAX_LIGHTS * 4)
        val col = FloatArray(MAX_LIGHTS * 3); val inner = FloatArray(MAX_LIGHTS)
        for (i in 0 until n) {
            val l = arr.getJSONObject(i)
            val p = floats(l.optJSONArray("p"), 3) ?: floatArrayOf(0f, 0f, 0f)
            val d = floats(l.optJSONArray("d"), 3) ?: floatArrayOf(0f, 1f, 0f)
            val c = floats(l.optJSONArray("c"), 3) ?: floatArrayOf(0f, 0f, 0f)
            System.arraycopy(p, 0, pos, i * 4, 3); pos[i * 4 + 3] = l.optInt("k", 0).toFloat()
            System.arraycopy(d, 0, dir, i * 4, 3); dir[i * 4 + 3] = l.optDouble("co", -2.0).toFloat()
            System.arraycopy(c, 0, col, i * 3, 3)
            inner[i] = l.optDouble("ci", -1.0).toFloat()
        }
        return Lights(n, pos, dir, col, inner, msg.optDouble("exposure", 1.0).toFloat(), msg.optInt("view", 1))
    }

    private fun readFloats(bb: ByteBuffer, n: Int): FloatBuffer {
        val out = ByteBuffer.allocateDirect(n * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
        val tmp = FloatArray(n)
        bb.asFloatBuffer().get(tmp)
        bb.position(bb.position() + n * 4)
        out.put(tmp).rewind()
        return out
    }

    private fun readInts(bb: ByteBuffer, n: Int): IntBuffer {
        val out = ByteBuffer.allocateDirect(n * 4).order(ByteOrder.nativeOrder()).asIntBuffer()
        val tmp = IntArray(n)
        bb.asIntBuffer().get(tmp)
        bb.position(bb.position() + n * 4)
        out.put(tmp).rewind()
        return out
    }

    private fun decodeTexture(data: ByteArray, off: Int, len: Int): Bitmap? {
        return try {
            val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(data, off, len, opts)
            var sample = 1
            while (opts.outWidth / sample > MAX_TEX || opts.outHeight / sample > MAX_TEX) sample *= 2
            BitmapFactory.decodeByteArray(data, off, len, BitmapFactory.Options().apply { inSampleSize = sample })
        } catch (e: Throwable) {
            null
        }
    }

    companion object {
        private const val MAX_TEX = 2048
        const val MAX_LIGHTS = 8
        const val MODE_OPAQUE = 0
        const val MODE_CLIP = 1
        const val MODE_BLEND = 2
        const val MAP_NORMAL = 0
        const val MAP_ROUGH = 1
        const val MAP_METAL = 2
        const val MAP_ALPHA = 3
        const val MAP_EMIT = 4
        private val KINDS = listOf("normal", "rough", "metal", "alpha", "emit")
        val IDENTITY_UV = floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f)
        /** ARCore (Y yukarı) -> Blender (Z yukarı), satır sıralı. */
        val DEFAULT_ROT = floatArrayOf(1f, 0f, 0f, 0f, 0f, -1f, 0f, 1f, 0f)

        /** Blender'dan ışık bilgisi gelmeden önce: yukarıdan, hafif önden bir güneş; AgX görünümü. */
        val DEFAULT_LIGHTS: Lights = run {
            val l = floatArrayOf(0.3f, 1.0f, 0.5f)
            val n = kotlin.math.sqrt(l[0] * l[0] + l[1] * l[1] + l[2] * l[2])
            val pos = FloatArray(MAX_LIGHTS * 4); val dir = FloatArray(MAX_LIGHTS * 4)
            val col = FloatArray(MAX_LIGHTS * 3); val inner = FloatArray(MAX_LIGHTS)
            dir[0] = l[0] / n; dir[1] = l[1] / n; dir[2] = l[2] / n; dir[3] = -2f
            col[0] = 2.5f; col[1] = 2.5f; col[2] = 2.5f
            Lights(1, pos, dir, col, inner, 1f, 1)
        }

        private fun floats(a: JSONArray?, n: Int): FloatArray? {
            if (a == null || a.length() < n) return null
            return FloatArray(n) { a.getDouble(it).toFloat() }
        }

        private fun uvm(a: JSONArray?): FloatArray = floats(a, 6) ?: IDENTITY_UV.copyOf()

        fun identity(): FloatArray = FloatArray(16).also { Matrix.setIdentityM(it, 0) }

        /** Sütun sıralı 4x4'ün sol üst 3x3'ünün ters-devriği (sütun sıralı 3x3). */
        fun normalMatrix(m: FloatArray): FloatArray {
            val a = m[0]; val b = m[4]; val c = m[8]
            val d = m[1]; val e = m[5]; val f = m[9]
            val g = m[2]; val h = m[6]; val i = m[10]
            val det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
            if (kotlin.math.abs(det) < 1e-12f) return floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 1f)
            val inv = 1f / det
            // Ters matrisin devriği = kofaktör matrisi / det (satır sıralı kofaktörler -> sütun sıralı yazım)
            val r00 = (e * i - f * h) * inv; val r01 = -(d * i - f * g) * inv; val r02 = (d * h - e * g) * inv
            val r10 = -(b * i - c * h) * inv; val r11 = (a * i - c * g) * inv; val r12 = -(a * h - b * g) * inv
            val r20 = (b * f - c * e) * inv; val r21 = -(a * f - c * d) * inv; val r22 = (a * e - b * d) * inv
            // N = (M⁻¹)ᵀ ; satır r, sütun c elemanı: kofaktör(r,c)/det. Sütun sıralı dizi: [c*3 + r]
            return floatArrayOf(r00, r10, r20, r01, r11, r21, r02, r12, r22)
        }

        /** float32 -> float16 (yarım) bit deseni; çok küçükler sıfıra, çok büyükler 65504'e. */
        fun toHalf(f: Float): Short {
            val bits = java.lang.Float.floatToRawIntBits(f)
            val sign = (bits ushr 16) and 0x8000
            val v = bits and 0x7fffffff
            if (v >= 0x477fe000) return (sign or 0x7bff).toShort()
            if (v < 0x38800000) return sign.toShort()
            return (sign or ((v - 0x38000000 + 0x1000) ushr 13)).toShort()
        }
    }
}
