package com.kamerakopru.app

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Bilgisayarsız sunumda kâğıtla hizalama — Blender eklentisindeki alignment.py'nin telefondaki karşılığı.
 *
 * Blender dünyası = W · AR_TO_BLENDER · ARCore; W = öteleme · Rz(yaw) ("ham" dünya = AR_TO_BLENDER · ARCore).
 * Kâğıtlar kayıttaki A4 nesneleridir (Blender dünyasında). Sabitlik (Blender'daki hizalamayla aynı): ilk hizalama daha çok kareyle,
 * sonra küçük farklar (3 cm / 1°) uygulanmaz; büyük kayma 1 sn'de kâğıdın olduğu yerde düz çizgiyle kayarak düzelir.
 * Blender'da karşılığı olmayan kâğıt (en yakın kâğıttan 2 m uzak) yok sayılır (sunumda kâğıt eklenmez).
 *
 * Bütün yöntemler iş parçacığı güvenlidir (kâğıt bulma ayrı iş parçacığında, çizim GL iş parçacığında).
 */
class PaperAlign(val papers: List<Paper>) {

    /** Kâğıt: Blender dünyasında merkez ve yön (+X kısa kenarın açısı). */
    class Paper(val name: String, val pos: DoubleArray, val yaw: Double) {
        companion object {
            /** Kayıttaki matris (BLENDER_TO_AR · matrix_world, satır sıralı 16 sayı) -> Blender dünyası. */
            fun fromSaved(name: String, m: FloatArray): Paper {
                // matrix_world = AR_TO_BLENDER · m; AR_TO_BLENDER satırları: (x), (-z), (y)
                val pos = doubleArrayOf(m[3].toDouble(), -m[11].toDouble(), m[7].toDouble())
                val xAxisX = m[0].toDouble(); val xAxisY = -m[8].toDouble()   // Blender'da +X ekseninin x, y'si
                return Paper(name, pos, atan2(xAxisY, xAxisX))
            }
        }
    }

    private class Sample(
        val time: Double, val paper: Int, val wYaw: Double, val t: DoubleArray,
        val kind: Int, val good: Boolean, val raw: DoubleArray,
    )

    private val lock = Any()
    private var wYaw = 0.0
    private var wT = doubleArrayOf(0.0, 0.0, 0.0)
    @Volatile var aligned = false
        private set
    @Volatile var paperName = ""
        private set
    /** Hizalama yokken birden çok kâğıt varsa başlangıç kâğıdı (listeden seçilir). */
    @Volatile var startPaper: Int? = null
    private val window = ArrayDeque<Sample>()
    private var glide: DoubleArray? = null   // t0, yaw0, tx0, ty0, tz0, yaw1, tx1, ty1, tz1, rawx, rawy, rawz
    private var glideStepAt = -1e9
    /** W değiştikçe artar (çizim yeni matrisi alsın). */
    @Volatile var version = 0
        private set

    // ------------------------------------------------------------ küçük yardımcılar
    private fun rz(yaw: Double, v: DoubleArray) = doubleArrayOf(
        cos(yaw) * v[0] - sin(yaw) * v[1], sin(yaw) * v[0] + cos(yaw) * v[1], v[2])

    private fun applyW(yaw: Double, t: DoubleArray, v: DoubleArray): DoubleArray {
        val r = rz(yaw, v)
        return doubleArrayOf(r[0] + t[0], r[1] + t[1], r[2] + t[2])
    }

    private fun len(a: DoubleArray, b: DoubleArray): Double {
        val x = a[0] - b[0]; val y = a[1] - b[1]; val z = a[2] - b[2]
        return sqrt(x * x + y * y + z * z)
    }

    // ------------------------------------------------------------ başlangıç
    /** Kayıt anındaki hizalama (paketin "w"si, sütun sıralı; kayıt uzayı -> ARCore) ile hizalı başlar. */
    fun startFrom(g: FloatArray) = synchronized(lock) {
        // W⁻¹ = A2B · G · B2A. A2B (x,y,z) = (x,-z,y); B2A (x,y,z) = (x,z,-y).
        fun gApply(v: DoubleArray): DoubleArray = DoubleArray(3) { r ->
            g[r] * v[0] + g[4 + r] * v[1] + g[8 + r] * v[2] + g[12 + r]
        }
        fun wiApply(v: DoubleArray): DoubleArray {
            val ar = gApply(doubleArrayOf(v[0], v[2], -v[1]))
            return doubleArrayOf(ar[0], -ar[2], ar[1])
        }
        val o = wiApply(doubleArrayOf(0.0, 0.0, 0.0))
        val x = wiApply(doubleArrayOf(1.0, 0.0, 0.0))
        val yi = atan2(x[1] - o[1], x[0] - o[0])
        wYaw = wrap(-yi)
        val t = rz(-yi, o)
        wT = doubleArrayOf(-t[0], -t[1], -t[2])
        aligned = true
        glide = null
        window.clear()
        version++
    }

    // ------------------------------------------------------------ kâğıt sonuçları
    private fun choose(world: DoubleArray): Int? {
        if (papers.isEmpty()) return null
        if (!aligned) {
            if (papers.size == 1) return 0
            return startPaper
        }
        val d = papers.indices.map { len(papers[it].pos, world) to it }.sortedBy { it.first }
        if (d[0].first > NEW_PAPER_DIST) return null                 // Blender'da olmayan kâğıt
        if (d.size > 1 && d[0].first > 0.5 * d[1].first) return null  // hangi kâğıt olduğu belirsiz
        return d[0].second
    }

    private fun handle(det: PaperDetector.Det, now: Double) {
        if (det.dist > MAX_DIST || det.elev < MIN_ELEV || det.px < MIN_PX) return
        val raw = det.center
        val world = applyW(wYaw, wT, raw)
        val ti = choose(world) ?: return
        val target = papers[ti]
        if (aligned && abs(world[2] - target.pos[2]) > MAX_DZ) return
        var yaw = det.yaw
        if (!det.sure) {
            if (!aligned) return
            if (abs(wrap(wYaw + det.yawAlt - target.yaw)) < abs(wrap(wYaw + yaw - target.yaw))) yaw = det.yawAlt
        } else if (aligned && papers.size > 1 && abs(Math.toDegrees(wrap(wYaw + yaw - target.yaw))) > 60.0) {
            return
        }
        val wy = wrap(target.yaw - yaw)
        val r = rz(wy, raw)
        val t = doubleArrayOf(target.pos[0] - r[0], target.pos[1] - r[1], target.pos[2] - r[2])
        if (window.isNotEmpty() && window.last().paper != ti) window.clear()
        val good = det.kind == 0 && det.elev >= GOOD_ELEV
        window.addLast(Sample(now, ti, wy, t, det.kind, good, raw))
    }

    private fun tryApply(now: Double): Boolean {
        val win = if (aligned) WINDOW else FIRST_WINDOW
        val need = if (aligned) MIN_SAMPLES else FIRST_SAMPLES
        while (window.isNotEmpty() && now - window.first().time > win) window.removeFirst()
        if (window.size < need) return false
        var use = window.filter { it.good }
        if (use.size < need) use = window.filter { it.kind == 0 }
        if (use.size < need) use = window.toList()
        val ref = use.last().wYaw
        val yaw = ref + use.sumOf { wrap(it.wYaw - ref) } / use.size
        val t = DoubleArray(3) { k -> use.sumOf { it.t[k] } / use.size }
        val rawRef = use.last().raw
        val pts = use.map { applyW(it.wYaw, it.t, rawRef) }
        val pm = DoubleArray(3) { k -> pts.sumOf { it[k] } / pts.size }
        if (use.maxOf { abs(Math.toDegrees(wrap(it.wYaw - yaw))) } > MAX_SPREAD_YAW ||
            pts.maxOf { len(it, pm) } > MAX_SPREAD_POS) {
            window.removeFirst()
            return false
        }
        val newYaw = wrap(yaw)
        val name = papers[window.last().paper].name
        if (!aligned) {
            wYaw = newYaw; wT = t
            glide = null
            aligned = true
            paperName = name
            version++
            return true
        }
        paperName = name
        val g = glide
        val goalYaw = g?.get(5) ?: wYaw
        val goalT = if (g != null) doubleArrayOf(g[6], g[7], g[8]) else wT
        val dPos = len(applyW(newYaw, t, rawRef), applyW(goalYaw, goalT, rawRef))
        val dYaw = abs(Math.toDegrees(wrap(newYaw - goalYaw)))
        if (dPos < HOLD_POS && dYaw < HOLD_YAW) return false
        glide = doubleArrayOf(now, wYaw, wT[0], wT[1], wT[2], newYaw, t[0], t[1], t[2], rawRef[0], rawRef[1], rawRef[2])
        glideStepAt = -1e9
        return false
    }

    private fun glideStep(now: Double): Boolean {
        val g = glide ?: return false
        if (now - glideStepAt < GLIDE_STEP) return false
        val s = ((now - g[0]) / GLIDE_TIME).coerceIn(0.0, 1.0)
        val y0 = g[1]; val t0 = doubleArrayOf(g[2], g[3], g[4])
        val y1 = g[5]; val t1 = doubleArrayOf(g[6], g[7], g[8])
        if (s >= 1.0) {
            wYaw = y1; wT = t1; glide = null; version++
            return true
        }
        val raw = doubleArrayOf(g[9], g[10], g[11])
        val y = y0 + s * wrap(y1 - y0)
        val p0 = applyW(y0, t0, raw); val p1 = applyW(y1, t1, raw)
        val p = DoubleArray(3) { p0[it] + (p1[it] - p0[it]) * s }
        val r = rz(y, raw)
        wYaw = wrap(y); wT = doubleArrayOf(p[0] - r[0], p[1] - r[1], p[2] - r[2])
        glideStepAt = now
        version++
        return true
    }

    /** Bir karenin kâğıt sonuçları (kâğıt bulma iş parçacığından). İlk hizalama olduysa true. */
    fun onDetections(dets: List<PaperDetector.Det>, now: Double): Boolean = synchronized(lock) {
        for (d in dets) handle(d, now)
        tryApply(now)
    }

    /** Her karede (GL iş parçacığından): süren yavaş düzeltmenin adımı. */
    fun tick(now: Double): Boolean = synchronized(lock) { glideStep(now) }

    /**
     * Çizim matrisi G (sütun sıralı): kayıt uzayı (BLENDER_TO_AR · Blender) -> ARCore = B2A · W⁻¹ · A2B.
     * Hizalama yoksa false.
     */
    fun renderMatrix(out: FloatArray): Boolean = synchronized(lock) {
        if (!aligned) return false
        fun apply(s: DoubleArray): DoubleArray {
            val b = doubleArrayOf(s[0], -s[2], s[1])                       // A2B
            val v = rz(-wYaw, doubleArrayOf(b[0] - wT[0], b[1] - wT[1], b[2] - wT[2]))   // W⁻¹
            return doubleArrayOf(v[0], v[2], -v[1])                        // B2A
        }
        val o = apply(doubleArrayOf(0.0, 0.0, 0.0))
        for (c in 0 until 3) {
            val e = DoubleArray(3); e[c] = 1.0
            val v = apply(e)
            for (r in 0 until 3) out[c * 4 + r] = (v[r] - o[r]).toFloat()
            out[c * 4 + 3] = 0f
        }
        for (r in 0 until 3) out[12 + r] = o[r].toFloat()
        out[15] = 1f
        true
    }

    /** Testler için: o anki W (yaw, tx, ty, tz). */
    fun current(): DoubleArray = synchronized(lock) { doubleArrayOf(wYaw, wT[0], wT[1], wT[2]) }

    companion object {
        const val MAX_DIST = 3.0
        const val MIN_ELEV = 12.0
        const val GOOD_ELEV = 20.0
        const val MIN_PX = 60.0
        const val MAX_DZ = 0.15
        const val WINDOW = 2.0
        const val MIN_SAMPLES = 4
        const val MAX_SPREAD_POS = 0.03
        const val MAX_SPREAD_YAW = 1.0
        const val FIRST_WINDOW = 3.0
        const val FIRST_SAMPLES = 6
        const val HOLD_POS = 0.03
        const val HOLD_YAW = 1.0
        const val GLIDE_TIME = 1.0
        const val GLIDE_STEP = 0.1
        const val NEW_PAPER_DIST = 2.0

        fun wrap(a: Double): Double {
            var x = (a + PI) % (2 * PI)
            if (x < 0) x += 2 * PI
            return x - PI
        }
    }
}
