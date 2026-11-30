package com.kamerakopru.app

import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Tabletin sabit tutulup tutulmadığını anlar (el titremesine dayanıklı).
 * - Konum [enterMove] m ve açı [enterDeg] derece içinde [holdMs] boyunca kalırsa: STILL
 * - Sabitken [exitMove] m ya da [exitDeg] dereceden fazla oynarsa: MOVING
 */
class StillDetector(
    private val enterMove: Float = 0.012f,
    private val enterDeg: Float = 0.8f,
    private val exitMove: Float = 0.02f,
    private val exitDeg: Float = 1.3f,
    private val holdMs: Long = 450,
) {
    enum class Event { NONE, STILL, MOVING }

    var isStill = false
        private set

    private val anchorT = FloatArray(3)
    private val anchorQ = FloatArray(4)
    private var anchorTimeMs = -1L

    fun reset() {
        isStill = false
        anchorTimeMs = -1L
    }

    /** t: konum (m), q: dönüş (x, y, z, w), nowMs: milisaniye. */
    fun update(t: FloatArray, q: FloatArray, nowMs: Long): Event {
        if (anchorTimeMs < 0) {
            setAnchor(t, q, nowMs)
            return Event.NONE
        }
        val move = dist(t)
        val deg = angleDeg(q)
        if (isStill) {
            if (move > exitMove || deg > exitDeg) {
                isStill = false
                setAnchor(t, q, nowMs)
                return Event.MOVING
            }
            return Event.NONE
        }
        if (move > enterMove || deg > enterDeg) {
            setAnchor(t, q, nowMs)
            return Event.NONE
        }
        if (nowMs - anchorTimeMs >= holdMs) {
            isStill = true
            return Event.STILL
        }
        return Event.NONE
    }

    private fun setAnchor(t: FloatArray, q: FloatArray, nowMs: Long) {
        t.copyInto(anchorT); q.copyInto(anchorQ); anchorTimeMs = nowMs
    }

    private fun dist(t: FloatArray): Float {
        val dx = t[0] - anchorT[0]; val dy = t[1] - anchorT[1]; val dz = t[2] - anchorT[2]
        return sqrt(dx * dx + dy * dy + dz * dz)
    }

    private fun angleDeg(q: FloatArray): Float {
        val d = abs(q[0] * anchorQ[0] + q[1] * anchorQ[1] + q[2] * anchorQ[2] + q[3] * anchorQ[3])
        return (2.0 * acos(min(1f, d).toDouble()) * 180.0 / Math.PI).toFloat()
    }
}
