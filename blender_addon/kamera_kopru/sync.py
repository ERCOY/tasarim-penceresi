"""Ana iş parçacığında çalışan senkron mantığı (1. aşama).

Sunucu kuyruğundaki mesajları okur; tablet pozunu Blender kamerasına,
kamera görüntüsünü kameranın arka planına uygular.

Koordinat dönüşümü
------------------
ARCore dünyası: Y yukarı, sağ el kuralı (OpenGL).
Blender dünyası: Z yukarı, sağ el kuralı.
ARCore kamera pozu OpenGL kamera kuralındadır (+X sağ, +Y yukarı, kamera -Z'ye bakar).
Blender kamerası da aynı yerel kuralı kullandığından yalnızca dünya eksenlerini
çevirmek yeterlidir:  B = C @ A,  C: (x, y, z) -> (x, -z, y)
Tablet uygulamasının açıldığı nokta Blender'da (0, 0, 0) olur.
"""

import json
import os
import struct
import tempfile
import time

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import alignment, device, floor, hybrid, loop, scene_sync, ws_server

PROTOCOL_VERSION = 1
ADDON_VERSION = "1.0.0"
SENSOR_WIDTH = 36.0
PORT = 47800
IMAGE_FPS = 12       # tabletten gelen arka plan görüntüsü (kare/sn)
JPEG_QUALITY = 85    # arka plan görüntüsü kalitesi (yalnızca Blender'daki görüntüyü etkiler)
IDLE_INTERVAL = 0.1  # telefon bağlı değilken zamanlayıcı aralığı (sn)

AR_TO_BLENDER = Matrix((
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, -1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))
BLENDER_TO_AR = AR_TO_BLENDER.inverted()

BG_IMAGE_NAME = "KameraKopru_Goruntu"
CAMERA_NAME = "KameraKopru_Kamera"

KNOWN_MODELS = {
    "SM-X800": "Galaxy Tab S8+", "SM-X806": "Galaxy Tab S8+ 5G",
    "SM-X700": "Galaxy Tab S8", "SM-X706": "Galaxy Tab S8 5G",
    "SM-X900": "Galaxy Tab S8 Ultra", "SM-X906": "Galaxy Tab S8 Ultra 5G",
    "SM-G991B": "Galaxy S21 5G", "SM-G996B": "Galaxy S21+ 5G", "SM-G998B": "Galaxy S21 Ultra 5G",
    "SM-G990B": "Galaxy S21 FE 5G", "SM-G990B2": "Galaxy S21 FE 5G",
}


class _State:
    def __init__(self):
        self.server = None
        self.status = "Kapalı"
        self.device = ""
        self.last_error = ""
        self.latest_pose = None      # (t, q) ARCore
        self.latest_frame = None     # (başlık, jpeg)
        self.pending_captures = []   # dosya kaydedilmemişken tabletten gelen fotoğraflar (bellekte bekler)
        self.timer_on = False
        self.save_request_at = None  # telefon sunum kaydı istedi
        self.save_info = ""          # panelde son kayıt bilgisi
        self.last_snap = 0.0         # kâğıtların zemine (z = 0) indirilmesi en son ne zaman denetlendi


state = _State()


# ---------------------------------------------------------------- yardımcılar
def ar_pose_to_matrix(t, q):
    """ARCore poz (t=[x,y,z], q=[x,y,z,w]) -> ARCore dünya matrisi."""
    rot = Quaternion((q[3], q[0], q[1], q[2])).to_matrix().to_4x4()
    return Matrix.Translation(Vector(t)) @ rot


def blender_camera_matrix(t, q):
    """Ham (hizalanmamış) Blender dünyasında kamera: tabletin açıldığı yer (0, 0, 0)."""
    return AR_TO_BLENDER @ ar_pose_to_matrix(t, q)


def world_camera_matrix(t, q):
    """Sahnede kamera: A4 kâğıtlarla hizalama (alignment.W) uygulanmış."""
    return alignment.state.W @ blender_camera_matrix(t, q)


def lens_from_intrinsics(intr):
    """Piksel cinsinden odak uzaklığını Blender mm lens değerine çevirir (36 mm sensör)."""
    return float(intr["fx"]) * SENSOR_WIDTH / float(intr["w"])


def pixel_aspect_from_intrinsics(intr):
    """Yatay/dikey odak farkı (fx ≠ fy, Tab S8+'ta ~%3) -> Blender piksel en/boy oranı (ax, ay).
    fy/fx = ax/ay; Blender ikisinin de en az 1 olmasını ister."""
    fx = float(intr["fx"])
    fy = float(intr.get("fy", fx))
    if fx <= 0 or fy <= 0:
        return 1.0, 1.0
    return (fy / fx, 1.0) if fy >= fx else (1.0, fx / fy)


def shift_from_intrinsics(intr):
    w, h = float(intr["w"]), float(intr["h"])
    ax, ay = pixel_aspect_from_intrinsics(intr)
    m = max(w * ax, h * ay)
    return (w * 0.5 - float(intr["cx"])) * ax / m, (float(intr["cy"]) - h * 0.5) * ay / m


def local_ip_addresses():
    import socket
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))  # paket gönderilmez; yalnızca varsayılan arayüz seçilir
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


def _route_ip(target):
    """target'a gidilirken kullanılacak yerel adres (paket gönderilmez); bulunamazsa None."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 53))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def _is_tailscale(ip):
    """Tailscale adresleri 100.64.0.0/10 aralığındadır."""
    try:
        a, b = (int(x) for x in ip.split(".")[:2])
    except (ValueError, AttributeError):
        return False
    return a == 100 and 64 <= b <= 127


def tailscale_ip():
    """Bilgisayarın Tailscale adresi (Tailscale çalışıyorsa), yoksa None."""
    ip = _route_ip("100.100.100.100")   # Tailscale'in kendi adresine giden yol Tailscale arayüzünden geçer
    if ip and _is_tailscale(ip) and ip != "100.100.100.100":
        return ip
    for ip in local_ip_addresses():
        if _is_tailscale(ip):
            return ip
    return None


_addr_cache = [0.0, None]   # [zaman, (adres, tailscale mi)]


def address_info():
    """(telefona girilecek tek adres, Tailscale adresi mi). Tailscale çalışıyorsa hep onun adresi gösterilir:
    aynı ağda da uzaktan da aynı adres geçerlidir. Panel sık çizildiği için 3 sn önbellekte tutulur."""
    now = time.monotonic()
    if _addr_cache[1] is not None and now - _addr_cache[0] < 3.0:
        return _addr_cache[1]
    port = state.server.port if state.server else PORT
    ts = tailscale_ip()
    info = (f"{ts}:{port}", True) if ts else (f"{local_ip_addresses()[0]}:{port}", False)
    _addr_cache[0], _addr_cache[1] = now, info
    return info


def server_address():
    """Telefona girilecek tek adres (Tailscale varsa onun adresi, yoksa varsayılan ağ arayüzü)."""
    return address_info()[0]


def _props():
    scene = bpy.context.scene
    return scene.kamera_kopru if scene else None


def ensure_camera(props):
    """Tabletin süreceği kamera. Sahnede yoksa (silinmiş, başka sahne) yeniden oluşturulur."""
    scene = bpy.context.scene
    cam = props.camera
    if cam is None or cam.type != 'CAMERA' or scene.objects.get(cam.name) is not cam:
        cam = bpy.data.objects.get(CAMERA_NAME)
        if cam is None or cam.type != 'CAMERA':
            cam = bpy.data.objects.new(CAMERA_NAME, bpy.data.cameras.new(CAMERA_NAME))
        if scene.objects.get(cam.name) is not cam:
            scene.collection.objects.link(cam)
        props.camera = cam
    if scene.camera is None or scene.objects.get(scene.camera.name) is None:
        scene.camera = cam
    return cam


def _bg_image(jpeg: bytes):
    """Görüntüyü geçici dosyaya yazıp Blender görüntüsünü yeniler.
    Dosya adı her Blender işlemine özeldir (aynı anda iki Blender açıksa çakışmasın).
    Yazılamazsa (dosya o an başka bir işlemce kilitli) yalnızca bu kare atlanır."""
    path = os.path.join(tempfile.gettempdir(), f"kamera_kopru_goruntu_{os.getpid()}.jpg")
    try:
        with open(path, "wb") as f:
            f.write(jpeg)
    except OSError:
        return bpy.data.images.get(BG_IMAGE_NAME)
    img = bpy.data.images.get(BG_IMAGE_NAME)
    if img is None:
        img = bpy.data.images.load(path, check_existing=False)
        img.name = BG_IMAGE_NAME
    else:
        if bpy.path.abspath(img.filepath) != path:
            img.filepath = path
        img.reload()
    return img


def _attach_background(cam, img, props):
    data = cam.data
    data.show_background_images = True
    bg = next((b for b in data.background_images if b.image is img), None)
    if bg is None:
        bg = data.background_images.new()
        bg.image = img
    bg.source = 'IMAGE'
    bg.display_depth = 'BACK'
    bg.frame_method = 'STRETCH'
    bg.alpha = props.feed_alpha
    bg.show_background_image = True


def apply_intrinsics(cam, intr):
    data = cam.data
    data.type = 'PERSP'
    data.sensor_fit = 'HORIZONTAL'
    data.sensor_width = SENSOR_WIDTH
    data.lens = lens_from_intrinsics(intr)
    data.shift_x, data.shift_y = shift_from_intrinsics(intr)
    r = bpy.context.scene.render
    w, h = int(intr["w"]), int(intr["h"])
    if r.resolution_x != w or r.resolution_y != h:
        r.resolution_x, r.resolution_y = w, h
        r.resolution_percentage = 100
    ax, ay = pixel_aspect_from_intrinsics(intr)
    if abs(r.pixel_aspect_x - ax) > 1e-4 or abs(r.pixel_aspect_y - ay) > 1e-4:
        r.pixel_aspect_x, r.pixel_aspect_y = ax, ay


def parse_frame(payload: bytes):
    """İkili kare: [1B tür=1][4B başlık uzunluğu][başlık JSON][JPEG]"""
    if len(payload) < 5 or payload[0] != 1:
        return None
    hlen = struct.unpack("!I", payload[1:5])[0]
    header = json.loads(payload[5:5 + hlen].decode("utf-8"))
    return header, payload[5 + hlen:]


def send_settings():
    if not state.server:
        return
    state.server.send_text(json.dumps({
        "type": "settings",
        "image_fps": IMAGE_FPS,
        "jpeg_quality": JPEG_QUALITY,
        "send_images": True,
    }))


# ---------------------------------------------------------------- olay işleme
def _handle_text(text):
    try:
        msg = json.loads(text)
    except ValueError:
        return
    kind = msg.get("type")
    if kind == "pose":
        state.latest_pose = (msg["t"], msg["q"])
        alignment.on_pose(msg["t"])
    elif kind in ("still", "moving"):
        hybrid.handle_text(msg)
    elif kind == "perf":
        device.on_perf(msg)          # cihaz zorlanıyorsa giden model hafifler
    elif kind == "hello":
        hybrid.reset()
        alignment.on_hello(msg.get("ar_session"))
        model = msg.get("model", "")
        state.device = (KNOWN_MODELS.get(model.upper()) or msg.get("name") or model
                        or msg.get("device", ""))
        device.apply_hello(msg)      # cihazın belleğine göre başlangıç sınırı
        if state.server:
            state.server.send_text(json.dumps({
                "type": "welcome", "server": "Blender", "addon": ADDON_VERSION,
                "protocol": PROTOCOL_VERSION,
            }))
        send_settings()
        scene_sync.reset_for_new_client()   # sahnedeki objeleri baştan gönder
        state.save_request_at = None
    elif kind == "add_paper":
        # Telefonda yeşil çerçeveli yeni kâğıt için "Ekle"
        if alignment.add_candidate(bpy.context.scene) is not None:
            hybrid.state.dirty_t = time.monotonic()   # ilk kâğıtta hizalama değişti: render yenilensin
            _redraw_views()
    elif kind == "save_request":
        # Telefonda "Tasarımı İncele": sahne telefonda saklanacak
        state.save_request_at = time.monotonic()
        state.save_info = "Telefon tasarımı kaydediyor…"
    elif kind == "saved":
        if msg.get("ok"):
            mb = float(msg.get("bytes", 0)) / 1e6
            state.save_info = f"Telefona kaydedildi: {msg.get('objects', 0)} obje, {mb:.0f} MB ({time.strftime('%H:%M')})"
        else:
            state.save_info = f"Telefona kaydedilemedi: {msg.get('error', '')}"
        _redraw_views()


SAVE_WAIT = 60.0   # telefonun kayıt isteği en çok bu kadar bekler (gönderim sürüyorsa)


def _save_tick(srv, scene):
    """Telefon kayıt istediyse ve her şey gönderildiyse sunum paketini yollar."""
    if state.save_request_at is None:
        return
    pkg, why = scene_sync.save_package(scene, BLENDER_TO_AR, alignment.paper_objects(scene))
    if pkg is None:
        if time.monotonic() - state.save_request_at < SAVE_WAIT:
            return
        pkg = {"type": "save", "error": why}
        state.save_info = f"Telefona kaydedilemedi: {why}"
    else:
        # o anki hizalama (kayıt uzayı -> telefonun ARCore dünyası). Telefon aynı ARCore oturumunda
        # (uygulama kapanmadan) sunumu bununla açar: objeler canlıdaki yerlerinde kalır.
        g = BLENDER_TO_AR @ alignment.state.W.inverted() @ AR_TO_BLENDER
        pkg["w"] = [round(g[r][c], 6) for r in range(4) for c in range(4)]
    srv.send_text(json.dumps(pkg))
    state.save_request_at = None


def process_events():
    """Kuyruğu boşaltır ve son durumu sahneye uygular. Zamanlayıcıdan çağrılır."""
    srv = state.server
    if srv is None:
        return
    got_pose = got_frame = False
    captures = []   # tablette deklanşöre basılarak gelen kareler
    while True:
        try:
            ev, data = srv.events.get_nowait()
        except Exception:
            break
        if ev == ws_server.EV_TEXT:
            _handle_text(data)
            got_pose = got_pose or state.latest_pose is not None
        elif ev == ws_server.EV_BINARY:
            try:
                parsed = parse_frame(data)
            except (ValueError, struct.error):
                parsed = None
            if parsed:
                state.latest_frame = parsed
                got_frame = True
                if parsed[0].get("capture"):
                    captures.append(parsed)
        elif ev == ws_server.EV_CONNECTED:
            state.status = "Bağlı"
            state.last_error = ""
            _redraw_views()
        elif ev == ws_server.EV_DISCONNECTED:
            state.status = "Tablet bekleniyor"
            state.device = ""
            hybrid.reset()
            _redraw_views()
        elif ev == ws_server.EV_ERROR:
            state.last_error = data
            _redraw_views()

    props = _props()
    if props is None:
        return

    _update_capture(captures)

    # kâğıtlar zemine yapışık (z = 0); saniyede bir denetlenir
    if time.monotonic() - state.last_snap >= 1.0:
        state.last_snap = time.monotonic()
        try:
            floor.snap_papers(bpy.context.scene)
            loop.update(bpy.context.scene)     # kâğıt sayısı tamamlandıysa dönüş
        except Exception:
            pass

    # A4 kâğıtla konumlama: kare arka planda incelenir, sonuç gelince hizalama (W) güncellenir
    scene = bpy.context.scene
    if got_frame:
        alignment.submit(*state.latest_frame)
    if alignment.tick(scene, bpy.context.view_layer.objects.active):
        hybrid.state.dirty_t = time.monotonic()   # tablet sabitse render yeni konumla yenilensin
        got_pose = got_pose or state.latest_pose is not None
    if alignment.state.changed:
        alignment.state.changed = False
        _redraw_views()
    for text in alignment.pop_notices():   # telefonda kısa yeşil yazı: "2. kâğıt eklendi"
        if state.status == "Bağlı":
            srv.send_text(json.dumps({"type": "notice", "text": text}))
    if alignment.state.candidate_dirty:     # telefonda yeşil çerçeve + "Ekle"
        alignment.state.candidate_dirty = False
        if state.status == "Bağlı":
            corners = alignment.candidate_corners()
            msg = {"type": "candidate"}
            if corners:
                msg["p"] = [round(c, 5) for v in corners for c in (BLENDER_TO_AR.to_3x3() @ v)]
            srv.send_text(json.dumps(msg))

    # Sahnedeki objeleri tablete gönder (kamera takibinden bağımsız)
    if state.status == "Bağlı":
        try:
            scene_sync.tick(srv, scene, alignment.blender_to_ar(BLENDER_TO_AR))
        except Exception as exc:
            state.last_error = f"Obje gönderimi: {type(exc).__name__}: {exc}"
        # Tablet sabitse Blender'ın gerçek görüntüsünü gönder (hibrit render)
        err = hybrid.tick(srv, scene, alignment.ar_to_blender(AR_TO_BLENDER))
        if err:
            state.last_error = err
        _save_tick(srv, scene)

    if not (got_pose or got_frame):
        return

    cam = ensure_camera(props)
    if got_frame:
        header, jpeg = state.latest_frame
        intr = header.get("intr")
        if intr:
            apply_intrinsics(cam, intr)
        if jpeg:
            img = _bg_image(jpeg)
            if img is not None:
                _attach_background(cam, img, props)

    pose = state.latest_pose
    if pose is None and got_frame and "pose" in state.latest_frame[0]:
        p = state.latest_frame[0]["pose"]
        pose = (p["t"], p["q"])
    if pose:
        cam.matrix_world = world_camera_matrix(pose[0], pose[1])
    _redraw_views()


PENDING_TEXT = "UYARI: Danışan fotoğraf çekti. Kaydetmek için dosyayı kaydedin ({} fotoğraf bekliyor)"


def flush_pending(blend_path):
    """Dosya kaydedilmek üzere: bekleyen fotoğrafları klasöre yaz (bağlantı kapalı olsa da).
    Kayıttan ÖNCE yapılır ki fotoğraf kameraları ve liste de aynı kayda girsin."""
    _update_capture([], blend_path)


def _update_capture(captures, blend_path=None):
    """Tabletten gelen fotoğrafları kaydeder. Dosya hiç kaydedilmemişse fotoğrafın konacağı
    klasör yoktur: fotoğraflar bellekte bekler, tasarımcı uyarılır, dosya kaydedilince
    hepsi klasöre yazılıp bellekten silinir."""
    from . import photos
    before = len(state.pending_captures)
    state.pending_captures.extend(captures)
    if state.pending_captures and photos.photo_folder(blend_path) is not None:
        for frame in state.pending_captures:
            error = photos.capture(bpy.context.scene, frame, blend_path)
            if error:
                state.last_error = f"Tabletten gelen fotoğraf kaydedilemedi: {error}"
        state.pending_captures.clear()
        _redraw_views()
    if len(state.pending_captures) != before:
        _set_status_bar(PENDING_TEXT.format(len(state.pending_captures)) if state.pending_captures else None)
        _redraw_views()


def clear_pending():
    """Başka dosya açıldı: bekleyen fotoğraflar o dosyaya ait değil, atılır."""
    if state.pending_captures:
        state.pending_captures.clear()
        _set_status_bar(None)


def _set_status_bar(text):
    """Blender'ın alt durum çubuğuna yazı (None: normale döner). Panel kapalıyken de görünsün diye."""
    wm = bpy.context.window_manager
    if not wm:
        return
    for win in wm.windows:
        try:
            win.workspace.status_text_set_internal(text)
        except Exception:
            pass


def _redraw_views():
    wm = bpy.context.window_manager
    if not wm:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _timer():
    try:
        process_events()
    except Exception as exc:  # zamanlayıcı asla ölmemeli
        state.last_error = f"{type(exc).__name__}: {exc}"
    if state.server is None:
        state.timer_on = False
        return None
    # Telefon bağlıyken saniyede 60 tur; beklerken 10 tur yeter (bağlantı en çok 0,1 sn geç fark edilir)
    return 1.0 / 60.0 if state.status == "Bağlı" else IDLE_INTERVAL


# ---------------------------------------------------------------- başlat / durdur
def start(port=PORT):
    stop()
    srv = ws_server.Server(port)
    srv.start()
    state.server = srv
    state.status = "Tablet bekleniyor"
    state.last_error = ""
    hybrid.reset()
    if not state.timer_on:
        bpy.app.timers.register(_timer, first_interval=0.0, persistent=True)
        state.timer_on = True


def stop():
    if state.server:
        state.server.stop()
    state.server = None
    hybrid.reset()
    hybrid.state.watching = False   # etkinlik izleyici kendini kapatır
    scene_sync.environment.shutdown()   # arka planda ortam hesaplayan Blender varsa kapat
    alignment.shutdown()                # kâğıt bulma iş parçacığı
    state.status = "Kapalı"
    state.device = ""
    if state.timer_on and bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    state.timer_on = False
