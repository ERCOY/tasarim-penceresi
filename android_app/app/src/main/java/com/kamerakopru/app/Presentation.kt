package com.kamerakopru.app

import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Bilgisayarsız sunum: Blender'dan gelen sahne telefonda saklanır, sonra bağlantısız açılır.
 *
 * Canlıyken gelen her obje şekli (tür 10) ve ortam (tür 11) olduğu gibi [live] klasörüne yazılır
 * (şekiller objenin yerel uzayındadır, hizalamadan bağımsız). "Tasarımı İncele"ye basılınca Blender
 * {"type":"save"} paketiyle objelerin hizalamasız matrislerini, ışıkları, ortamın dönüşünü ve
 * kâğıtları gönderir; [save] bunları şekillerle birlikte [saved] klasörüne yazar (eski kayıt silinir).
 * [load] kayıtlı sahneyi [SceneStore]'a yükler. Android sınıfı kullanmaz (birim testte çalışır).
 */
class Presentation(filesDir: File, cacheDir: File) {

    private val live = File(cacheDir, "canli")
    private val saved = File(filesDir, "sunum")
    private val saving = File(filesDir, "sunum_yeni")
    private val lock = Any()

    class Result(val ok: Boolean, val objects: Int = 0, val bytes: Long = 0, val error: String = "")

    // ------------------------------------------------------------------ canlı akışın kopyası
    // Gelen veri hemen diske yazılmaz (düzenlerken aynı obje saniyede 10 kez gelebilir). Her dosyanın
    // yalnız son hâli bekler ve ~1 sn sonra arka planda yazılır; [save] önce bekleyenleri yazar.
    private val pending = LinkedHashMap<File, ByteArray>()   // pendingLock ile
    private val pendingLock = Any()
    private var flushScheduled = false                      // pendingLock ile
    private val writer = java.util.concurrent.Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "SunumYazici").apply { isDaemon = true; priority = Thread.MIN_PRIORITY }
    }

    fun onMesh(data: ByteArray) {
        val id = meshId(data) ?: return
        queue(File(live, fileName(id)), data)
    }

    fun onEnv(data: ByteArray) = queue(File(live, ENV_FILE), data)

    fun onText(msg: JSONObject) {
        when (msg.optString("type")) {
            "remove" -> synchronized(lock) {
                val f = File(live, fileName(msg.optString("id")))
                synchronized(pendingLock) { pending.remove(f) }
                f.delete()
            }
            "scene_reset" -> synchronized(lock) {
                synchronized(pendingLock) { pending.clear() }
                live.listFiles()?.forEach { it.delete() }
            }
        }
    }

    private fun queue(f: File, data: ByteArray) {
        synchronized(pendingLock) {
            pending[f] = data
            if (flushScheduled) return
            flushScheduled = true
        }
        try {
            writer.schedule({ synchronized(lock) { flushLocked() } }, FLUSH_DELAY_MS, java.util.concurrent.TimeUnit.MILLISECONDS)
        } catch (e: java.util.concurrent.RejectedExecutionException) {
            synchronized(lock) { flushLocked() }
        }
    }

    /** Bekleyenleri sırayla yazar (lock tutulurken çağrılır). */
    private fun flushLocked() {
        while (true) {
            val e = synchronized(pendingLock) {
                val iter = pending.entries.iterator()
                if (!iter.hasNext()) { flushScheduled = false; null }
                else { val n = iter.next(); val p = n.key to n.value; iter.remove(); p }
            } ?: return
            try { write(e.first, e.second) } catch (ex: Exception) { /* tek dosyanın hatası diğerlerini durdurmasın */ }
        }
    }

    private fun write(f: File, data: ByteArray) = synchronized(lock) {
        live.mkdirs()
        val tmp = File(f.path + ".tmp")
        tmp.writeBytes(data)
        if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f) }
    }

    // ------------------------------------------------------------------ kaydet
    fun save(pkg: JSONObject): Result = synchronized(lock) {
        flushLocked()   // bekleyen son şekiller önce diske
        val err = pkg.optString("error", "")
        if (err.isNotEmpty()) return Result(false, error = err)
        val objects = pkg.optJSONArray("objects") ?: JSONArray()
        saving.deleteRecursively()
        saving.mkdirs()
        var bytes = 0L
        val missing = ArrayList<String>()
        for (i in 0 until objects.length()) {
            val id = objects.getJSONObject(i).getString("id")
            val src = File(live, fileName(id))
            if (!src.exists()) { missing.add(id); continue }
            bytes += src.length()
            src.copyTo(File(saving, fileName(id)), overwrite = true)
        }
        if (missing.isNotEmpty()) {
            saving.deleteRecursively()
            return Result(false, error = "telefonda olmayan obje: " + missing.take(3).joinToString(", "))
        }
        val env = File(live, ENV_FILE)
        if (env.exists()) { bytes += env.length(); env.copyTo(File(saving, ENV_FILE), overwrite = true) }
        File(saving, SCENE_FILE).writeText(pkg.toString(), Charsets.UTF_8)
        saved.deleteRecursively()
        if (!saving.renameTo(saved)) {
            saving.copyRecursively(saved, overwrite = true)
            saving.deleteRecursively()
        }
        Result(true, objects.length(), bytes)
    }

    /** Kayıtlı sunumun zamanı ("27.11.2026 19:40"); kayıt yoksa null. */
    fun made(): String? = synchronized(lock) {
        val f = File(saved, SCENE_FILE)
        if (!f.exists()) return null
        return try { JSONObject(f.readText(Charsets.UTF_8)).optString("made", "") } catch (e: Exception) { null }
    }

    fun exists(): Boolean = made() != null

    // ------------------------------------------------------------------ aç
    /** Kayıtlı sahneyi [scene]'e yükler (önceki objeler silinir). Kayıt yoksa false. */
    fun load(scene: SceneStore): Boolean {
        val pkg: JSONObject
        val meshes = ArrayList<ByteArray>()
        var env: ByteArray? = null
        synchronized(lock) {
            val f = File(saved, SCENE_FILE)
            if (!f.exists()) return false
            pkg = try { JSONObject(f.readText(Charsets.UTF_8)) } catch (e: Exception) { return false }
            val objects = pkg.optJSONArray("objects") ?: JSONArray()
            for (i in 0 until objects.length()) {
                val mf = File(saved, fileName(objects.getJSONObject(i).getString("id")))
                if (mf.exists()) meshes.add(mf.readBytes())
            }
            val ef = File(saved, ENV_FILE)
            if (ef.exists()) env = ef.readBytes()
        }
        scene.clear()
        for (m in meshes) try { scene.handleMesh(m) } catch (e: Exception) {}
        val objects = pkg.optJSONArray("objects") ?: JSONArray()
        for (i in 0 until objects.length()) try { scene.handleText(objects.getJSONObject(i)) } catch (e: Exception) {}
        pkg.optJSONObject("lights")?.let { try { scene.handleText(it) } catch (e: Exception) {} }
        env?.let { e ->
            val rot = pkg.optJSONArray("env_rot")
            try { scene.handleEnv(e, if (rot != null && rot.length() == 9) FloatArray(9) { rot.getDouble(it).toFloat() } else null) }
            catch (ex: Exception) {}
        }
        return true
    }

    /** Kayıttaki A4 kâğıtlar (ad, Blender dünyasında ARCore eksenleriyle satır sıralı 4x4) — kâğıt hizalaması için. */
    fun papers(): List<Pair<String, FloatArray>> = synchronized(lock) {
        val f = File(saved, SCENE_FILE)
        if (!f.exists()) return emptyList()
        val arr = try { JSONObject(f.readText(Charsets.UTF_8)).optJSONArray("papers") } catch (e: Exception) { null }
            ?: return emptyList()
        List(arr.length()) { i ->
            val p = arr.getJSONObject(i)
            val m = p.getJSONArray("m")
            p.optString("name") to FloatArray(16) { m.getDouble(it).toFloat() }
        }
    }

    companion object {
        private const val ENV_FILE = "ortam.bin"
        private const val FLUSH_DELAY_MS = 1_000L   // canlı önbellek en geç bu kadar sonra diske yazılır
        private const val SCENE_FILE = "sahne.json"

        /** Tür-10 mesajının başlığındaki obje kimliği. */
        fun meshId(data: ByteArray): String? {
            if (data.size < 5 || data[0] != 10.toByte()) return null
            val hlen = ((data[1].toInt() and 0xff) shl 24) or ((data[2].toInt() and 0xff) shl 16) or
                ((data[3].toInt() and 0xff) shl 8) or (data[4].toInt() and 0xff)
            if (hlen <= 0 || 5 + hlen > data.size) return null
            return try { JSONObject(String(data, 5, hlen, Charsets.UTF_8)).getString("id") } catch (e: Exception) { null }
        }

        /**
         * Kayıt anındaki hizalama: paketin "w" alanı (kayıt uzayı -> ARCore dünyası, satır sıralı)
         * OpenGL'in sütun sıralı düzeninde. Yoksa ya da bozuksa null.
         */
        fun alignMatrix(pkg: JSONObject): FloatArray? {
            val w = pkg.optJSONArray("w") ?: return null
            if (w.length() != 16) return null
            return try {
                FloatArray(16) { i -> w.getDouble((i % 4) * 4 + i / 4).toFloat() }
            } catch (e: Exception) { null }
        }

        /** Obje adından güvenli, kısa dosya adı (adda her karakter olabilir, uzun da olabilir). */
        fun fileName(id: String): String {
            val d = java.security.MessageDigest.getInstance("SHA-256").digest(id.toByteArray(Charsets.UTF_8))
            return "obje_" + d.take(16).joinToString("") { "%02x".format(it) } + ".bin"
        }
    }
}
