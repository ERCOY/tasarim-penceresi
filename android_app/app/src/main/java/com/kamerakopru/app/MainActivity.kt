package com.kamerakopru.app

import android.Manifest
import android.app.Activity
import android.app.ActivityManager
import android.content.res.Configuration
import android.provider.Settings
import android.view.ViewGroup
import android.content.Context
import android.content.pm.PackageManager
import android.hardware.display.DisplayManager
import android.opengl.GLES20
import android.opengl.GLSurfaceView
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Display
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import com.google.ar.core.ArCoreApk
import com.google.ar.core.CameraConfig
import com.google.ar.core.CameraConfigFilter
import com.google.ar.core.Config
import com.google.ar.core.Session
import com.google.ar.core.TrackingFailureReason
import com.google.ar.core.TrackingState
import com.google.ar.core.exceptions.CameraNotAvailableException
import com.google.ar.core.exceptions.UnavailableApkTooOldException
import com.google.ar.core.exceptions.UnavailableArcoreNotInstalledException
import com.google.ar.core.exceptions.UnavailableDeviceNotCompatibleException
import com.google.ar.core.exceptions.UnavailableSdkTooOldException
import com.google.ar.core.exceptions.UnavailableUserDeclinedInstallationException
import org.json.JSONObject
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10

/**
 * 1. aşama: tabletin konumu ve kamera görüntüsü Blender'a gönderilir.
 * Ekranda yalnızca kamera görüntüsü ve bağlantı paneli vardır.
 */
class MainActivity : Activity(), GLSurfaceView.Renderer, BridgeClient.Listener {

    private lateinit var glView: GLSurfaceView
    private lateinit var statusText: TextView
    private lateinit var addressInput: EditText
    private lateinit var connectButton: Button
    private lateinit var connectRow: View
    private lateinit var panel: View
    private lateinit var shutterButton: View
    private lateinit var flash: View
    private lateinit var horizon: HorizonView
    private lateinit var noticeText: TextView
    private val horizonVp = FloatArray(16)
    private val horizonIn = FloatArray(4)
    private val horizonOut = FloatArray(4)

    // Yeni kâğıt: yeşil çerçeve + "Ekle"
    private lateinit var candidateView: CandidateView
    private lateinit var addPaperButton: TextView
    @Volatile private var candidate: FloatArray? = null   // 4 köşe, ARCore dünyası
    private val candVp = FloatArray(16)
    private val candXy = FloatArray(8)

    private var session: Session? = null
    /** ARCore oturumunun kimliği (hello "ar_session"): yeni oturum yeni dünya demek, Blender eski hizalamayı siler. */
    @Volatile private var arSessionId = 0L
    private var installRequested = false
    @Volatile private var textureBoundSession: Session? = null

    private val background = BackgroundRenderer()
    private val scene = SceneStore()
    private val meshRenderer = MeshRenderer(scene)
    private val viewMatrix = FloatArray(16)
    private val projMatrix = FloatArray(16)
    private val frameSender = FrameSender()
    // Hibrit render: tablet sabitken Blender'ın gerçek görüntüsü
    private val overlay = RenderOverlay()
    private val stillDetector = StillDetector()
    private val poseT = FloatArray(3)
    private val poseQ = FloatArray(4)
    private var stillId = 0
    private var stillSentId = -1
    private val bridge = BridgeClient(this) { deviceInfo() }

    // Bilgisayarsız sunum
    private lateinit var presentRow: View
    private lateinit var presentButton: Button
    private lateinit var presentInfo: TextView
    private val presentation by lazy { Presentation(filesDir, cacheDir) }
    private val io = java.util.concurrent.Executors.newSingleThreadExecutor()
    @Volatile private var presenting = false
    private var savePending = false
    private var savedMade: String? = null
    // kayıt anındaki hizalama (kayıt uzayı -> ARCore dünyası). Yalnız aynı ARCore oturumunda geçerli
    @Volatile private var presentAlign: FloatArray? = null
    @Volatile private var presentAlignSession: Session? = null
    private val alignedView = FloatArray(16)
    // sunumda kâğıt bulma ve hizalama telefonda (bağlantısız)
    @Volatile private var paperAlign: PaperAlign? = null
    private val renderG = FloatArray(16)
    private val detectExec = java.util.concurrent.Executors.newSingleThreadExecutor { r ->
        Thread(r, "KagitBulma").apply { priority = Thread.NORM_PRIORITY - 1 }
    }
    @Volatile private var detectBusy = false
    private var lastDetectNs = 0L
    private var detectBgr = ByteArray(0)     // kâğıt bulma iş parçacığında
    private var detectYuv: Yuv? = null       // GL iş parçacığında (detectBusy=false iken)
    private lateinit var presentHint: TextView
    private lateinit var paperList: android.widget.LinearLayout
    private val cvReady: Boolean by lazy {
        try { System.loadLibrary("opencv_java4"); true } catch (e: Throwable) { false }
    }

    // Cihazın gücü: Blender bu bilgiyle tablete/telefona gidecek model miktarını ayarlar
    @Volatile private var gpuName = ""
    private var fpsFrames = 0
    private var fpsSince = 0L
    private var lastPoseTs = Long.MIN_VALUE

    @Volatile private var geometryDirty = true
    @Volatile private var viewW = 0
    @Volatile private var viewH = 0

    @Volatile private var trackingText = "Başlatılıyor…"
    @Volatile private var bridgeText = "Bağlı değil"
    @Volatile private var bridgeState = BridgeClient.State.DISCONNECTED
    private var lastStatusSent = ""
    private var panelCollapsed = false

    private val ui = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("kamera_kopru", Context.MODE_PRIVATE) }

    private val displayListener = object : DisplayManager.DisplayListener {
        override fun onDisplayAdded(displayId: Int) {}
        override fun onDisplayRemoved(displayId: Int) {}
        override fun onDisplayChanged(displayId: Int) { geometryDirty = true }
    }

    // ------------------------------------------------------------------ yaşam döngüsü
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_main)

        glView = findViewById(R.id.gl_view)
        statusText = findViewById(R.id.status_text)
        addressInput = findViewById(R.id.address_input)
        connectButton = findViewById(R.id.connect_button)
        connectRow = findViewById(R.id.connect_row)
        panel = findViewById(R.id.panel)
        shutterButton = findViewById(R.id.shutter_button)
        flash = findViewById(R.id.flash)
        horizon = findViewById(R.id.horizon)
        noticeText = findViewById(R.id.notice_text)
        presentHint = findViewById(R.id.present_hint)
        paperList = findViewById(R.id.paper_list)
        candidateView = findViewById(R.id.candidate)
        addPaperButton = findViewById(R.id.add_paper_button)
        addPaperButton.setOnClickListener {
            if (candidate != null && bridge.isOpen) {
                bridge.sendText(JSONObject().put("type", "add_paper").toString())
                addPaperButton.isEnabled = false   // çift basma olmasın; yanıt (çerçeve kalkar) gelince gizlenir
            }
        }
        shutterButton.setOnClickListener { takePhoto() }
        presentRow = findViewById(R.id.present_row)
        presentButton = findViewById(R.id.present_button)
        presentInfo = findViewById(R.id.present_info)
        presentButton.setOnClickListener { onPresentClick() }
        savedMade = presentation.made()

        glView.preserveEGLContextOnPause = true
        glView.setEGLContextClientVersion(3)   // ES 3: 32 bit indeks ve her boyutta doku desteği
        glView.setEGLConfigChooser(8, 8, 8, 8, 16, 0)
        glView.setRenderer(this)
        glView.renderMode = GLSurfaceView.RENDERMODE_CONTINUOUSLY

        addressInput.setText(prefs.getString("address", ""))
        connectButton.setOnClickListener { toggleConnection() }
        addressInput.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_DONE) { toggleConnection(); true } else false
        }
        // Bağlıyken panele dokununca adres satırı açılır/kapanır
        statusText.setOnClickListener {
            if (bridgeState == BridgeClient.State.CONNECTED) setPanelCollapsed(!panelCollapsed)
        }
        refreshStatus()
        refreshPresent()
        // açılışta kendiliğinden bağlanılmaz; kullanıcı "Bağlan"a basar (kayıtlı adres kutuda hazır durur)
    }

    /** Ekran döndü (telefonda dikey/yatay): panel yeni genişliğe uysun, ARCore ekran geometrisi yenilensin. */
    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        geometryDirty = true
        fitPanel()
    }

    /**
     * Bağlantı paneli: adres satırı açıkken ekrana sığacak genişlikte (telefonda dikeyde dar), kapalıyken
     * yalnızca durum yazısı kadar.
     */
    private fun fitPanel() {
        val dm = resources.displayMetrics
        val lp = panel.layoutParams
        lp.width = if (connectRow.visibility == View.VISIBLE) {
            val margin = (16 * dm.density * 2).toInt()
            minOf(dm.widthPixels - margin, (480 * dm.density).toInt())
        } else ViewGroup.LayoutParams.WRAP_CONTENT
        panel.layoutParams = lp
    }

    /** hello mesajına eklenen cihaz bilgisi. */
    private fun deviceInfo(): JSONObject {
        val am = getSystemService(ActivityManager::class.java)
        val mi = ActivityManager.MemoryInfo().also { am.getMemoryInfo(it) }
        val dm = resources.displayMetrics
        val name = try { Settings.Global.getString(contentResolver, "device_name") } catch (e: Exception) { null }
        return JSONObject()
            .put("ram_mb", mi.totalMem / (1024 * 1024))
            .put("low_ram", am.isLowRamDevice)
            .put("screen", org.json.JSONArray().put(maxOf(dm.widthPixels, dm.heightPixels)).put(minOf(dm.widthPixels, dm.heightPixels)))
            .put("gpu", gpuName)
            .put("name", name ?: "")
            .put("ar_session", arSessionId)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) enterFullscreen()
    }

    /** Sistem çubuklarını (Samsung görev çubuğu dahil) gizler; kenardan kaydırınca geçici görünür. */
    @Suppress("DEPRECATION")
    private fun enterFullscreen() {
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false)
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                or View.SYSTEM_UI_FLAG_FULLSCREEN
                or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
        }
    }

    override fun onResume() {
        super.onResume()
        enterFullscreen()
        if (!ensureSession()) return
        try {
            session?.resume()
        } catch (e: CameraNotAvailableException) {
            trackingText = "Kamera kullanılamıyor. Uygulamayı yeniden açın."
            session = null
            refreshStatus()
            return
        }
        glView.onResume()
        getSystemService(DisplayManager::class.java).registerDisplayListener(displayListener, ui)
        geometryDirty = true
    }

    override fun onPause() {
        super.onPause()
        getSystemService(DisplayManager::class.java).unregisterDisplayListener(displayListener)
        if (session != null) {
            glView.onPause()
            session?.pause()
        }
    }

    override fun onDestroy() {
        bridge.disconnect()
        io.shutdown()
        detectExec.shutdown()
        session?.close()
        session = null
        super.onDestroy()
    }

    // ------------------------------------------------------------------ ARCore oturumu
    private fun ensureSession(): Boolean {
        if (session != null) return true
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA)
            return false
        }
        try {
            when (ArCoreApk.getInstance().requestInstall(this, !installRequested)) {
                ArCoreApk.InstallStatus.INSTALL_REQUESTED -> {
                    installRequested = true
                    return false
                }
                else -> {}
            }
            val s = Session(this)
            chooseCameraConfig(s)
            s.configure(Config(s).apply {
                // update() yeni kamera karesini bekler. Ekran 60/120 Hz olsa da sahne kamera
                // hızında (30 kare/sn) çizilir: aynı kare tekrar tekrar çizilmez (ısınma ve pil).
                updateMode = Config.UpdateMode.BLOCKING
                focusMode = Config.FocusMode.FIXED   // sabit odak: lens değerleri değişmesin
                planeFindingMode = Config.PlaneFindingMode.DISABLED
                lightEstimationMode = Config.LightEstimationMode.DISABLED
            })
            session = s
            arSessionId = System.currentTimeMillis()
            return true
        } catch (e: UnavailableUserDeclinedInstallationException) {
            fatal("Bu uygulama için \"AR için Google Play Hizmetleri\" gerekli.")
        } catch (e: UnavailableArcoreNotInstalledException) {
            fatal("\"AR için Google Play Hizmetleri\" kurulu değil.")
        } catch (e: UnavailableApkTooOldException) {
            fatal("\"AR için Google Play Hizmetleri\" eski. Play Store'dan güncelleyin.")
        } catch (e: UnavailableSdkTooOldException) {
            fatal("Uygulama sürümü eski. Lütfen güncelleyin.")
        } catch (e: UnavailableDeviceNotCompatibleException) {
            fatal("Bu cihaz ARCore'u desteklemiyor.")
        } catch (e: Exception) {
            fatal("AR başlatılamadı: ${e.message}")
        }
        return false
    }

    /**
     * CPU görüntüsü için en fazla 1280 px genişlikteki en büyük arka kamera ayarını seçer.
     * Önce 30 kare/sn ayarları denenir (60 kare/sn ARCore'un işini ikiye katlar, telefonu ısıtır).
     */
    private fun chooseCameraConfig(s: Session) {
        fun best(filter: CameraConfigFilter) = s.getSupportedCameraConfigs(filter)
            .filter { it.imageSize.width <= 1280 }
            .maxByOrNull { it.imageSize.width * it.imageSize.height }
        val back = { CameraConfigFilter(s).setFacingDirection(CameraConfig.FacingDirection.BACK) }
        val chosen = best(back().setTargetFps(java.util.EnumSet.of(CameraConfig.TargetFps.TARGET_FPS_30)))
            ?: best(back())
        if (chosen != null) s.cameraConfig = chosen
    }

    private fun fatal(msg: String) {
        trackingText = msg
        refreshStatus()
        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_CAMERA && grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED) {
            fatal("Kamera izni olmadan uygulama çalışamaz.")
        }
    }

    // ------------------------------------------------------------------ çizim (GL iş parçacığı)
    override fun onSurfaceCreated(gl: GL10?, config: EGLConfig?) {
        GLES20.glClearColor(0f, 0f, 0f, 1f)
        gpuName = GLES20.glGetString(GLES20.GL_RENDERER) ?: ""
        background.createOnGlThread()
        meshRenderer.createOnGlThread()
        overlay.createOnGlThread()
        textureBoundSession = null
    }

    override fun onSurfaceChanged(gl: GL10?, width: Int, height: Int) {
        GLES20.glViewport(0, 0, width, height)
        viewW = width
        viewH = height
        geometryDirty = true
    }

    override fun onDrawFrame(gl: GL10?) {
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT or GLES20.GL_DEPTH_BUFFER_BIT)
        val s = session ?: return
        if (textureBoundSession !== s) {
            s.setCameraTextureName(background.textureId)
            textureBoundSession = s
        }
        if (geometryDirty && viewW > 0) {
            s.setDisplayGeometry(displayRotation(), viewW, viewH)
            geometryDirty = false
        }
        val frame = try { s.update() } catch (e: Exception) { return }
        background.draw(frame)

        val camera = frame.camera
        val state = camera.trackingState

        // Blender'dan gelen objeleri kamera görüntüsünün üzerine yansıt
        if (state == TrackingState.TRACKING) {
            camera.getViewMatrix(viewMatrix, 0)
            camera.getProjectionMatrix(projMatrix, 0, 0.05f, 100f)
            // Blender'ın görüntüsü tamamen görünürken tabletin kendi çizimi gerekmez.
            // Sunumda kayıt Blender dünyasında (hizalamasız): telefondaki kâğıt hizalamasıyla yerine oturur;
            // hizalama yokken (kâğıt henüz görülmedi) tasarım çizilmez.
            val pa = paperAlign
            var view: FloatArray? = viewMatrix
            if (presenting && pa != null) {
                pa.tick(System.nanoTime() / 1e9)
                view = if (pa.renderMatrix(renderG)) {
                    android.opengl.Matrix.multiplyMM(alignedView, 0, viewMatrix, 0, renderG, 0)
                    alignedView
                } else if (pa.papers.isEmpty()) viewMatrix else null
                // yalnız ilk hizalama (kullanıcı "A"): hizalandıktan sonra kâğıt aranmaz, tasarım kaydırılmaz
                if (!pa.aligned) maybeDetect(frame, camera, pa)
            }
            if (!overlay.covering && view != null) meshRenderer.draw(view, projMatrix)
            updateStill(camera.displayOrientedPose)
            updateHorizon(camera.displayOrientedPose)
            updateCandidate()
        } else {
            horizon.hide()
            candidateView.hide()
            if (stillDetector.isStill || overlay.activeId >= 0) {
                stillDetector.reset()
                sendMoving()
            }
        }
        overlay.draw()
        reportFps()
        val status = when (state) {
            TrackingState.TRACKING -> "Aktif"
            TrackingState.PAUSED -> "Aranıyor: " + failureText(camera.trackingFailureReason)
            else -> "Durdu"
        }
        trackingText = status
        if (status != lastStatusSent && bridge.isOpen) {
            bridge.sendText(JSONObject().put("type", "status").put("tracking", status).toString())
            lastStatusSent = status
        }

        // Poz yalnız yeni kamera karesinde gider (aynı karenin pozu Blender'a tekrar gönderilmez)
        val newFrame = frame.timestamp != lastPoseTs
        if (state == TrackingState.TRACKING && bridge.isOpen && newFrame) {
            lastPoseTs = frame.timestamp
            val msg = FrameSender.poseJson(camera.displayOrientedPose)
                .put("type", "pose").put("ts", frame.timestamp).put("tracking", status)
            bridge.sendText(msg.toString())
            frameSender.maybeSend(frame, camera, bridge)
        }
    }

    /**
     * Saniyedeki kare sayısı 2 sn'de bir Blender'a gider ({"type":"perf","fps","ov"}). Cihaz zorlanırsa
     * eklenti tablete/telefona giden modeli hafifletir. ov: Blender'ın hibrit görüntüsü ekranı kaplıyor
     * (o sırada kendi model çizimi yapılmadığı için ölçüm modelin yükünü göstermez).
     */
    private fun reportFps() {
        val now = System.nanoTime() / 1_000_000
        if (fpsSince == 0L) fpsSince = now
        fpsFrames++
        val dt = now - fpsSince
        if (dt >= 2000) {
            if (bridge.isOpen) {
                bridge.sendText(JSONObject().put("type", "perf")
                    .put("fps", Math.round(fpsFrames * 10000.0 / dt) / 10.0)
                    .put("ov", overlay.covering).toString())
            }
            fpsFrames = 0
            fpsSince = now
        }
    }

    // ------------------------------------------------------------------ hibrit render
    /** Tablet ~0,5 sn sabit durunca Blender'dan gerçek görüntü istenir; oynayınca görüntü kalkar. */
    private fun updateStill(pose: com.google.ar.core.Pose) {
        pose.getTranslation(poseT, 0)
        pose.getRotationQuaternion(poseQ, 0)
        when (stillDetector.update(poseT, poseQ, System.nanoTime() / 1_000_000)) {
            StillDetector.Event.STILL -> {
                stillId++
                overlay.onStill(stillId)
                stillSentId = -1
            }
            StillDetector.Event.MOVING -> sendMoving()
            StillDetector.Event.NONE -> {}
        }
        // Bağlantı sabitken açıldıysa da istek gitsin
        if (stillDetector.isStill && stillSentId != stillId && bridge.isOpen && viewW > 0) {
            val msg = JSONObject().put("type", "still").put("id", stillId)
                .put("view", org.json.JSONArray(viewMatrix.map { it.toDouble() }))
                .put("proj", org.json.JSONArray(projMatrix.map { it.toDouble() }))
                .put("w", viewW).put("h", viewH)
            bridge.sendText(msg.toString())
            stillSentId = stillId
        }
    }

    private fun sendMoving() {
        val id = overlay.activeId
        overlay.onMoving()
        if (id >= 0 && bridge.isOpen) {
            bridge.sendText(JSONObject().put("type", "moving").put("id", id).toString())
        }
    }

    /**
     * Ufuk çizgisi: gerçek ufkun ekrandaki yeri. İleriye bakan yatay yöndeki uzak bir nokta ile
     * onun sağındaki ikinci nokta ekrana izdüşürülür; çizgi bu iki noktadan geçer.
     * Tablet yana yatınca çizgi eğilir, öne/arkaya eğilince yukarı/aşağı kayar.
     */
    private fun updateHorizon(pose: com.google.ar.core.Pose) {
        val x = pose.xAxis; val y = pose.yAxis; val z = pose.zAxis
        // Kameranın baktığı yön -Z; dünyada Y yukarı
        var fx = -z[0]; var fz = -z[2]
        val flat = kotlin.math.hypot(fx, fz)
        if (flat < 0.17f) { horizon.hide(); return }   // neredeyse tavana/yere bakıyor
        fx /= flat; fz /= flat
        val pitch = Math.toDegrees(kotlin.math.asin((-z[1]).coerceIn(-1f, 1f).toDouble()))
        val roll = Math.toDegrees(kotlin.math.atan2(x[1].toDouble(), y[1].toDouble()))

        android.opengl.Matrix.multiplyMM(horizonVp, 0, projMatrix, 0, viewMatrix, 0)
        val d = 50f
        val cx = pose.tx() + fx * d; val cy = pose.ty(); val cz = pose.tz() + fz * d
        val a = project(cx, cy, cz) ?: run { horizon.hide(); return }
        val ax = a.first; val ay = a.second
        val b = project(cx - fz * 10f, cy, cz + fx * 10f) ?: run { horizon.hide(); return }
        horizon.update(ax, ay, b.first - ax, b.second - ay,
            level = kotlin.math.abs(pitch) < 1.0 && kotlin.math.abs(roll) < 1.0)
    }

    /**
     * Sunumda kâğıt bulma: en sık 0,33 sn'de bir kamera görüntüsü ayrı iş parçacığında incelenir
     * (Blender'daki yöntemin aynısı), sonuç hizalamaya gider. GL iş parçacığından çağrılır.
     */
    private fun maybeDetect(frame: com.google.ar.core.Frame, camera: com.google.ar.core.Camera, pa: PaperAlign) {
        if (detectBusy || pa.papers.isEmpty() || !cvReady) return
        val now = System.nanoTime()
        if (now - lastDetectNs < DETECT_INTERVAL_NS) return
        val image = try { frame.acquireCameraImage() } catch (e: Exception) { return }
        val yuv = try { Yuv.copyOf(image, detectYuv) } finally { image.close() }   // önceki inceleme bitti
        detectYuv = yuv
        lastDetectNs = now
        val intr = camera.imageIntrinsics
        val focal = intr.focalLength
        val pp = intr.principalPoint
        val dp = camera.displayOrientedPose
        val turns = FrameSender.quarterTurns(camera.pose, dp)
        val ri = FrameSender.rotatedIntrinsics(turns, focal, pp, yuv.width, yuv.height)
        val dw = if (turns % 2 == 0) yuv.width else yuv.height
        val dh = if (turns % 2 == 0) yuv.height else yuv.width
        val pose = PaperDetector.Pose(
            doubleArrayOf(dp.tx().toDouble(), dp.ty().toDouble(), dp.tz().toDouble()),
            doubleArrayOf(dp.qx().toDouble(), dp.qy().toDouble(), dp.qz().toDouble(), dp.qw().toDouble()))
        val pi = PaperDetector.Intr(ri[0].toDouble(), ri[1].toDouble(), ri[2].toDouble(), ri[3].toDouble(), dw, dh)
        detectBusy = true
        detectExec.execute {
            try {
                // Doğrudan BGR (ara ARGB adımı yok), dizi her seferinde yeniden ayrılmaz
                if (detectBgr.size != dw * dh * 3) detectBgr = ByteArray(dw * dh * 3)
                val bgr = detectBgr
                yuv.toBgrRotated(turns, bgr)
                val mat = org.opencv.core.Mat(dh, dw, org.opencv.core.CvType.CV_8UC3)
                mat.put(0, 0, bgr)
                val dets = PaperDetector.detect(mat, pi, pose)
                mat.release()
                if (paperAlign === pa && pa.onDetections(dets, System.nanoTime() / 1e9)) {
                    ui.post { refreshPresentHint() }   // ilk hizalama: yazı kalkar, tasarım görünür
                }
            } catch (e: Throwable) {
                // tek karenin hatası sunumu durdurmasın
            } finally {
                detectBusy = false
            }
        }
    }

    /** Sunumda hizalama yokken: birden çok kâğıt varsa başlangıç kâğıdı listesi, yoksa "Kâğıdı kameraya gösterin". */
    private fun refreshPresentHint() {
        val pa = paperAlign
        val waiting = presenting && pa != null && !pa.aligned && pa.papers.isNotEmpty()
        val choose = waiting && pa!!.papers.size > 1 && pa.startPaper == null
        if (choose && paperList.childCount <= 1) {
            for ((i, p) in pa!!.papers.withIndex()) {
                val b = Button(this)
                b.text = p.name
                b.isAllCaps = false
                b.setOnClickListener { pa.startPaper = i; refreshPresentHint() }
                paperList.addView(b)
            }
        }
        if (!choose) while (paperList.childCount > 1) paperList.removeViewAt(1)
        paperList.visibility = if (choose) View.VISIBLE else View.GONE
        presentHint.visibility = if (waiting && !choose) View.VISIBLE else View.GONE
    }

    /** Yeni kâğıdın köşelerini ekrana izdüşürür (GL iş parçacığı). Köşelerden biri kameranın arkasındaysa gizler. */
    private fun updateCandidate() {
        val c = candidate
        if (c == null || presenting) { candidateView.hide(); return }
        android.opengl.Matrix.multiplyMM(candVp, 0, projMatrix, 0, viewMatrix, 0)
        for (i in 0 until 4) {
            horizonIn[0] = c[3 * i]; horizonIn[1] = c[3 * i + 1]; horizonIn[2] = c[3 * i + 2]; horizonIn[3] = 1f
            android.opengl.Matrix.multiplyMV(horizonOut, 0, candVp, 0, horizonIn, 0)
            val w = horizonOut[3]
            if (w <= 1e-3f) { candidateView.hide(); return }
            candXy[2 * i] = (horizonOut[0] / w + 1f) * 0.5f * viewW
            candXy[2 * i + 1] = (1f - horizonOut[1] / w) * 0.5f * viewH
        }
        candidateView.update(candXy)
    }

    private fun project(x: Float, y: Float, z: Float): Pair<Float, Float>? {
        horizonIn[0] = x; horizonIn[1] = y; horizonIn[2] = z; horizonIn[3] = 1f
        android.opengl.Matrix.multiplyMV(horizonOut, 0, horizonVp, 0, horizonIn, 0)
        val w = horizonOut[3]
        if (w <= 1e-4f) return null
        return Pair((horizonOut[0] / w + 1f) * 0.5f * viewW, (1f - horizonOut[1] / w) * 0.5f * viewH)
    }

    // Takip sorunlarının nedeni Blender paneline gider.
    private fun failureText(r: TrackingFailureReason) = when (r) {
        TrackingFailureReason.INSUFFICIENT_LIGHT -> "ortam karanlık"
        TrackingFailureReason.EXCESSIVE_MOTION -> "hızlı hareket"
        TrackingFailureReason.INSUFFICIENT_FEATURES -> "az detay"
        TrackingFailureReason.CAMERA_UNAVAILABLE -> "kamera kullanılamıyor"
        else -> "konum aranıyor"
    }

    @Suppress("DEPRECATION")
    private fun displayRotation(): Int {
        val d: Display? = if (Build.VERSION.SDK_INT >= 30) display else windowManager.defaultDisplay
        return d?.rotation ?: 0
    }

    // ------------------------------------------------------------------ bağlantı ve arayüz
    private fun toggleConnection() {
        if (bridgeState == BridgeClient.State.DISCONNECTED) {
            val address = addressInput.text.toString().trim()
            if (address.isEmpty()) {
                Toast.makeText(this, "Tasarımcınızın verdiği adresi girin", Toast.LENGTH_SHORT).show()
                return
            }
            prefs.edit().putString("address", address).apply()
            getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(addressInput.windowToken, 0)
            enterFullscreen()
            lastStatusSent = ""
            bridge.connect(address)
        } else {
            bridge.disconnect()
        }
    }

    override fun onBridgeState(state: BridgeClient.State, detail: String) {
        ui.post {
            bridgeState = state
            bridgeText = when (state) {
                BridgeClient.State.CONNECTED -> "Tasarımcıya bağlı"
                BridgeClient.State.CONNECTING -> "Bağlanıyor…"
                BridgeClient.State.DISCONNECTED -> if (detail.isEmpty()) "Bağlı değil" else "Bağlanamadı"
            }
            connectButton.setText(if (state == BridgeClient.State.DISCONNECTED) R.string.connect else R.string.disconnect)
            addressInput.isEnabled = state == BridgeClient.State.DISCONNECTED
            connectButton.isEnabled = true
            // Bağlantı değişti: eski render kalksın; tablet sabitse istek yeniden gitsin
            glView.queueEvent { overlay.hide(); stillSentId = -1 }
            if (state == BridgeClient.State.CONNECTED) {
                lastStatusSent = ""
                setPanelCollapsed(true)
            } else {
                frameSender.captureRequested = false
                // Bağlanırken / yeniden denerken de adres ve "Bağlantıyı kes" görünür kalsın:
                // kullanıcı yanlış adresi düzeltebilsin ya da denemeyi durdurabilsin.
                setPanelCollapsed(false)
            }
            refreshStatus()
            refreshShutter()
            if (state != BridgeClient.State.CONNECTED) candidate = null   // bağlantı yok: çerçeve ve "Ekle" kalkar
            refreshAddPaper()
        }
    }

    private fun refreshShutter() {
        val show = bridgeState == BridgeClient.State.CONNECTED
        shutterButton.visibility = if (show) View.VISIBLE else View.GONE
    }

    /** Bir sonraki kamera karesi "fotoğraf" olarak Blender'a gider; ekranda kısa bir flaş görünür. */
    private fun takePhoto() {
        if (!bridge.isOpen) return
        frameSender.captureRequested = true
        flash.animate().cancel()
        flash.alpha = 0.7f
        flash.animate().alpha(0f).setDuration(250).start()
    }

    override fun onSceneText(msg: JSONObject) {
        scene.handleText(msg)
        try { presentation.onText(msg) } catch (e: Exception) {}
    }

    // Gelen şekil ve ortam ayrıca saklanır: "Tasarımı İncele"de yeniden indirmeden kaydedilir
    override fun onSceneMesh(data: ByteArray) {
        scene.handleMesh(data)
        try { presentation.onMesh(data) } catch (e: Exception) {}
    }

    override fun onSceneEnv(data: ByteArray) {
        scene.handleEnv(data)
        try { presentation.onEnv(data) } catch (e: Exception) {}
    }

    // ------------------------------------------------------------------ bilgisayarsız sunum
    /**
     * "Tasarımı İncele": bağlıyken Blender'dan sunum paketi istenir, sahne telefona kaydedilir,
     * bağlantı kesilir ve kayıtlı sahne açılır. Bağlı değilken son kayıt açılır.
     * Sunumdayken buton "Canlıya Dön"dür: kayıtlı adrese yeniden bağlanır.
     */
    private fun onPresentClick() {
        when {
            presenting -> stopPresenting()
            savePending -> {}
            bridge.isOpen -> {
                savePending = true
                bridge.sendText(JSONObject().put("type", "save_request").toString())
                refreshPresent()
                ui.postDelayed({
                    if (savePending) {
                        savePending = false
                        Toast.makeText(this, "Tasarım kaydedilemedi (yanıt gelmedi)", Toast.LENGTH_LONG).show()
                        refreshPresent()
                    }
                }, SAVE_TIMEOUT_MS)
            }
            savedMade != null -> {
                presentAlign = null       // bağlantısız açılış: hizalama kâğıt görülünce telefonda kurulur
                startPresenting()
            }
        }
    }

    override fun onSave(msg: JSONObject) {
        io.execute {
            val r = try { presentation.save(msg) } catch (e: Exception) {
                Presentation.Result(false, error = e.message ?: e.javaClass.simpleName)
            }
            val align = Presentation.alignMatrix(msg)
            bridge.sendText(JSONObject().put("type", "saved").put("ok", r.ok).put("objects", r.objects)
                .put("bytes", r.bytes).put("error", r.error).toString())
            ui.post {
                if (!savePending) return@post
                savePending = false
                savedMade = presentation.made()
                if (r.ok) {
                    presentAlignSession = session
                    presentAlign = align
                    startPresenting()
                } else {
                    Toast.makeText(this, "Tasarım kaydedilemedi: ${r.error}", Toast.LENGTH_LONG).show()
                    refreshPresent()
                }
            }
        }
    }

    private fun startPresenting() {
        presenting = true
        bridge.disconnect()
        glView.queueEvent { overlay.hide(); stillSentId = -1 }
        // Kâğıt hizalaması: kayıttaki kâğıtlar. Canlıdan geçildiyse (aynı ARCore oturumu) o anki
        // hizalamayla başlar; bağlantısız açılışta kâğıt görülene kadar tasarım gizli.
        val papers = try { presentation.papers().map { PaperAlign.Paper.fromSaved(it.first, it.second) } }
            catch (e: Exception) { emptyList() }
        val pa = PaperAlign(papers)
        val g = presentAlign
        if (g != null && presentAlignSession === session) pa.startFrom(g)
        paperAlign = pa
        refreshStatus()
        refreshPresent()
        refreshPresentHint()
        io.execute {
            cvReady   // OpenCV kütüphanesi çizim iş parçacığını bekletmeden burada yüklensin
            val ok = presentation.load(scene)
            if (!ok) ui.post {
                Toast.makeText(this, "Kayıtlı tasarım açılamadı", Toast.LENGTH_LONG).show()
                stopPresenting()
            }
        }
    }

    private fun stopPresenting() {
        presenting = false
        presentAlign = null
        paperAlign = null
        refreshPresentHint()
        scene.clear()
        refreshStatus()
        val address = addressInput.text.toString().trim()
        if (address.isNotEmpty()) {
            lastStatusSent = ""
            bridge.connect(address)
        } else {
            setPanelCollapsed(false)
        }
        refreshPresent()
    }

    /**
     * Sunum satırı: tek buton iki yönlü. Bağlıyken hep görünür (panel küçükken de) "Tasarımı İncele";
     * sunumdayken "Bağlan" (canlıya döner). Bağlı değilken kayıt varsa "Tasarımı İncele" kaydı açar.
     */
    private fun refreshPresent() {
        val made = savedMade
        if (presenting) {
            connectRow.visibility = View.GONE
            presentRow.visibility = View.VISIBLE
            presentButton.setText(R.string.connect)
            presentButton.isEnabled = true
            presentInfo.text = if (made != null) "Kayıt: $made" else ""
        } else {
            val show = bridgeState == BridgeClient.State.CONNECTED ||
                (connectRow.visibility == View.VISIBLE && made != null)
            presentRow.visibility = if (show) View.VISIBLE else View.GONE
            presentButton.setText(R.string.present)
            presentButton.isEnabled = !savePending
            presentInfo.text = when {
                savePending -> "Kaydediliyor…"
                made != null -> "Kayıt: $made"
                else -> ""
            }
        }
        fitPanel()
    }

    override fun onRender(data: ByteArray) = overlay.offer(data)

    /** Yeni kâğıt geldi ya da kalktı (Blender'dan). */
    override fun onCandidate(corners: FloatArray?) {
        candidate = corners
        ui.post { refreshAddPaper(newCandidate = true) }
    }

    /** "Ekle" yalnız çerçeve varken, bağlıyken ve sunumda değilken görünür. */
    private fun refreshAddPaper(newCandidate: Boolean = false) {
        val show = candidate != null && bridgeState == BridgeClient.State.CONNECTED && !presenting
        addPaperButton.visibility = if (show) View.VISIBLE else View.GONE
        if (newCandidate || !show) addPaperButton.isEnabled = true
        if (!show) candidateView.hide()
    }

    /** Kısa yeşil bildirim (ör. "2. kâğıt eklendi"): belirir, ~3 sn kalır, yavaşça kaybolur. */
    override fun onNotice(text: String) {
        ui.post {
            noticeText.animate().cancel()
            noticeText.text = text
            noticeText.alpha = 1f
            noticeText.animate().alpha(0f).setStartDelay(NOTICE_MS).setDuration(600).start()
        }
    }

    override fun onSettings(imageFps: Int, jpegQuality: Int, sendImages: Boolean) {
        frameSender.fps = imageFps.coerceIn(1, 30)
        frameSender.quality = jpegQuality.coerceIn(20, 95)
        frameSender.enabled = sendImages
    }

    private fun setPanelCollapsed(collapsed: Boolean) {
        panelCollapsed = collapsed
        connectRow.visibility = if (collapsed || presenting) View.GONE else View.VISIBLE
        refreshPresent()
    }

    private fun refreshStatus() {
        val lines = StringBuilder("● ").append(if (presenting) "Kayıtlı tasarım" else bridgeText)
        // Yalnızca kurulum/izin hataları müşteriye gösterilir
        if (!trackingText.startsWith("Aktif") && !trackingText.startsWith("Aranıyor") &&
            !trackingText.startsWith("Durdu") && !trackingText.startsWith("Başlatılıyor")) {
            lines.append("\n").append(trackingText)
        }
        statusText.text = lines
    }

    companion object {
        private const val REQ_CAMERA = 1
        private const val NOTICE_MS = 3_000L
        private const val DETECT_INTERVAL_NS = 330_000_000L   // sunumda en sık 0,33 sn'de bir kare (≤ 3 kare/sn)
        private const val SAVE_TIMEOUT_MS = 75_000L   // Blender gönderim sürüyorsa 60 sn'ye kadar bekletir
    }
}
