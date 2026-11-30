package com.kamerakopru.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.util.AttributeSet
import android.view.View

/**
 * Yeni kâğıt işaretleyicisi: Blender'da karşılığı olmayan, telefonun gördüğü kâğıdın çevresine
 * yeşil çerçeve. Köşeler her karede ARCore'dan ekrana izdüşürülür (GL iş parçacığından [update]),
 * çerçeve kâğıdın üstünde kalır. Yanındaki "Ekle" butonu MainActivity'de.
 */
class CandidateView(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {

    private val density = resources.displayMetrics.density
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 5f * density
        strokeJoin = Paint.Join.ROUND
        color = 0xFF2EE06A.toInt()
    }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = 0x332EE06A
    }
    private val path = Path()

    // GL iş parçacığından yazılır, arayüz iş parçacığında çizilir
    private val pts = FloatArray(8)
    @Volatile private var shown = false

    /** xy: 4 köşenin ekran pikselleri (x0, y0, x1, y1, ...). */
    fun update(xy: FloatArray) {
        synchronized(pts) { System.arraycopy(xy, 0, pts, 0, 8) }
        shown = true
        postInvalidateOnAnimation()
    }

    fun hide() {
        if (!shown) return
        shown = false
        postInvalidateOnAnimation()
    }

    override fun onDraw(canvas: Canvas) {
        if (!shown) return
        path.reset()
        synchronized(pts) {
            path.moveTo(pts[0], pts[1])
            for (i in 1 until 4) path.lineTo(pts[2 * i], pts[2 * i + 1])
        }
        path.close()
        canvas.drawPath(path, fill)
        canvas.drawPath(path, stroke)
    }
}
