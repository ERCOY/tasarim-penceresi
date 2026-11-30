package com.kamerakopru.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View
import kotlin.math.hypot

/**
 * Tablet eğikliği için referans: gerçek ufkun ekrandaki yeri (ince, yarı saydam çizgi) ve
 * ekranın iki kenarında ortada sabit kısa işaretler. Çizgi işaretlerle hizalanınca tablet
 * düz ve dik tutuluyordur; o zaman çizgi yeşile döner. Yazı yoktur; yalnızca tablet
 * ekranında görünür, Blender'a giden görüntüye girmez.
 */
class HorizonView(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {

    private val density = resources.displayMetrics.density
    private val linePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2f * density
    }
    private val tickPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 3f * density
        color = 0xB3FFFFFF.toInt()
    }

    // GL iş parçacığından yazılır, arayüz iş parçacığında çizilir
    @Volatile private var shown = false
    @Volatile private var px = 0f
    @Volatile private var py = 0f
    @Volatile private var dx = 1f
    @Volatile private var dy = 0f
    @Volatile private var level = false

    /** (x, y): ufuk üzerindeki bir nokta (piksel); (ux, uy): ufuk yönü. */
    fun update(x: Float, y: Float, ux: Float, uy: Float, level: Boolean) {
        val n = hypot(ux, uy)
        if (n < 1e-3f) { hide(); return }
        px = x; py = y; dx = ux / n; dy = uy / n
        this.level = level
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
        val w = width.toFloat(); val h = height.toFloat()
        val tick = 28f * density
        canvas.drawLine(0f, h / 2, tick, h / 2, tickPaint)
        canvas.drawLine(w - tick, h / 2, w, h / 2, tickPaint)

        linePaint.color = if (level) 0xE64CD964.toInt() else 0x99FFFFFF.toInt()
        val len = w + h   // ekranı her yönde aşacak kadar uzun
        canvas.drawLine(px - dx * len, py - dy * len, px + dx * len, py + dy * len, linePaint)
    }
}
