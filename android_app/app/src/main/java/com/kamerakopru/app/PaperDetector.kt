package com.kamerakopru.app

import org.opencv.core.Core
import org.opencv.core.CvType
import org.opencv.core.Mat
import org.opencv.core.MatOfInt
import org.opencv.core.MatOfPoint
import org.opencv.core.MatOfPoint2f
import org.opencv.core.Point
import org.opencv.core.Rect
import org.opencv.core.Scalar
import org.opencv.core.Size
import org.opencv.imgproc.Imgproc
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Kâğıt (A4) bulma — Blender eklentisindeki paper.py'nin telefondaki birebir karşılığı.
 *
 * 1. Görüntüde beyaz, dörtgen, içi dolu bölgeler aranır; köşe = iki kenar doğrusunun kesişimi (kenarların
 *    yalnız orta kısmı kullanılır: köşelerdeki bordo işaretler beyaz sayılmaz). Bulunamazsa dört bordo köşe
 *    işaretinden aranır (loş ışık, açık zemin).
 * 2. Kâğıdın yatay yattığı varsayılır: köşe ışınları kameranın 1 m altındaki yatay düzlemle kesilir, A4'e
 *    benzerlik oturtması yapılır; ölçek s ise kâğıt kameranın 1/s m altındadır.
 * 3. İşaretli (dolu) köşe, görüntü kâğıda açılarak bulunur; kâğıdın +Y (üst) kısa kenarındadır.
 *
 * Dünya: "ham" Blender dünyası = AR_TO_BLENDER · ARCore (Z yukarı, uygulamanın açıldığı nokta 0).
 * Kâğıdın yerel ekseni: merkez (0, 0), X kısa kenar (0,21 m), Y uzun kenar (0,297 m).
 */
object PaperDetector {

    const val A4_W = 0.210
    const val A4_H = 0.297
    /** Kâğıt köşeleri (yerel; üstten bakınca saat yönünün tersine): sol alt, sağ alt, sağ üst, sol üst. */
    val Q = arrayOf(
        doubleArrayOf(-A4_W / 2, -A4_H / 2), doubleArrayOf(A4_W / 2, -A4_H / 2),
        doubleArrayOf(A4_W / 2, A4_H / 2), doubleArrayOf(-A4_W / 2, A4_H / 2),
    )
    private val TOP_CORNERS = setOf(2, 3)

    private const val WORK_SIDE = 640
    private const val MIN_AREA_FRAC = 0.0012
    private const val SAT_MAX = 80
    private const val SOLIDITY_MIN = 0.85
    private const val EDGE_T0 = 0.3
    private const val EDGE_T1 = 0.7
    const val MAX_RMS = 0.008
    private const val INK_PX_PER_MM = 2.0
    private const val INK_PATCH_MM = 45.0
    private const val INK_INSET_MM = 3.0
    private const val INK_MIN_GAP = 0.12
    private const val MARK_MAX = 8

    /** Kamera iç parametreleri (görüntünün kendi pikselleriyle). */
    class Intr(val fx: Double, val fy: Double, val cx: Double, val cy: Double, val w: Int, val h: Int)

    /** ARCore kamera pozu (displayOrientedPose): t (x, y, z), q (x, y, z, w). */
    class Pose(val t: DoubleArray, val q: DoubleArray)

    /** Bulunan kâğıt (ham dünyada). */
    class Det(
        val center: DoubleArray, val yaw: Double, val yawAlt: Double, val sure: Boolean,
        val dist: Double, val elev: Double, val rms: Double, val px: Double,
        val corners: Array<DoubleArray>, val kind: Int = 0, val ink: DoubleArray? = null,
    ) {
        fun withKind(k: Int) = Det(center, yaw, yawAlt, sure, dist, elev, rms, px, corners, k, ink)
    }

    // ------------------------------------------------------------ küçük vektör yardımcıları
    private fun sub(a: DoubleArray, b: DoubleArray) = doubleArrayOf(a[0] - b[0], a[1] - b[1])
    private fun dot(a: DoubleArray, b: DoubleArray) = a[0] * b[0] + a[1] * b[1]
    private fun norm(a: DoubleArray) = hypot(a[0], a[1])

    private fun median(v: DoubleArray): Double {
        val s = v.sortedArray()
        val n = s.size
        return if (n % 2 == 1) s[n / 2] else 0.5 * (s[n / 2 - 1] + s[n / 2])
    }

    /** numpy.median eşdeğeri: 8 bitlik değerlerin ortancası (çift sayıda ise ortadaki ikisinin ortalaması). */
    private fun medianU8(hist: LongArray, n: Long): Double {
        if (n <= 0) return 0.0
        fun kth(k: Long): Int {
            var acc = 0L
            for (i in 0 until 256) { acc += hist[i]; if (acc > k) return i }
            return 255
        }
        return if (n % 2 == 1L) kth(n / 2).toDouble() else 0.5 * (kth(n / 2 - 1) + kth(n / 2))
    }

    private fun bytesOf(m: Mat): ByteArray {
        val c = if (m.isContinuous) m else m.clone()
        val b = ByteArray((c.total() * c.channels()).toInt())
        c.get(0, 0, b)
        return b
    }

    // ------------------------------------------------------------ kamera
    fun quatToMat(q: DoubleArray): Array<DoubleArray> {
        var x = q[0]; var y = q[1]; var z = q[2]; var w = q[3]
        val n = sqrt(x * x + y * y + z * z + w * w).takeIf { it > 0 } ?: 1.0
        x /= n; y /= n; z /= n; w /= n
        return arrayOf(
            doubleArrayOf(1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            doubleArrayOf(2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            doubleArrayOf(2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
        )
    }

    /** ARCore pozu -> (R, c) ham Blender dünyasında. AR_TO_BLENDER: (x, y, z) -> (x, -z, y). */
    fun cameraRaw(pose: Pose): Pair<Array<DoubleArray>, DoubleArray> {
        val m = quatToMat(pose.q)
        val r = arrayOf(m[0].copyOf(), doubleArrayOf(-m[2][0], -m[2][1], -m[2][2]), m[1].copyOf())
        val c = doubleArrayOf(pose.t[0], -pose.t[2], pose.t[1])
        return r to c
    }

    // ------------------------------------------------------------ hazırlık (bir kare için bir kez)
    private class Prep(val img: Mat) {
        val h = img.rows()
        val w = img.cols()
        val s = min(1.0, WORK_SIDE.toDouble() / max(h, w))
        val small: Mat = if (s < 1.0) Mat().also {
            Imgproc.resize(img, it, Size((w * s).roundToInt().toDouble(), (h * s).roundToInt().toDouble()), 0.0, 0.0, Imgproc.INTER_AREA)
        } else img
        val hsvSmall = Mat().also { Imgproc.cvtColor(small, it, Imgproc.COLOR_BGR2HSV) }
        val vSmall = Mat().also { Core.extractChannel(hsvSmall, it, 2) }
        val gray: Mat
        val refV: Double
        private var markPts: Array<DoubleArray>? = null

        init {
            val hsv = Mat()
            Imgproc.cvtColor(img, hsv, Imgproc.COLOR_BGR2HSV)
            val v = Mat()
            Core.extractChannel(hsv, v, 2)
            val g = Mat()
            Imgproc.GaussianBlur(v, g, Size(3.0, 3.0), 0.0)
            gray = Mat()
            g.convertTo(gray, CvType.CV_32F)
            val hist = LongArray(256)
            for (b in bytesOf(vSmall)) hist[b.toInt() and 0xff]++
            refV = medianU8(hist, vSmall.total())
        }

        fun markPoints(): Array<DoubleArray> {
            markPts?.let { return it }
            val cs = ArrayList<MatOfPoint>()
            Imgproc.findContours(markMask(img, refV), cs, Mat(), Imgproc.RETR_EXTERNAL, Imgproc.CHAIN_APPROX_NONE)
            val out = ArrayList<DoubleArray>()
            for (c in cs) for (p in c.toArray()) out.add(doubleArrayOf(p.x, p.y))
            return out.toTypedArray().also { markPts = it }
        }
    }

    // ------------------------------------------------------------ maskeler
    private fun paperMask(img: Mat, thr: Double): Mat {
        val hsv = Mat()
        Imgproc.cvtColor(img, hsv, Imgproc.COLOR_BGR2HSV)
        val v = Mat(); val s = Mat()
        Core.extractChannel(hsv, v, 2)
        Core.extractChannel(hsv, s, 1)
        Imgproc.GaussianBlur(v, v, Size(5.0, 5.0), 0.0)
        val a = Mat(); val b = Mat()
        Imgproc.threshold(v, a, thr, 255.0, Imgproc.THRESH_BINARY)                   // v > thr
        Imgproc.threshold(s, b, (SAT_MAX - 1).toDouble(), 255.0, Imgproc.THRESH_BINARY_INV) // s < 80
        val m = Mat()
        Core.bitwise_and(a, b, m)
        val k = Mat.ones(3, 3, CvType.CV_8U)
        Imgproc.morphologyEx(m, m, Imgproc.MORPH_OPEN, k)
        Imgproc.morphologyEx(m, m, Imgproc.MORPH_CLOSE, k)
        return m
    }

    /** Bordo köşe işaretleri: koyu (V < 0,6 · ortanca) ya da bordo ton; çok karanlık (V < 12) değil. */
    private fun markMask(img: Mat, refV: Double): Mat {
        val hsv = Mat()
        Imgproc.cvtColor(img, hsv, Imgproc.COLOR_BGR2HSV)
        val px = bytesOf(hsv)
        val n = img.rows() * img.cols()
        val out = ByteArray(n)
        val darkT = 0.6 * refV
        for (i in 0 until n) {
            val h = px[3 * i].toInt() and 0xff
            val s = px[3 * i + 1].toInt() and 0xff
            val v = px[3 * i + 2].toInt() and 0xff
            val dark = v < darkT
            val maroon = (h >= 150 || h <= 8) && s >= 55 && v <= 175
            if ((dark || maroon) && v >= 12) out[i] = 255.toByte()
        }
        val m = Mat(img.rows(), img.cols(), CvType.CV_8U)
        m.put(0, 0, out)
        Imgproc.morphologyEx(m, m, Imgproc.MORPH_CLOSE, Mat.ones(3, 3, CvType.CV_8U))
        return m
    }

    // ------------------------------------------------------------ geometri
    private fun intersect(l1: Pair<DoubleArray, DoubleArray>, l2: Pair<DoubleArray, DoubleArray>): DoubleArray? {
        val (p1, d1) = l1; val (p2, d2) = l2
        val det = d1[0] * (-d2[1]) - (-d2[0]) * d1[1]
        if (abs(det) < 1e-9) return null
        val rx = p2[0] - p1[0]; val ry = p2[1] - p1[1]
        val s0 = (rx * (-d2[1]) - (-d2[0]) * ry) / det
        return doubleArrayOf(p1[0] + s0 * d1[0], p1[1] + s0 * d1[1])
    }

    private fun fitLine(pts: List<DoubleArray>): Pair<DoubleArray, DoubleArray> {
        val m = MatOfPoint2f(*pts.map { Point(it[0].toFloat().toDouble(), it[1].toFloat().toDouble()) }.toTypedArray())
        val line = Mat()
        Imgproc.fitLine(m, line, Imgproc.DIST_HUBER, 0.0, 0.01, 0.01)
        val f = FloatArray(4)
        line.get(0, 0, f)
        return doubleArrayOf(f[2].toDouble(), f[3].toDouble()) to doubleArrayOf(f[0].toDouble(), f[1].toDouble())
    }

    private fun isConvex(q: Array<DoubleArray>): Boolean {
        var pos = 0; var neg = 0
        for (i in q.indices) {
            val a = q[i]; val b = q[(i + 1) % q.size]; val c = q[(i + 2) % q.size]
            val cr = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            if (cr > 0) pos++ else if (cr < 0) neg++
        }
        return (pos == 0 || neg == 0) && pos + neg > 0
    }

    private fun polyArea(q: Array<DoubleArray>): Double {
        var a = 0.0
        for (i in q.indices) { val p = q[i]; val r = q[(i + 1) % q.size]; a += p[0] * r[1] - r[0] * p[1] }
        return abs(a) / 2
    }

    /**
     * Doğrunun (p, d) dışa normali n boyunca gerçek kenarın kaç piksel ötede olduğu: parlaklığın en hızlı
     * değiştiği yer. polarity 1: içerisi açık (kâğıt), -1: içerisi koyu (köşe işareti). Bulunamazsa null.
     */
    private fun edgeOffset(
        gray: Mat, p: DoubleArray, d: DoubleArray, n: DoubleArray, a: DoubleArray, b: DoubleArray,
        fracs: DoubleArray? = null, polarity: Int = 1, rmax: Double = 5.0,
    ): Double? {
        val ta = dot(sub(a, p), d); val tb = dot(sub(b, p), d)
        val fr = fracs ?: DoubleArray(24) { EDGE_T0 + (EDGE_T1 - EDGE_T0) * it / 23.0 }
        val ts = DoubleArray(fr.size) { ta + (tb - ta) * fr[it] }
        val rCount = ((2 * rmax + 0.01) / 0.5).toInt() + 1
        val rs = DoubleArray(rCount) { -rmax + 0.5 * it }
        val mx = Mat(ts.size, rCount, CvType.CV_32F)
        val my = Mat(ts.size, rCount, CvType.CV_32F)
        val bx = FloatArray(ts.size * rCount); val by = FloatArray(ts.size * rCount)
        for (i in ts.indices) for (j in 0 until rCount) {
            bx[i * rCount + j] = (p[0] + ts[i] * d[0] + rs[j] * n[0]).toFloat()
            by[i * rCount + j] = (p[1] + ts[i] * d[1] + rs[j] * n[1]).toFloat()
        }
        mx.put(0, 0, bx); my.put(0, 0, by)
        val prof = Mat()
        Imgproc.remap(gray, prof, mx, my, Imgproc.INTER_LINEAR, Core.BORDER_REPLICATE)
        val pv = FloatArray(ts.size * rCount)
        prof.get(0, 0, pv)
        val offs = ArrayList<Double>()
        for (i in ts.indices) {
            val row = DoubleArray(rCount - 1) { (pv[i * rCount + it + 1] - pv[i * rCount + it]).toDouble() * polarity }
            var k = 0
            for (j in row.indices) if (row[j] < row[k]) k = j
            val first = pv[i * rCount].toDouble(); val last = pv[i * rCount + rCount - 1].toDouble()
            if (row[k] > -3.0 || abs(first - last) < 8.0 || k == 0 || k == row.size - 1) continue
            val y0 = row[k - 1]; val y1 = row[k]; val y2 = row[k + 1]
            val den = y0 - 2 * y1 + y2
            val s = if (abs(den) > 1e-6) 0.5 * (y0 - y2) / den else 0.0
            offs.add(rs[k] + 0.25 + 0.5 * s.coerceIn(-1.0, 1.0))
        }
        if (offs.size < max(4, ts.size / 3)) return null
        val o = offs.toDoubleArray()
        val med = median(o)
        if (abs(med) > rmax - 0.5 || median(DoubleArray(o.size) { abs(o[it] - med) }) > 1.0) return null
        return med
    }

    /** Kaba köşeler + tam çözünürlüklü kontur -> kenar doğrularının kesişimiyle hassas köşeler. */
    private fun refine(pts: Array<DoubleArray>, quad: Array<DoubleArray>, gray: Mat?): Array<DoubleArray>? {
        val lines = ArrayList<Pair<DoubleArray, DoubleArray>>()
        for (i in 0 until 4) {
            val a = quad[i]; val b = quad[(i + 1) % 4]
            val l = norm(sub(b, a))
            if (l < 8) return null
            val d = doubleArrayOf((b[0] - a[0]) / l, (b[1] - a[1]) / l)
            val mid = pts.filter { val t = dot(sub(it, a), d) / l; t > EDGE_T0 && t < EDGE_T1 }
            var p0 = a; var n = doubleArrayOf(-d[1], d[0]); var tol = max(4.0, 0.12 * l)
            var line: Pair<DoubleArray, DoubleArray>? = null
            for (pass in 0 until 2) {
                val sel = mid.filter { abs(dot(sub(it, p0), n)) < tol }
                if (sel.size < 6) return null
                line = fitLine(sel)
                p0 = line.first; n = doubleArrayOf(-line.second[1], line.second[0]); tol = 2.5
            }
            lines.add(line!!)
        }
        val cx = quad.sumOf { it[0] } / 4; val cy = quad.sumOf { it[1] } / 4
        for (i in 0 until 4) {
            val (p, d) = lines[i]
            var n = doubleArrayOf(-d[1], d[0])
            if ((p[0] - cx) * n[0] + (p[1] - cy) * n[1] < 0) n = doubleArrayOf(-n[0], -n[1])
            val off = gray?.let { edgeOffset(it, p, d, n, quad[i], quad[(i + 1) % 4]) } ?: 0.5
            lines[i] = doubleArrayOf(p[0] + off * n[0], p[1] + off * n[1]) to d
        }
        val out = ArrayList<DoubleArray>()
        for (i in 0 until 4) {
            val p = intersect(lines[(i + 3) % 4], lines[i]) ?: return null
            if (norm(sub(p, quad[i])) > 0.3 * norm(sub(quad[i], quad[(i + 3) % 4])) + 6) return null
            out.add(p)
        }
        return out.toTypedArray()
    }

    private fun roughQuad(cnt: MatOfPoint): Array<DoubleArray>? {
        val idx = MatOfInt()
        Imgproc.convexHull(cnt, idx)
        val all = cnt.toArray()
        val hull = MatOfPoint2f(*idx.toArray().map { Point(all[it].x, all[it].y) }.toTypedArray())
        val peri = Imgproc.arcLength(hull, true)
        for (eps in doubleArrayOf(0.02, 0.03, 0.04, 0.05, 0.06, 0.08)) {
            val ap = MatOfPoint2f()
            Imgproc.approxPolyDP(hull, ap, eps * peri, true)
            val pts = ap.toArray()
            if (pts.size == 4) {
                val q = pts.map { doubleArrayOf(it.x, it.y) }.toTypedArray()
                return if (isConvex(q)) q else null
            }
            if (pts.size < 4) return null
        }
        return null
    }

    // ------------------------------------------------------------ Otsu (OpenCV ile aynı formül)
    private fun otsu(hist: LongArray, n: Long): Double {
        var mu = 0.0
        for (i in 0 until 256) mu += i * hist[i].toDouble()
        mu /= n
        var mu1 = 0.0; var q1 = 0.0; var maxSigma = 0.0; var maxVal = 0.0
        val eps = 1.1920929e-7
        for (i in 0 until 256) {
            val pi = hist[i].toDouble() / n
            mu1 *= q1
            q1 += pi
            val q2 = 1.0 - q1
            if (min(q1, q2) < eps || max(q1, q2) > 1.0 - eps) continue
            mu1 = (mu1 + i * pi) / q1
            val mu2 = (mu - q1 * mu1) / q2
            val sigma = q1 * q2 * (mu1 - mu2) * (mu1 - mu2)
            if (sigma > maxSigma) { maxSigma = sigma; maxVal = i.toDouble() }
        }
        return maxVal
    }

    // ------------------------------------------------------------ aday dörtgenler
    private fun brightCandidates(p: Prep): List<Pair<Array<DoubleArray>, Int>> {
        val v = Mat()
        Imgproc.GaussianBlur(p.vSmall, v, Size(5.0, 5.0), 0.0)
        var sub = bytesOf(v).map { it.toInt() and 0xff }.toIntArray()
        val thrs = ArrayList<Double>()
        for (it in 0 until 5) {
            if (sub.size < 500) break
            val hist = LongArray(256)
            for (x in sub) hist[x]++
            val t = max(otsu(hist, sub.size.toLong()), 60.0)
            if (thrs.isNotEmpty() && t - thrs.last() < 6) break
            thrs.add(t)
            sub = sub.filter { x -> x > t }.toIntArray()
        }
        val found = ArrayList<Pair<Double, Array<DoubleArray>>>()
        for (t in thrs) found.addAll(quadsAt(p, t))
        return found.sortedByDescending { it.first }.map { it.second to 0 }
    }

    private fun quadsAt(p: Prep, thr: Double): List<Pair<Double, Array<DoubleArray>>> {
        val mask = paperMask(p.small, thr)
        val contours = ArrayList<MatOfPoint>()
        Imgproc.findContours(mask, contours, Mat(), Imgproc.RETR_EXTERNAL, Imgproc.CHAIN_APPROX_NONE)
        val mh = mask.rows(); val mw = mask.cols()
        val found = ArrayList<Pair<Double, Array<DoubleArray>>>()
        for (cnt in contours) {
            val area = Imgproc.contourArea(cnt)
            if (area < MIN_AREA_FRAC * mh * mw) continue
            val idx = MatOfInt()
            Imgproc.convexHull(cnt, idx)
            val all = cnt.toArray()
            val hullArea = Imgproc.contourArea(MatOfPoint(*idx.toArray().map { all[it] }.toTypedArray()))
            if (hullArea <= 0 || area / hullArea < SOLIDITY_MIN) continue
            val r = Imgproc.boundingRect(cnt)
            if (r.x <= 1 || r.y <= 1 || r.x + r.width >= mw - 1 || r.y + r.height >= mh - 1) continue
            val quad = roughQuad(cnt) ?: continue
            val pad = 12
            val x0 = max(0, (r.x / p.s).toInt() - pad); val y0 = max(0, (r.y / p.s).toInt() - pad)
            val x1 = min(p.w, ((r.x + r.width) / p.s).toInt() + pad); val y1 = min(p.h, ((r.y + r.height) / p.s).toInt() + pad)
            val roi = paperMask(p.img.submat(Rect(x0, y0, x1 - x0, y1 - y0)), thr)
            val cs = ArrayList<MatOfPoint>()
            Imgproc.findContours(roi, cs, Mat(), Imgproc.RETR_EXTERNAL, Imgproc.CHAIN_APPROX_NONE)
            if (cs.isEmpty()) continue
            val big = cs.maxByOrNull { Imgproc.contourArea(it) }!!.toArray()
                .map { doubleArrayOf(it.x + x0, it.y + y0) }.toTypedArray()
            val q = quad.map { doubleArrayOf(it[0] / p.s, it[1] / p.s) }.toTypedArray()
            val corners = refine(big, q, p.gray) ?: continue
            found.add(area to corners)
        }
        return found
    }

    private fun fitSide(pts: List<DoubleArray>, a: DoubleArray, b: DoubleArray, tol0: Double): Pair<DoubleArray, DoubleArray>? {
        val l = norm(sub(b, a))
        val d = doubleArrayOf((b[0] - a[0]) / l, (b[1] - a[1]) / l)
        var p0 = a; var n = doubleArrayOf(-d[1], d[0]); var tol = tol0
        var line: Pair<DoubleArray, DoubleArray>? = null
        for (pass in 0 until 2) {
            val sel = pts.filter { abs(dot(sub(it, p0), n)) < tol }
            if (sel.size < 6) return null
            line = fitLine(sel)
            p0 = line.first; n = doubleArrayOf(-line.second[1], line.second[0]); tol = max(1.2, 0.6 * tol0)
        }
        return line
    }

    private fun markCandidates(p: Prep, check: ((Array<DoubleArray>) -> Boolean)?): List<Pair<Array<DoubleArray>, Int>> {
        val s = p.s
        val mm = markMask(p.small, p.refV)
        val mh = mm.rows(); val mw = mm.cols()
        val lab = Mat(); val stats = Mat(); val cents = Mat()
        val nLab = Imgproc.connectedComponentsWithStats(mm, lab, stats, cents)
        val minArea = MIN_AREA_FRAC * mh * mw
        val st = IntArray(nLab * 5)
        stats.get(0, 0, st)
        val ce = DoubleArray(nLab * 2)
        cents.get(0, 0, ce)
        fun stat(i: Int, k: Int) = st[i * 5 + k]   // x, y, w, h, alan
        val blobsAll = (1 until nLab).filter { i ->
            val a = stat(i, 4)
            val x = stat(i, 0); val y = stat(i, 1); val bw = stat(i, 2); val bh = stat(i, 3)
            a >= 6 && a <= 0.03 * mh * mw && x > 1 && y > 1 && x + bw < mw - 1 && y + bh < mh - 1
        }
        val blobs = blobsAll.sortedByDescending { stat(it, 4) }.take(MARK_MAX)
        if (blobs.size < 4) return emptyList()
        val labs = IntArray(mh * mw)
        lab.get(0, 0, labs)
        val vs = bytesOf(p.vSmall)
        val mmB = bytesOf(mm)
        val pts = HashMap<Int, Array<DoubleArray>>()
        val medV = HashMap<Int, Double>()
        for (i in blobs) {
            val x = stat(i, 0); val y = stat(i, 1); val bw = stat(i, 2); val bh = stat(i, 3)
            val list = ArrayList<DoubleArray>()
            val hist = LongArray(256)
            for (yy in y until y + bh) for (xx in x until x + bw) {
                if (labs[yy * mw + xx] == i) {
                    list.add(doubleArrayOf(xx.toDouble(), yy.toDouble()))
                    hist[vs[yy * mw + xx].toInt() and 0xff]++
                }
            }
            pts[i] = list.toTypedArray()
            medV[i] = medianU8(hist, list.size.toLong())
        }
        val out = ArrayList<Pair<Double, Array<DoubleArray>>>()
        val nB = blobs.size
        for (a in 0 until nB) for (b in a + 1 until nB) for (c in b + 1 until nB) for (d in c + 1 until nB) {
            var combo = listOf(blobs[a], blobs[b], blobs[c], blobs[d])
            val mx = combo.sumOf { ce[2 * it] } / 4; val my = combo.sumOf { ce[2 * it + 1] } / 4
            combo = combo.sortedBy { atan2(ce[2 * it + 1] - my, ce[2 * it] - mx) }
            val rough = combo.map { i ->
                val ps = pts[i]!!
                var best = ps[0]; var bd = -1.0
                for (q in ps) { val dd = (q[0] - mx) * (q[0] - mx) + (q[1] - my) * (q[1] - my); if (dd > bd) { bd = dd; best = q } }
                best
            }.toTypedArray()
            if (!isConvex(rough)) continue
            val sides = DoubleArray(4) { norm(sub(rough[it], rough[(it + 3) % 4])) }
            val quadArea = polyArea(rough)
            if (sides.min() < 12 || quadArea < minArea) continue
            if (combo.maxOf { stat(it, 4) } > 0.2 * quadArea) continue
            // dörtgenin içi açık renkli (kâğıt) olmalı
            val x0s = max(0, rough.minOf { it[0] }.toInt()); val y0s = max(0, rough.minOf { it[1] }.toInt())
            val x1s = min(mw, rough.maxOf { it[0] }.toInt() + 1); val y1s = min(mh, rough.maxOf { it[1] }.toInt() + 1)
            if (x1s <= x0s || y1s <= y0s) continue
            val win = Mat.zeros(y1s - y0s, x1s - x0s, CvType.CV_8U)
            Imgproc.fillConvexPoly(win, MatOfPoint(*rough.map { Point((it[0] - x0s).toInt().toDouble(), (it[1] - y0s).toInt().toDouble()) }.toTypedArray()), Scalar(255.0))
            val wb = bytesOf(win)
            var insN = 0; var markN = 0; var paperSum = 0.0; var paperN = 0
            for (yy in y0s until y1s) for (xx in x0s until x1s) {
                if (wb[(yy - y0s) * (x1s - x0s) + (xx - x0s)].toInt() == 0) continue
                insN++
                if (mmB[yy * mw + xx].toInt() != 0) markN++
                else { paperSum += vs[yy * mw + xx].toInt() and 0xff; paperN++ }
            }
            if (insN == 0 || markN.toDouble() / insN > 0.5) continue
            val medMarks = median(combo.map { medV[it]!! }.toDoubleArray())
            if (paperN == 0 || paperSum / paperN < medMarks + 40) continue
            val q = rough.map { doubleArrayOf(it[0] / s, it[1] / s) }.toTypedArray()
            if (check != null && !check(q)) continue
            val loX = q.minOf { it[0] } - 12; val loY = q.minOf { it[1] } - 12
            val hiX = q.maxOf { it[0] } + 12; val hiY = q.maxOf { it[1] } + 12
            val allPts = p.markPoints().filter { it[0] >= loX && it[0] <= hiX && it[1] >= loY && it[1] <= hiY }
            if (allPts.size < 24) continue
            val lines = ArrayList<Pair<DoubleArray, DoubleArray>>()
            for (k in 0 until 4) {
                val qa = q[k]; val qb = q[(k + 1) % 4]
                val line = fitSide(allPts, qa, qb, max(2.0, 0.012 * norm(sub(qb, qa)))) ?: break
                lines.add(line)
            }
            if (lines.size < 4) continue
            val ccx = q.sumOf { it[0] } / 4; val ccy = q.sumOf { it[1] } / 4
            val ends = DoubleArray(12) { if (it < 6) 0.02 + 0.08 * it / 5 else 0.90 + 0.08 * (it - 6) / 5 }
            for (k in 0 until 4) {
                val (lp, ld) = lines[k]
                var nrm = doubleArrayOf(-ld[1], ld[0])
                if ((lp[0] - ccx) * nrm[0] + (lp[1] - ccy) * nrm[1] < 0) nrm = doubleArrayOf(-nrm[0], -nrm[1])
                val off = edgeOffset(p.gray, lp, ld, nrm, q[k], q[(k + 1) % 4], ends, -1, 3.0) ?: 0.5
                lines[k] = doubleArrayOf(lp[0] + off * nrm[0], lp[1] + off * nrm[1]) to ld
            }
            val corners = ArrayList<DoubleArray>()
            for (k in 0 until 4) {
                val pt = intersect(lines[(k + 3) % 4], lines[k]) ?: break
                if (norm(sub(pt, q[k])) > 0.1 * sides.min() / s + 4) break
                corners.add(pt)
            }
            if (corners.size == 4) out.add(quadArea to corners.toTypedArray())
        }
        return out.map { it.second to 1 }
    }

    private fun dedupe(c: List<Pair<Array<DoubleArray>, Int>>): List<Pair<Array<DoubleArray>, Int>> {
        val found = ArrayList<Pair<Array<DoubleArray>, Int>>()
        for (cand in c) {
            val dup = found.any { f -> (0 until 4).all { i -> abs(cand.first[i][0] - f.first[i][0]) <= 3 && abs(cand.first[i][1] - f.first[i][1]) <= 3 } }
            if (!dup) found.add(cand)
        }
        return found
    }

    // ------------------------------------------------------------ işaretli köşe
    fun cornerInk(img: Mat, corners: Array<DoubleArray>, qidx: IntArray): DoubleArray {
        val k = INK_PX_PER_MM
        val w = (A4_W * 1000 * k).roundToInt(); val h = (A4_H * 1000 * k).roundToInt()
        val src = MatOfPoint2f(*corners.map { Point(it[0].toFloat().toDouble(), it[1].toFloat().toDouble()) }.toTypedArray())
        val dst = MatOfPoint2f(*qidx.map { j ->
            Point(((Q[j][0] + A4_W / 2) * 1000 * k).toFloat().toDouble(), ((A4_H / 2 - Q[j][1]) * 1000 * k).toFloat().toDouble())
        }.toTypedArray())
        val m = Imgproc.getPerspectiveTransform(src, dst)
        val flat = Mat()
        Imgproc.warpPerspective(img, flat, m, Size(w.toDouble(), h.toDouble()), Imgproc.INTER_LINEAR)
        val hsv = Mat()
        Imgproc.cvtColor(flat, hsv, Imgproc.COLOR_BGR2HSV)
        val px = bytesOf(hsv)
        fun sAt(y: Int, x: Int) = px[3 * (y * w + x) + 1].toInt() and 0xff
        fun vAt(y: Int, x: Int) = px[3 * (y * w + x) + 2].toInt() and 0xff
        val hv = LongArray(256); val hs = LongArray(256); var cnt = 0L
        for (y in h / 4 until 3 * h / 4) for (x in w / 4 until 3 * w / 4) { hv[vAt(y, x)]++; hs[sAt(y, x)]++; cnt++ }
        val vref = medianU8(hv, cnt); val sref = medianU8(hs, cnt)
        fun ink(y: Int, x: Int) = vAt(y, x) < 0.7 * vref || sAt(y, x) > sref + 60
        val p = (INK_PATCH_MM * k).toInt(); val a = (INK_INSET_MM * k).toInt()
        fun patch(y0: Int, x0: Int): Double {
            var n = 0
            for (y in y0 until y0 + p) for (x in x0 until x0 + p) if (ink(y, x)) n++
            return n.toDouble() / (p * p)
        }
        // Q sırası: 0 sol alt, 1 sağ alt, 2 sağ üst, 3 sol üst (açılmış görüntüde üst = +Y)
        return doubleArrayOf(patch(h - a - p, a), patch(h - a - p, w - a - p), patch(a, w - a - p), patch(a, a))
    }

    fun specialCorner(f: DoubleArray): Int? {
        var best: Int? = null; var bestGap = 0.0
        for (j in 0 until 4) {
            val others = (0 until 4).filter { it != j }.map { f[it] }.toDoubleArray()
            val gap = abs(f[j] - median(others))
            if (gap > bestGap && others.max() - others.min() <= 0.6 * gap) { best = j; bestGap = gap }
        }
        return if (bestGap >= INK_MIN_GAP) best else null
    }

    // ------------------------------------------------------------ 3B konum
    private fun similarity(src: Array<DoubleArray>, dst: Array<DoubleArray>): DoubleArray {
        val msx = src.sumOf { it[0] } / src.size; val msy = src.sumOf { it[1] } / src.size
        val mdx = dst.sumOf { it[0] } / dst.size; val mdy = dst.sumOf { it[1] } / dst.size
        var a = 0.0; var b = 0.0; var ss = 0.0
        for (i in src.indices) {
            val ax = src[i][0] - msx; val ay = src[i][1] - msy
            val bx = dst[i][0] - mdx; val by = dst[i][1] - mdy
            a += ax * bx + ay * by
            b += ax * by - ay * bx
            ss += ax * ax + ay * ay
        }
        val th = atan2(b, a)
        val s = hypot(a, b) / ss
        val c = cos(th); val sn = sin(th)
        val tx = mdx - s * (c * msx - sn * msy); val ty = mdy - s * (sn * msx + c * msy)
        var err = 0.0
        for (i in src.indices) {
            val x = s * (c * src[i][0] - sn * src[i][1]) + tx - dst[i][0]
            val y = s * (sn * src[i][0] + c * src[i][1]) + ty - dst[i][1]
            err += x * x + y * y
        }
        return doubleArrayOf(s, th, tx, ty, sqrt(err / src.size))
    }

    fun solve(corners: Array<DoubleArray>, intr: Intr, pose: Pose, img: Mat?, maxRms: Double = MAX_RMS): Det? {
        val (r, c) = cameraRaw(pose)
        val d = corners.map { pt ->
            val lx = (pt[0] - intr.cx) / intr.fx; val ly = -(pt[1] - intr.cy) / intr.fy; val lz = -1.0
            doubleArrayOf(r[0][0] * lx + r[0][1] * ly + r[0][2] * lz,
                r[1][0] * lx + r[1][1] * ly + r[1][2] * lz,
                r[2][0] * lx + r[2][1] * ly + r[2][2] * lz)
        }
        if (d.any { it[2] > -1e-3 }) return null
        val xy = d.map { v -> val k = -1.0 / v[2]; doubleArrayOf(c[0] + v[0] * k, c[1] + v[1] * k) }
        var area = 0.0
        for (i in 0 until 4) { val p = xy[i]; val q = xy[(i + 1) % 4]; area += p[0] * q[1] - q[0] * p[1] }
        val order = if (area < 0) intArrayOf(3, 2, 1, 0) else intArrayOf(0, 1, 2, 3)
        val dst = Array(4) { xy[order[it]] }
        var best: DoubleArray? = null; var bestK = 0; var bestErr = 0.0
        for (k in 0 until 2) {
            val src = Array(4) { Q[(it + k) % 4] }
            val sim = similarity(src, dst)
            if (sim[0] <= 0) continue
            val err = sim[4] / sim[0]
            if (best == null || err < bestErr) { best = sim; bestK = k; bestErr = err }
        }
        val b = best ?: return null
        if (bestErr > maxRms) return null
        val depth = 1.0 / b[0]
        if (depth <= 0.05 || depth >= 5.0) return null
        val cx = c[0] + (b[2] - c[0]) * depth; val cy = c[1] + (b[3] - c[1]) * depth
        val center = doubleArrayOf(cx, cy, c[2] - depth)
        val horiz = hypot(cx - c[0], cy - c[1])
        val dist = sqrt((cx - c[0]) * (cx - c[0]) + (cy - c[1]) * (cy - c[1]) + depth * depth)
        val elev = Math.toDegrees(atan2(depth, horiz))
        val px = (0 until 4).maxOf { norm(sub(corners[it], corners[(it + 3) % 4])) }
        var yaw = b[1]; var yawAlt = b[1] + PI; var sure = false; var ink: DoubleArray? = null
        if (img != null) {
            val qidxImg = IntArray(4)
            for (i in 0 until 4) qidxImg[order[i]] = (i + bestK) % 4
            val f = try { cornerInk(img, corners, qidxImg) } catch (e: Exception) { null }
            if (f != null) {
                ink = f
                val j = specialCorner(f)
                if (j != null) {
                    sure = true
                    if (j !in TOP_CORNERS) { yaw = b[1] + PI; yawAlt = b[1] }
                }
            }
        }
        return Det(center, yaw, yawAlt, sure, dist, elev, bestErr, px, corners, 0, ink)
    }

    /** Görüntü (BGR, intr ile aynı boyutta) -> bulunan kâğıtlar, en büyüğü önce. */
    fun detect(img: Mat, intr: Intr, pose: Pose): List<Det> {
        val p = Prep(img)
        val out = ArrayList<Det>()
        val roughOk: (Array<DoubleArray>) -> Boolean = { q -> solve(q, intr, pose, null, 0.03) != null }
        for (source in 0 until 2) {
            val cands = if (source == 0) brightCandidates(p) else markCandidates(p, roughOk)
            for ((corners, kind) in dedupe(cands)) {
                solve(corners, intr, pose, null)?.let { out.add(it.withKind(kind)) }
            }
            if (out.isNotEmpty()) break
        }
        out.sortWith(compareBy<Det>({ it.kind }, { it.rms }))
        val kept = ArrayList<Det>()
        for (r in out) {
            if (kept.all { k ->
                    val dx = r.center[0] - k.center[0]; val dy = r.center[1] - k.center[1]; val dz = r.center[2] - k.center[2]
                    sqrt(dx * dx + dy * dy + dz * dz) > 0.1
                }) kept.add(r)
        }
        val res = kept.mapNotNull { r -> solve(r.corners, intr, pose, img)?.withKind(r.kind) }
        return res.sortedByDescending { it.px }
    }
}
