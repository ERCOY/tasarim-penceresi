"""Hibrit render: müşteri tableti sabit tutunca Blender o açıdan EEVEE ile gerçek görüntüyü üretir
ve tablete gönderir (gölge, ışık geçirgenliği, her türlü düğüm Blender'daki gibi görünür).
Tablet hareket edince görüntü yumuşakça kaybolur, tabletin kendi çizdiği obje görünür.

Akış
----
* Tablet ~0,5 sn sabit durunca {"type":"still","id":n,"view":[16],"proj":[16],"w":W,"h":H} yollar.
  view/proj: tabletin ekrana çizerken kullandığı ARCore görünüm/izdüşüm matrisleri (sütun sıralı).
  Hareket edince {"type":"moving","id":n} yollar.
* Blender, tasarımcı fare/klavyeyi ~1 sn kullanmıyorsa ve sahne değişikliği durulmuşsa render alır:
  önce hızlı önizleme, sonra asıl görüntü. Render sırasında Blender kısa süre bekler (EEVEE ekran
  kartını arayüzle paylaşır), bu yüzden tasarımcı çalışırken render alınmaz.
* Tablet sabitken sahne değişirse (şekil, malzeme, ışık...) görüntü kendiliğinden yenilenir.

İkili tür 13 (Blender -> tablet): [13][4B başlık uzunluğu][başlık JSON][görüntü]
    başlık: {"id": istek no, "stage": aşama, "final": bool, "w": genişlik, "h": yükseklik, "fmt": "webp"}
    Görüntü saydam arka planlıdır (gerçek oda tablette arkada canlı kalır), renkler sahnenin
    renk yönetimiyle (AgX, pozlama) işlenmiş sRGB'dir.
"""

import json
import os
import struct
import tempfile
import time

import bpy
from mathutils import Matrix

SKIP_PREFIX = "KameraKopru_"
RENDER_CAMERA = "KameraKopru_Render"
IDLE_SECONDS = 1.0          # tasarımcı bu kadar süre fare/klavye kullanmazsa render alınır
SETTLE_SECONDS = 0.6        # sahne değişikliğinden sonra bu kadar beklenir
MAX_QUEUED = 1_500_000      # ağ kuyruğu doluysa (obje gönderimi sürüyor) bekle
STAGES = [(2, 50), (16, 75)]   # (örnek sayısı, çözünürlük yüzdesi): önizleme, asıl görüntü


class _State:
    def __init__(self):
        self.request = None         # dict: id, view, proj, w, h
        self.next_stage = 0
        self.dirty_t = 0.0          # son sahne değişikliği
        self.rendered_t = 0.0       # son render bitişi
        self.ignore_until = 0.0     # kendi render ayarlarımızın yarattığı güncellemeleri yok say
        self.last_input = 0.0
        self.watching = False
        self.rendering = False
        self.last_info = ""


state = _State()


def reset():
    state.request = None
    state.next_stage = 0


# ---------------------------------------------------------------- tabletten gelenler
def handle_text(msg):
    kind = msg.get("type")
    if kind == "still":
        try:
            req = {"id": int(msg["id"]), "view": [float(v) for v in msg["view"]],
                   "proj": [float(v) for v in msg["proj"]], "w": int(msg["w"]), "h": int(msg["h"])}
        except (KeyError, TypeError, ValueError):
            return
        if len(req["view"]) == 16 and len(req["proj"]) == 16 and req["w"] > 0 and req["h"] > 0:
            state.request = req
            state.next_stage = 0
    elif kind == "moving":
        if state.request and int(msg.get("id", -1)) == state.request["id"]:
            state.request = None


# ---------------------------------------------------------------- sahne değişikliği / tasarımcı etkinliği
def on_depsgraph_update(scene, depsgraph):
    if state.rendering or time.monotonic() < state.ignore_until:
        return
    for upd in depsgraph.updates:
        idb = upd.id
        if isinstance(idb, bpy.types.Scene):
            continue
        orig = getattr(idb, "original", idb)
        if getattr(orig, "name", "").startswith(SKIP_PREFIX):
            continue
        state.dirty_t = time.monotonic()
        return


def note_input():
    state.last_input = time.monotonic()


# ---------------------------------------------------------------- matris dönüşümleri
def _col_major(v):
    return Matrix([[v[c * 4 + r] for c in range(4)] for r in range(4)])


def camera_from_request(req, ar_to_blender):
    """(Blender dünya matrisi, lens, shift_x, shift_y): sensör genişliği 36 mm, büyük kenara sığdırma."""
    world = ar_to_blender @ _col_major(req["view"]).inverted()
    p = req["proj"]
    p00, p11, p02, p12 = p[0], p[5], p[8], p[9]
    w, h = req["w"], req["h"]
    sensor = 36.0
    if w >= h:
        lens = p00 * sensor / 2.0
        sx = p02 / 2.0
        sy = p12 / 2.0 * h / w
    else:   # dikey ekranda büyük kenar yükseklik
        lens = p11 * sensor / 2.0
        sx = p02 / 2.0 * w / h
        sy = p12 / 2.0
    return world, lens, sx, sy


def _render_camera(scene):
    cam = bpy.data.objects.get(RENDER_CAMERA)
    if cam is None or cam.type != 'CAMERA':
        cam = bpy.data.objects.new(RENDER_CAMERA, bpy.data.cameras.new(RENDER_CAMERA))
    if scene.objects.get(cam.name) is not cam:
        scene.collection.objects.link(cam)
    cam.hide_viewport = True
    cam.hide_select = True
    return cam


# ---------------------------------------------------------------- render
def _render(scene, req, samples, pct, ar_to_blender):
    """EEVEE ile render alır; sahnenin render ayarlarını sonra eski hâline getirir. Dönen: webp baytları."""
    cam = _render_camera(scene)
    world, lens, sx, sy = camera_from_request(req, ar_to_blender)
    cam.matrix_world = world
    d = cam.data
    d.type = 'PERSP'
    d.sensor_fit = 'AUTO'
    d.sensor_width = 36.0
    d.lens = lens
    d.shift_x, d.shift_y = sx, sy
    d.clip_start = 0.05
    d.clip_end = max(d.clip_end, 500.0)

    r = scene.render
    im = r.image_settings
    ee = scene.eevee
    saved = {
        "camera": scene.camera, "engine": r.engine, "rx": r.resolution_x, "ry": r.resolution_y,
        "pct": r.resolution_percentage, "pax": r.pixel_aspect_x, "pay": r.pixel_aspect_y,
        "film": r.film_transparent, "border": r.use_border, "seq": r.use_sequencer,
        "fmt": im.file_format, "cmode": im.color_mode, "q": im.quality,
        "samples": ee.taa_render_samples,
    }
    path = os.path.join(tempfile.gettempdir(), f"kamera_kopru_render_{os.getpid()}.webp")
    state.rendering = True
    # Tablet, ekranda görünen objeleri gösterir; render da aynısını göstersin. Render'ı kapalı
    # (kamera simgesi) ama ekranda görünen objeler bu render için açılır, sonra geri alınır.
    unhidden = []
    hidden = []   # kâğıtlar ve Zemin (yalnız tasarımcı görür) bu render'da gizlenir
    try:
        from . import floor
        vl = bpy.context.view_layer
        for o in scene.objects:
            if floor.designer_only(o):
                if not o.hide_render:
                    o.hide_render = True
                    hidden.append(o)
            elif o.hide_render and not o.name.startswith(SKIP_PREFIX) and o.visible_get(view_layer=vl):
                o.hide_render = False
                unhidden.append(o)
    except Exception:
        pass
    try:
        scene.camera = cam
        r.engine = 'BLENDER_EEVEE'
        r.resolution_x, r.resolution_y = req["w"], req["h"]
        r.resolution_percentage = pct
        r.pixel_aspect_x = r.pixel_aspect_y = 1.0
        r.film_transparent = True
        r.use_border = False
        r.use_sequencer = False
        ee.taa_render_samples = samples
        bpy.ops.render.render(write_still=False)
        im.file_format = 'WEBP'
        im.color_mode = 'RGBA'
        im.quality = 85
        res = bpy.data.images.get("Render Result")
        if res is None:
            return None
        res.save_render(path, scene=scene)
        with open(path, "rb") as f:
            return f.read()
    finally:
        scene.camera = saved["camera"]
        r.engine = saved["engine"]
        r.resolution_x, r.resolution_y = saved["rx"], saved["ry"]
        r.resolution_percentage = saved["pct"]
        r.pixel_aspect_x, r.pixel_aspect_y = saved["pax"], saved["pay"]
        r.film_transparent = saved["film"]
        r.use_border = saved["border"]
        r.use_sequencer = saved["seq"]
        im.file_format = saved["fmt"]
        im.color_mode = saved["cmode"]
        im.quality = saved["q"]
        ee.taa_render_samples = saved["samples"]
        for o in unhidden:
            try:
                o.hide_render = True
            except ReferenceError:
                pass
        for o in hidden:
            try:
                o.hide_render = False
            except ReferenceError:
                pass
        state.rendering = False
        state.ignore_until = time.monotonic() + 0.3
        try:
            os.remove(path)
        except OSError:
            pass


def render_message(req_id, stage, final, w, h, data):
    header = json.dumps({"id": req_id, "stage": stage, "final": final, "w": w, "h": h,
                         "fmt": "webp"}).encode("utf-8")
    return b"\x0d" + struct.pack("!I", len(header)) + header + data


def tick(server, scene, ar_to_blender):
    """Ana zamanlayıcıdan çağrılır. Gerekirse BİR render aşaması yapar. Hata metni ya da "" döner."""
    req = state.request
    if req is None:
        return ""
    now = time.monotonic()
    if state.dirty_t > state.rendered_t and state.next_stage > 0:
        state.next_stage = 0                      # sahne değişti: baştan (önce önizleme)
    if state.next_stage >= len(STAGES):
        return ""
    if now - state.dirty_t < SETTLE_SECONDS:
        return ""
    if state.watching and now - state.last_input < IDLE_SECONDS:
        return ""
    if server.queued_bytes() > MAX_QUEUED:
        return ""
    samples, pct = STAGES[state.next_stage]
    stage = state.next_stage
    t0 = time.perf_counter()
    try:
        data = _render(scene, req, samples, pct, ar_to_blender)
    except Exception as exc:
        state.request = None
        return f"Render: {type(exc).__name__}: {exc}"
    dt = time.perf_counter() - t0
    state.rendered_t = now if state.dirty_t > now else time.monotonic()
    if not data:
        state.request = None
        return "Render sonucu alınamadı"
    if state.request is not req:                  # render sırasında tablet hareket etti
        return ""
    w = max(1, req["w"] * pct // 100)
    h = max(1, req["h"] * pct // 100)
    final = stage == len(STAGES) - 1
    server.send_binary(render_message(req["id"], stage, final, w, h, data), key="render")
    state.next_stage = stage + 1
    state.last_info = f"{w}x{h}, {samples} örnek, {dt:.1f} sn, {len(data) / 1e3:.0f} KB"
    return ""
