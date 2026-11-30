package com.kamerakopru.app

import android.opengl.GLES20
import android.opengl.GLES30
import android.opengl.GLUtils
import android.opengl.Matrix
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Blender'dan gelen objeleri kamera görüntüsünün üzerinde gösterir.
 * Gerçekçi (PBR) malzeme: temel renk/doku, pürüzlülük, metal, normal map, saydamlık, cam, ışık verme.
 * Işık: Blender'daki ışıklar + World'den gelen ortam ışığı ve yansıma; Blender'ın görünüm ayarı (AgX).
 * Gölge (objelerin birbirine düşürdüğü) yoktur; Blender render'ının birebir aynısı değildir.
 */
class MeshRenderer(private val store: SceneStore) {

    private var program = 0
    private var aPos = 0; private var aNrm = 0; private var aUv = 0
    private val u = HashMap<String, Int>()
    private var lMvp = -1; private var lModel = -1; private var lNormalMat = -1
    private var lColor = -1; private var lTexAlpha = -1; private var lRough = -1; private var lMetal = -1
    private var lSpec = -1; private var lAlpha = -1; private var lTrans = -1; private var lEmit = -1
    private var lMode = -1; private var lHas = -1; private var lUvm = -1; private var lChMask = -1
    private var lRm = -1; private var lNStr = -1
    private var lastInst: SceneStore.Instance? = null   // son matrisleri gönderilen örnek (bu karede)

    private val vp = FloatArray(16)
    private val mvp = FloatArray(16)
    private val invView = FloatArray(16)
    private val camPos = FloatArray(3)

    private var envTex = 0
    private var envUploaded = -1
    private var envLod = 0f
    private var envRot = FloatArray(9)
    private var envSh = FloatArray(27)

    fun createOnGlThread() {
        program = GLES20.glCreateProgram()
        GLES20.glAttachShader(program, compile(GLES20.GL_VERTEX_SHADER, VERTEX))
        GLES20.glAttachShader(program, compile(GLES20.GL_FRAGMENT_SHADER, FRAGMENT))
        GLES20.glLinkProgram(program)
        val ok = IntArray(1)
        GLES20.glGetProgramiv(program, GLES20.GL_LINK_STATUS, ok, 0)
        if (ok[0] == 0) throw RuntimeException("Shader bağlanamadı: " + GLES20.glGetProgramInfoLog(program))
        aPos = GLES20.glGetAttribLocation(program, "aPos")
        aNrm = GLES20.glGetAttribLocation(program, "aNrm")
        aUv = GLES20.glGetAttribLocation(program, "aUv")
        u.clear()
        GLES20.glUseProgram(program)
        // Her çizimde kullanılanların yeri bir kez bulunur (adla arama her alt parçada yapılmaz)
        lMvp = loc("uMvp"); lModel = loc("uModel"); lNormalMat = loc("uNormalMat")
        lColor = loc("uColor"); lTexAlpha = loc("uTexAlpha"); lRough = loc("uRough"); lMetal = loc("uMetal")
        lSpec = loc("uSpec"); lAlpha = loc("uAlpha"); lTrans = loc("uTrans"); lEmit = loc("uEmit")
        lMode = loc("uMode"); lHas = loc("uHas"); lUvm = loc("uUvm"); lChMask = loc("uChMask")
        lRm = loc("uRm"); lNStr = loc("uNStr")
        // Doku birimleri sabit
        val samplers = listOf("uTex", "uNTex", "uRTex", "uMTex", "uATex", "uETex", "uEnv")
        for ((i, s) in samplers.withIndex()) GLES20.glUniform1i(loc(s), i)
        // GL bağlamı yeniden oluştu: eski GPU kaynakları geçersiz, yeniden yüklenecek
        for (o in store.objects.values) for (s in o.subs) s.uploaded = false
        store.toRelease.clear()
        val t = IntArray(1)
        GLES20.glGenTextures(1, t, 0)
        envTex = t[0]
        envUploaded = -1
    }

    private fun loc(name: String): Int = u.getOrPut(name) { GLES20.glGetUniformLocation(program, name) }

    fun draw(view: FloatArray, proj: FloatArray) {
        releasePending()
        if (store.objects.isEmpty()) return
        uploadEnvIfNeeded()
        Matrix.multiplyMM(vp, 0, proj, 0, view, 0)
        Matrix.invertM(invView, 0, view, 0)
        camPos[0] = invView[12]; camPos[1] = invView[13]; camPos[2] = invView[14]

        GLES20.glClear(GLES20.GL_DEPTH_BUFFER_BIT)
        GLES20.glEnable(GLES20.GL_DEPTH_TEST)
        GLES20.glDepthMask(true)
        GLES20.glDisable(GLES20.GL_CULL_FACE)   // iki yüzlü: tek taraflı yüzeyler de görünsün
        GLES20.glDisable(GLES20.GL_BLEND)
        GLES20.glUseProgram(program)
        setFrameUniforms()

        // 1) Opak ve alfa kesmeli parçalar
        val blended = ArrayList<Pair<Float, Pair<SceneStore.Instance, SceneStore.SubMesh>>>()
        lastInst = null
        for (obj in store.objects.values) {
            for (s in obj.subs) if (!s.uploaded) upload(s)
            // Aynı şekil her örneğin matrisiyle yeniden çizilir (şekil GPU'da bir kez durur).
            // Malzeme ve tamponlar alt parça başına bir kez bağlanır, örnekler için yalnız matris değişir.
            for (s in obj.subs) {
                if (s.material.mode == SceneStore.MODE_BLEND) {
                    for (inst in obj.instances) {
                        val m = inst.model
                        val dx = m[12] - camPos[0]; val dy = m[13] - camPos[1]; val dz = m[14] - camPos[2]
                        blended.add((dx * dx + dy * dy + dz * dz) to (inst to s))
                    }
                    continue
                }
                if (obj.instances.isEmpty()) continue
                bindSub(s)
                for (inst in obj.instances) {
                    setObjectUniforms(inst)
                    GLES20.glDrawElements(GLES20.GL_TRIANGLES, s.indexCount, GLES20.GL_UNSIGNED_INT, 0)
                }
                unbindSub()
            }
        }
        // 2) Saydam parçalar: uzaktan yakına, derinlik yazmadan, önceden çarpılmış alfa ile
        if (blended.isNotEmpty()) {
            blended.sortByDescending { it.first }
            GLES20.glEnable(GLES20.GL_BLEND)
            GLES20.glBlendFunc(GLES20.GL_ONE, GLES20.GL_ONE_MINUS_SRC_ALPHA)
            GLES20.glDepthMask(false)
            for ((_, p) in blended) {
                setObjectUniforms(p.first)
                drawSub(p.second)
            }
            GLES20.glDepthMask(true)
            GLES20.glDisable(GLES20.GL_BLEND)
        }
        GLES20.glDisable(GLES20.GL_DEPTH_TEST)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)   // kamera arka planı 0. birimi kullanır
    }

    private fun setFrameUniforms() {
        GLES20.glUniform3fv(loc("uCamPos"), 1, camPos, 0)
        val L = store.lights
        GLES20.glUniform1i(loc("uLightCount"), L.count)
        if (L.count > 0) {
            GLES20.glUniform4fv(loc("uLPos"), SceneStore.MAX_LIGHTS, L.pos, 0)
            GLES20.glUniform4fv(loc("uLDir"), SceneStore.MAX_LIGHTS, L.dir, 0)
            GLES20.glUniform3fv(loc("uLCol"), SceneStore.MAX_LIGHTS, L.col, 0)
            GLES20.glUniform1fv(loc("uLInner"), SceneStore.MAX_LIGHTS, L.inner, 0)
        }
        GLES20.glUniform1f(loc("uExposure"), L.exposure)
        GLES20.glUniform1i(loc("uView"), L.view)
        GLES20.glUniform3fv(loc("uSH"), 9, envSh, 0)
        // Satır sıralı (ARCore -> Blender) -> GLSL sütun sıralı
        val r = envRot
        GLES20.glUniformMatrix3fv(loc("uEnvRot"), 1, false,
            floatArrayOf(r[0], r[3], r[6], r[1], r[4], r[7], r[2], r[5], r[8]), 0)
        GLES20.glUniform1f(loc("uEnvLod"), envLod)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE6)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, envTex)
    }

    /** Örneğin matrisleri; son gönderilenle aynı örnekse tekrar gönderilmez (uniform'lar programda kalır). */
    private fun setObjectUniforms(obj: SceneStore.Instance) {
        if (obj === lastInst) return
        lastInst = obj
        Matrix.multiplyMM(mvp, 0, vp, 0, obj.model, 0)
        GLES20.glUniformMatrix4fv(lMvp, 1, false, mvp, 0)
        GLES20.glUniformMatrix4fv(lModel, 1, false, obj.model, 0)
        GLES20.glUniformMatrix3fv(lNormalMat, 1, false, obj.normalMat, 0)
    }

    private val uvm = FloatArray(6 * 2 * 3)
    private val has = FloatArray(6)
    private val chMask = FloatArray(6 * 4)
    private val remap = FloatArray(6 * 2)

    private fun drawSub(s: SceneStore.SubMesh) {
        bindSub(s)
        GLES20.glDrawElements(GLES20.GL_TRIANGLES, s.indexCount, GLES20.GL_UNSIGNED_INT, 0)
        unbindSub()
    }

    /** Alt parçanın malzemesini, dokularını ve tamponlarını bağlar (çizim öncesi). */
    private fun bindSub(s: SceneStore.SubMesh) {
        val m = s.material
        GLES20.glUniform4fv(lColor, 1, s.color, 0)
        GLES20.glUniform1f(lTexAlpha, if (m.texAlpha) 1f else 0f)
        GLES20.glUniform1f(lRough, m.rough)
        GLES20.glUniform1f(lMetal, m.metal)
        GLES20.glUniform1f(lSpec, m.spec)
        GLES20.glUniform1f(lAlpha, m.alpha)
        GLES20.glUniform1f(lTrans, m.trans)
        GLES20.glUniform3fv(lEmit, 1, m.emit, 0)
        GLES20.glUniform1i(lMode, m.mode)

        // Doku yuvaları: 0 temel, 1 normal, 2 pürüzlülük, 3 metal, 4 saydamlık, 5 ışık verme
        java.util.Arrays.fill(has, 0f); java.util.Arrays.fill(chMask, 0f)
        putUv(0, m.uvm)
        if (s.tex != 0) {
            has[0] = 1f
            bindTex(0, s.tex)
        }
        var nStr = 1f
        for (t in m.maps) {
            if (t.tex == 0) continue
            val slot = t.kind + 1
            has[slot] = 1f
            putUv(slot, t.uvm)
            chMask[slot * 4 + t.channel.coerceIn(0, 3)] = 1f
            remap[slot * 2] = t.remapA; remap[slot * 2 + 1] = t.remapB
            if (t.kind == SceneStore.MAP_NORMAL) nStr = t.strength
            bindTex(slot, t.tex)
        }
        GLES20.glUniform1fv(lHas, 6, has, 0)
        GLES20.glUniform3fv(lUvm, 12, uvm, 0)
        GLES20.glUniform4fv(lChMask, 6, chMask, 0)
        GLES20.glUniform2fv(lRm, 6, remap, 0)
        GLES20.glUniform1f(lNStr, nStr)

        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboPos)
        GLES20.glEnableVertexAttribArray(aPos)
        GLES20.glVertexAttribPointer(aPos, 3, GLES20.GL_FLOAT, false, 0, 0)
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboNrm)
        GLES20.glEnableVertexAttribArray(aNrm)
        GLES20.glVertexAttribPointer(aNrm, 3, GLES20.GL_FLOAT, false, 0, 0)
        if (s.vboUv != 0 && aUv >= 0) {
            GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboUv)
            GLES20.glEnableVertexAttribArray(aUv)
            GLES20.glVertexAttribPointer(aUv, 2, GLES20.GL_FLOAT, false, 0, 0)
        } else if (aUv >= 0) {
            GLES20.glDisableVertexAttribArray(aUv)
            GLES20.glVertexAttrib2f(aUv, 0f, 0f)
        }
        GLES20.glBindBuffer(GLES20.GL_ELEMENT_ARRAY_BUFFER, s.ibo)
    }

    private fun unbindSub() {
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, 0)
        GLES20.glBindBuffer(GLES20.GL_ELEMENT_ARRAY_BUFFER, 0)
        GLES20.glDisableVertexAttribArray(aPos)
        GLES20.glDisableVertexAttribArray(aNrm)
        if (aUv >= 0) GLES20.glDisableVertexAttribArray(aUv)
    }

    private fun putUv(slot: Int, m: FloatArray) {
        System.arraycopy(m, 0, uvm, slot * 6, 6)
    }

    private fun bindTex(unit: Int, tex: Int) {
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0 + unit)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, tex)
    }

    private fun upload(s: SceneStore.SubMesh) {
        val ids = IntArray(4)
        GLES20.glGenBuffers(4, ids, 0)
        s.vboPos = ids[0]; s.vboNrm = ids[1]; s.vboUv = if (s.uvs != null) ids[2] else 0; s.ibo = ids[3]
        s.positions.rewind(); s.normals.rewind(); s.indices.rewind()
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboPos)
        GLES20.glBufferData(GLES20.GL_ARRAY_BUFFER, s.positions.capacity() * 4, s.positions, GLES20.GL_STATIC_DRAW)
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboNrm)
        GLES20.glBufferData(GLES20.GL_ARRAY_BUFFER, s.normals.capacity() * 4, s.normals, GLES20.GL_STATIC_DRAW)
        s.uvs?.let {
            it.rewind()
            GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, s.vboUv)
            GLES20.glBufferData(GLES20.GL_ARRAY_BUFFER, it.capacity() * 4, it, GLES20.GL_STATIC_DRAW)
        }
        if (s.uvs == null) GLES20.glDeleteBuffers(1, intArrayOf(ids[2]), 0)
        GLES20.glBindBuffer(GLES20.GL_ELEMENT_ARRAY_BUFFER, s.ibo)
        GLES20.glBufferData(GLES20.GL_ELEMENT_ARRAY_BUFFER, s.indices.capacity() * 4, s.indices, GLES20.GL_STATIC_DRAW)
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, 0)
        GLES20.glBindBuffer(GLES20.GL_ELEMENT_ARRAY_BUFFER, 0)

        s.tex = s.texture?.let { uploadBitmap(it) } ?: 0
        for (t in s.material.maps) t.tex = t.bitmap?.let { uploadBitmap(it) } ?: 0
        s.uploaded = true
    }

    private fun uploadBitmap(bmp: android.graphics.Bitmap): Int {
        val t = IntArray(1)
        GLES20.glGenTextures(1, t, 0)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, t[0])
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_REPEAT)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_REPEAT)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR_MIPMAP_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLUtils.texImage2D(GLES20.GL_TEXTURE_2D, 0, bmp, 0)
        GLES30.glGenerateMipmap(GLES20.GL_TEXTURE_2D)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, 0)
        return t[0]
    }

    /** Ortam panoramasını yarım-float dokuya yükler; pürüzlü yansımalar için mip seviyeleri CPU'da. */
    private fun uploadEnvIfNeeded() {
        val version = store.envVersion
        if (version == envUploaded) return
        envUploaded = version
        val env = store.env
        var w: Int; var h: Int; var data: FloatArray
        if (env == null) {
            w = 1; h = 1; data = floatArrayOf(DEFAULT_SKY, DEFAULT_SKY, DEFAULT_SKY)
            envSh = FloatArray(27).also { val k = (Math.PI * DEFAULT_SKY / 0.282095).toFloat(); it[0] = k; it[1] = k; it[2] = k }
            envRot = SceneStore.DEFAULT_ROT.copyOf()
        } else {
            w = env.w; h = env.h; data = env.data
            envSh = env.sh.copyOf(); envRot = env.rot.copyOf()
        }
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, envTex)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_REPEAT)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR_MIPMAP_LINEAR)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glPixelStorei(GLES20.GL_UNPACK_ALIGNMENT, 2)
        var level = 0
        while (true) {
            val buf = ByteBuffer.allocateDirect(w * h * 3 * 2).order(ByteOrder.nativeOrder())
            val sb = buf.asShortBuffer()
            for (v in data) sb.put(SceneStore.toHalf(v))
            GLES30.glTexImage2D(GLES20.GL_TEXTURE_2D, level, GLES30.GL_RGB16F, w, h, 0,
                GLES20.GL_RGB, GLES30.GL_HALF_FLOAT, buf)
            if (w == 1 && h == 1) break
            val nw = maxOf(1, w / 2); val nh = maxOf(1, h / 2)
            data = downsample(data, w, h, nw, nh)
            w = nw; h = nh; level++
        }
        GLES20.glPixelStorei(GLES20.GL_UNPACK_ALIGNMENT, 4)
        GLES30.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES30.GL_TEXTURE_MAX_LEVEL, level)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, 0)
        envLod = level.toFloat()
    }

    private fun downsample(src: FloatArray, w: Int, h: Int, nw: Int, nh: Int): FloatArray {
        val out = FloatArray(nw * nh * 3)
        val fx = w / nw; val fy = h / nh
        for (y in 0 until nh) for (x in 0 until nw) for (c in 0 until 3) {
            var sum = 0f
            for (j in 0 until fy) for (i in 0 until fx) sum += src[((y * fy + j) * w + (x * fx + i)) * 3 + c]
            out[(y * nw + x) * 3 + c] = sum / (fx * fy)
        }
        return out
    }

    private fun releasePending() {
        while (true) {
            val s = store.toRelease.poll() ?: break
            if (!s.uploaded) continue
            GLES20.glDeleteBuffers(3, intArrayOf(s.vboPos, s.vboNrm, s.ibo), 0)
            if (s.vboUv != 0) GLES20.glDeleteBuffers(1, intArrayOf(s.vboUv), 0)
            if (s.tex != 0) GLES20.glDeleteTextures(1, intArrayOf(s.tex), 0)
            for (t in s.material.maps) if (t.tex != 0) { GLES20.glDeleteTextures(1, intArrayOf(t.tex), 0); t.tex = 0 }
            s.uploaded = false
        }
    }

    private fun compile(type: Int, src: String): Int {
        val sh = GLES20.glCreateShader(type)
        GLES20.glShaderSource(sh, src)
        GLES20.glCompileShader(sh)
        val ok = IntArray(1)
        GLES20.glGetShaderiv(sh, GLES20.GL_COMPILE_STATUS, ok, 0)
        if (ok[0] == 0) throw RuntimeException("Shader derlenemedi: " + GLES20.glGetShaderInfoLog(sh))
        return sh
    }

    companion object {
        /** Ortam bilgisi gelmeden önceki düzgün gri gökyüzü ışıması. */
        private const val DEFAULT_SKY = 0.25f

        private val VERTEX = """#version 300 es
            uniform mat4 uMvp;
            uniform mat4 uModel;
            uniform mat3 uNormalMat;
            in vec3 aPos;
            in vec3 aNrm;
            in vec2 aUv;
            out vec3 vNrm;
            out vec2 vUv;
            out vec3 vWorld;
            void main() {
                gl_Position = uMvp * vec4(aPos, 1.0);
                vWorld = (uModel * vec4(aPos, 1.0)).xyz;
                vNrm = uNormalMat * aNrm;
                vUv = aUv;
            }
        """.trimIndent()

        // Blender renkleri doğrusal (linear). Dokular sRGB'den doğrusala çevrilir; sonuç Blender'ın
        // görünüm ayarına göre (AgX/Filmic ya da Standard) ekrana çıkarılır.
        private val FRAGMENT = """#version 300 es
            precision highp float;
            uniform vec4 uColor;
            uniform float uTexAlpha;
            uniform float uRough, uMetal, uSpec, uAlpha, uTrans, uNStr;
            uniform vec3 uEmit;
            uniform int uMode;
            uniform sampler2D uTex, uNTex, uRTex, uMTex, uATex, uETex, uEnv;
            uniform float uHas[6];
            uniform vec3 uUvm[12];
            uniform vec4 uChMask[6];
            uniform vec2 uRm[6];
            uniform vec3 uCamPos;
            uniform vec3 uSH[9];
            uniform mat3 uEnvRot;
            uniform float uEnvLod;
            uniform int uLightCount;
            uniform vec4 uLPos[8];
            uniform vec4 uLDir[8];
            uniform vec3 uLCol[8];
            uniform float uLInner[8];
            uniform float uExposure;
            uniform int uView;
            in vec3 vNrm;
            in vec2 vUv;
            in vec3 vWorld;
            out vec4 fragColor;
            const float PI = 3.14159265;

            vec2 xf(int i, vec2 uv) {
                vec3 p = vec3(uv, 1.0);
                return vec2(dot(uUvm[2 * i], p), dot(uUvm[2 * i + 1], p));
            }
            vec4 samp(sampler2D s, vec2 uv) { return texture(s, vec2(uv.x, 1.0 - uv.y)); }
            float scalarMap(sampler2D s, int i, float def) {
                if (uHas[i] < 0.5) return def;
                float x = dot(samp(s, xf(i, vUv)), uChMask[i]);
                return clamp(uRm[i].x + uRm[i].y * x, 0.0, 1.0);
            }
            vec3 shIrr(vec3 n) {
                float x = n.x, y = n.y, z = n.z;
                return uSH[0] * 0.282095
                    + uSH[1] * (0.488603 * y) + uSH[2] * (0.488603 * z) + uSH[3] * (0.488603 * x)
                    + uSH[4] * (1.092548 * x * y) + uSH[5] * (1.092548 * y * z)
                    + uSH[6] * (0.315392 * (3.0 * z * z - 1.0)) + uSH[7] * (1.092548 * x * z)
                    + uSH[8] * (0.546274 * (x * x - y * y));
            }
            vec2 equirect(vec3 d) {
                vec3 b = normalize(uEnvRot * d);
                return vec2(atan(b.y, b.x) / (2.0 * PI) + 0.5, asin(clamp(b.z, -1.0, 1.0)) / PI + 0.5);
            }
            float dGGX(float NoH, float a) {
                float a2 = a * a;
                float d = NoH * NoH * (a2 - 1.0) + 1.0;
                return a2 / (PI * d * d);
            }
            float vSmith(float NoV, float NoL, float a) {
                float a2 = a * a;
                float gv = NoL * sqrt(NoV * NoV * (1.0 - a2) + a2);
                float gl = NoV * sqrt(NoL * NoL * (1.0 - a2) + a2);
                return 0.5 / max(gv + gl, 1e-5);
            }
            vec3 fSchlick(float c, vec3 f0) { return f0 + (1.0 - f0) * pow(1.0 - c, 5.0); }
            vec3 envBRDF(vec3 f0, float r, float NoV) {
                const vec4 c0 = vec4(-1.0, -0.0275, -0.572, 0.022);
                const vec4 c1 = vec4(1.0, 0.0425, 1.04, -0.04);
                vec4 q = r * c0 + c1;
                float a004 = min(q.x * q.x, exp2(-9.28 * NoV)) * q.x + q.y;
                vec2 AB = vec2(-1.04, 1.04) * a004 + q.zw;
                return f0 * AB.x + AB.y;
            }
            vec3 agxContrast(vec3 x) {
                vec3 x2 = x * x;
                vec3 x4 = x2 * x2;
                return 15.5 * x4 * x2 - 40.14 * x4 * x + 31.96 * x4 - 6.868 * x2 * x + 0.4298 * x2 + 0.1191 * x - 0.00232;
            }
            vec3 display(vec3 c) {
                c *= uExposure;
                if (uView == 0) return pow(clamp(c, 0.0, 1.0), vec3(1.0 / 2.2));
                const mat3 m = mat3(0.842479062253094, 0.0423282422610123, 0.0423756549057051,
                                    0.0784335999999992, 0.878468636469772, 0.0784336,
                                    0.0792237451477643, 0.0791661274605434, 0.879142973793104);
                const mat3 mi = mat3(1.19687900512017, -0.0528968517574562, -0.0529716355144438,
                                     -0.0980208811401368, 1.15190312990417, -0.0980434501171241,
                                     -0.0990297440797205, -0.0989611768448433, 1.15107367264116);
                const float minEv = -12.47393;
                const float maxEv = 4.026069;
                c = m * max(c, vec3(1e-10));
                c = clamp(log2(c), minEv, maxEv);
                c = (c - minEv) / (maxEv - minEv);
                c = agxContrast(c);
                return clamp(mi * c, 0.0, 1.0);
            }

            void main() {
                vec4 base = uColor;
                if (uHas[0] > 0.5) {
                    vec4 t = samp(uTex, xf(0, vUv));
                    if (t.a > 0.0) t.rgb /= t.a;   // Android dokuları alfa ile önceden çarpılmış gelir
                    base.rgb *= pow(t.rgb, vec3(2.2));
                    if (uTexAlpha > 0.5) base.a *= t.a;
                }
                float alpha = base.a * uAlpha * scalarMap(uATex, 4, 1.0);
                if (uMode == 1) {
                    if (alpha < 0.5) discard;
                    alpha = 1.0;
                }
                float rough = scalarMap(uRTex, 2, uRough);
                float metal = scalarMap(uMTex, 3, uMetal);

                vec3 V = normalize(uCamPos - vWorld);
                vec3 N = normalize(vNrm);
                if (dot(N, V) < 0.0) N = -N;   // iki yüzlü
                if (uHas[1] > 0.5) {
                    vec2 uvN = xf(1, vUv);
                    vec3 tn = samp(uNTex, uvN).xyz * 2.0 - 1.0;
                    tn.xy *= uNStr;
                    vec3 dp1 = dFdx(vWorld), dp2 = dFdy(vWorld);
                    vec2 du1 = dFdx(uvN), du2 = dFdy(uvN);
                    vec3 dp2p = cross(dp2, N), dp1p = cross(N, dp1);
                    vec3 T = dp2p * du1.x + dp1p * du2.x;
                    vec3 B = dp2p * du1.y + dp1p * du2.y;
                    float mx = max(dot(T, T), dot(B, B));
                    if (mx > 1e-20) {
                        float inv = inversesqrt(mx);
                        N = normalize(mat3(T * inv, B * inv, N) * tn);
                    }
                }

                float a = max(rough * rough, 0.002);
                float NoV = clamp(dot(N, V), 1e-4, 1.0);
                vec3 f0 = mix(vec3(0.08 * uSpec), base.rgb, metal);
                vec3 diffC = base.rgb * (1.0 - metal) * (1.0 - uTrans);
                vec3 Ld = vec3(0.0), Ls = vec3(0.0);
                for (int i = 0; i < 8; i++) {
                    if (i >= uLightCount) break;
                    vec3 E = uLCol[i];
                    int k = int(uLPos[i].w + 0.5);
                    vec3 L;
                    if (k == 0) {
                        L = normalize(uLDir[i].xyz);
                    } else {
                        vec3 dv = uLPos[i].xyz - vWorld;
                        float d2 = max(dot(dv, dv), 1e-4);
                        L = dv * inversesqrt(d2);
                        E /= d2;
                        vec3 sd = normalize(uLDir[i].xyz);
                        if (k == 1) {
                            float co = uLDir[i].w;
                            if (co > -1.5) E *= smoothstep(co, max(uLInner[i], co + 1e-4), dot(-L, sd));
                        } else {
                            E *= max(dot(-L, sd), 0.0);
                        }
                    }
                    float NoL = dot(N, L);
                    if (NoL <= 0.0) continue;
                    vec3 H = normalize(V + L);
                    vec3 F = fSchlick(max(dot(V, H), 0.0), f0);
                    Ld += diffC / PI * (1.0 - F) * E * NoL;
                    Ls += dGGX(max(dot(N, H), 0.0), a) * vSmith(NoV, NoL, a) * F * E * NoL;
                }
                Ld += diffC / PI * max(shIrr(uEnvRot * N), vec3(0.0));
                vec3 R = reflect(-V, N);
                Ls += textureLod(uEnv, equirect(R), rough * uEnvLod).rgb * envBRDF(f0, rough, NoV);
                vec3 em = uEmit;
                if (uHas[5] > 0.5) em *= pow(samp(uETex, xf(5, vUv)).rgb, vec3(2.2));

                if (uMode == 2) {
                    float cov = clamp(alpha * mix(1.0, 0.1, uTrans), 0.0, 1.0);
                    vec3 c = display(Ld + Ls + em) * cov + display(Ls) * (1.0 - cov);
                    fragColor = vec4(c, cov);
                } else {
                    fragColor = vec4(display(Ld + Ls + em), 1.0);
                }
            }
        """.trimIndent()
    }
}
