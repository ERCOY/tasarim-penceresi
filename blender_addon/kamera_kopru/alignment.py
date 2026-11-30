"""Konumlama: tablet dünyasını Blender sahnesine A4 kâğıtlarla oturtur.

Blender dünyası = W · AR_TO_BLENDER · ARCore. W yalnızca Z ekseni etrafında dönüş + öteleme
(yerçekimini ARCore zaten bilir). Hizalama yokken W = birim: tabletin açıldığı yer (0, 0, 0).

Kâğıtlar
--------
Kâğıtlar telefonda yeşil çerçeve + "Ekle" ile sahneye eklenir (ilki de; ilk kâğıt 0,0,0). Her odaya
bir tane olabilir (özel özellik "kamera_kopru_a4"). Bu objeler tablette de görünür (gözle kontrol);
gizlenseler de hizalamada kullanılırlar. Nesnenin koyu köşesi, gerçek kâğıttaki işaretli (dolu)
köşedir.

Akış
----
Her tablet karesi (JPEG + o anki poz + mercek) arka plan iş parçacığında paper.detect'e gider.
Bulunan kâğıt hangi Blender kâğıdıysa (ilk hizalamada: tek kâğıt ya da seçili kâğıt; sonra:
W ile beklenen yere en yakın kâğıt) W, gerçek kâğıt o kâğıdın üstüne gelecek biçimde hesaplanır.
Birkaç ardışık karenin tutarlı sonucu ortalanır ve uygulanır; kâğıt her göründüğünde ölçülür.
Yeni kâğıt: hizalıyken hiçbir Blender kâğıdına yakın olmayan (NEW_PAPER_DIST) kâğıt hizalamayı
değiştirmez. Paneldeki "Kâğıt sayısı"na ulaşılmadıysa yeri ölçülür, telefonda yeşil çerçeve ve "Ekle" çıkar;
basılınca o yere A4 nesnesi eklenir, telefona "2. kâğıt eklendi" mesajı gider.
Sabitlik: ilk hizalama daha çok kareyle (FIRST_*) yapılır, sonra sahne yerinde kalır. Küçük
farklar (HOLD_*: 3 cm / 1°) uygulanmaz (titreme olmaz); yalnız biriken gerçek kayma (gezintiden dönüş,
başka odanın kâğıdı) düzeltilir, o da bir anda değil GLIDE_TIME içinde kâğıdın olduğu yerde düz bir
çizgiyle kayarak.
"""

import math
import threading
import time
from collections import deque

import bpy
from mathutils import Matrix, Vector

from . import paper

PROP = "kamera_kopru_a4"
ID_PROP = "kamera_kopru_id"
A4_NAME = "A4 Kâğıt"
MAT_PAPER = "Tasarım Penceresi A4"
MAT_MARK = "Tasarım Penceresi A4 İşaret"
MARK_SIZE = 0.04                # Blender kâğıdındaki koyu köşe karesi (m)

DETECT_INTERVAL = 0.33          # en sık bu aralıkla bir kare incelenir (sn): saniyede ~3 kare, işlemci yükü az
MAX_DIST = 3.0                  # kâğıda bundan uzaktan bakılırsa kullanılmaz (m)
MIN_ELEV = 12.0                 # kâğıda en az bu açıyla (yataydan) bakılmalı (derece)
GOOD_ELEV = 20.0                # bundan dik bakışlar (ve kâğıdın kendi kenarı) "iyi": yeterince varsa yalnız onlar ortalanır
MIN_PX = 60                     # kâğıdın uzun kenarı görüntüde en az bu kadar piksel
MAX_DZ = 0.15                   # hizalıyken kâğıt Blender'daki A4'ten bu kadar yüksek/alçak görünürse başka bir şeydir (m)
WINDOW = 2.0                    # ortalama için son kaç saniyenin sonuçları
MIN_SAMPLES = 4                 # tek karenin yön gürültüsü ~0,2-0,4°: en az 4 sonuç ortalanır
MAX_SPREAD_POS = 0.03           # ortalanan sonuçlar bundan fazla dağınıksa bekle (m)
MAX_SPREAD_YAW = 1.0            # (derece)
FIRST_WINDOW = 3.0              # ilk hizalama: daha uzun pencere ...
FIRST_SAMPLES = 6               # ... ve daha çok sonuç (ilk oturtma sonra uzun süre kalır)
HOLD_POS = 0.03                 # hizalıyken kâğıdın yerinde bundan az fark uygulanmaz (titreme olmasın) (m)
HOLD_YAW = 1.0                  # (derece)
GLIDE_TIME = 1.0                # düzeltme bu sürede yavaşça uygulanır (sn)
GLIDE_STEP = 0.1                # kayma adımları arası (sn): tablete giden güncelleme az olsun
SEEN_HOLD = 1.0                 # "görülüyor" yazısı son görüşten sonra bu kadar kalır (sn)
NEW_PAPER_DIST = 2.0            # hizalıyken her Blender kâğıdından bu kadar uzakta görülen kâğıt "yeni kâğıt"tır (m)
CANDIDATE_HOLD = 4.0            # telefondaki yeni kâğıt çerçevesi kâğıt görülmeyince bu kadar sonra kalkar (sn)


class _State:
    def __init__(self):
        self.W = Matrix.Identity(4)
        self.aligned = False
        self.paper_name = ""        # son hizalamanın kâğıdı
        self.aligned_at = 0.0
        self.seen_at = 0.0
        self.seen_name = ""
        self.note = ""              # panelde kısa açıklama (ör. "Hangi kâğıt? Başlangıç kâğıdını seçin")
        self.window = deque()       # (zaman, kâğıt adı, yaw, öteleme, aday türü, iyi mi, ham kâğıt merkezi)
        self.changed = False
        self.glide = None           # yavaş düzeltme: (başlangıç zamanı, eski W, yeni W, ham kâğıt noktası)
        self.glide_step_at = 0.0
        self.check_session = False  # yeniden bağlandı: ilk poza bakılacak
        self.ar_session = None      # telefonun ARCore oturum kimliği (hello "ar_session")
        self.last_dist = 0.0        # son pozun başlangıç noktasına uzaklığı
        # Blender'da karşılığı olmayan kâğıt: hizalamayı değiştirmez; kâğıt sayısı dolmadıysa eklenir
        self.new_window = deque()   # (zaman, Blender'daki merkez, Blender'daki yön, iyi mi)
        self.notices = []           # telefona gidecek kısa mesajlar
        self.candidate = None       # telefonda çerçevesi gösterilen yeni kâğıt: {raw, raw_yaw, seen}
        self.candidate_dirty = False
        self.force_changed = False  # panel yeniden çizilsin (kâğıt eklendi)
        # iş parçacığı
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.pending = None         # (başlık, jpeg)
        self.results = []           # [(zaman, [tespitler])]
        self.thread = None
        self.stop = False
        self.last_submit = 0.0
        self.error = paper.CV_ERROR


state = _State()


# ---------------------------------------------------------------- dönüşümler
def blender_to_ar(base):
    """base = sync.BLENDER_TO_AR. Objeleri tablete gönderirken kullanılır."""
    return base @ state.W.inverted()


def ar_to_blender(base):
    """base = sync.AR_TO_BLENDER."""
    return state.W @ base


def _yaw_of(m):
    x = m.to_3x3() @ Vector((1.0, 0.0, 0.0))
    return math.atan2(x.y, x.x)


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def make_w(yaw, t):
    return Matrix.Translation(t) @ Matrix.Rotation(yaw, 4, 'Z')


# ---------------------------------------------------------------- Blender kâğıtları
def paper_objects(scene):
    return [o for o in scene.objects if o.get(PROP)]


def _material(name, color):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat.diffuse_color = color
        try:
            mat.use_nodes = True
            bsdf = mat.node_tree.nodes.get("Principled BSDF")
            if bsdf is not None:
                bsdf.inputs["Base Color"].default_value = color
                bsdf.inputs["Roughness"].default_value = 0.8
        except Exception:
            pass
    return mat


def create_paper(context):
    """3B imlecin olduğu yere A4 kâğıdı (uzun kenar +Y, koyu köşe sol üstte) koyar ve seçer."""
    obj = _make_paper(context.collection or context.scene.collection, context.scene.cursor.location.copy())
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    return obj


def _make_paper(collection, location, name=A4_NAME, yaw=0.0):
    w2, h2, m = paper.A4_W / 2, paper.A4_H / 2, MARK_SIZE
    z = 0.0005   # koyu kare kâğıdın 0,5 mm üstünde (üst üste binip titreşmesin)
    verts = [(-w2, -h2, 0), (w2, -h2, 0), (w2, h2, 0), (-w2, h2, 0),
             (-w2, h2 - m, z), (-w2 + m, h2 - m, z), (-w2 + m, h2, z), (-w2, h2, z)]
    mesh = bpy.data.meshes.new(A4_NAME)
    mesh.from_pydata(verts, [], [(0, 1, 2, 3), (4, 5, 6, 7)])
    mesh.materials.append(_material(MAT_PAPER, (0.9, 0.9, 0.9, 1.0)))
    mesh.materials.append(_material(MAT_MARK, (0.25, 0.02, 0.06, 1.0)))
    mesh.polygons[1].material_index = 1
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj[PROP] = 1
    import uuid
    obj[ID_PROP] = uuid.uuid4().hex[:12]   # aynı adla yeniden eklenen kâğıt başka kâğıt sayılır
    obj.location = location
    obj.rotation_euler = (0.0, 0.0, yaw)
    obj.lock_rotation = (True, True, False)      # yalnız Z etrafında döner (kâğıt yatay yatar)
    obj.lock_location = (False, False, True)     # zeminde kalır (z = 0), yalnız zemin üzerinde kayar
    obj.lock_scale = (True, True, True)          # gerçek boyu sabit
    collection.objects.link(obj)
    return obj


# ---------------------------------------------------------------- arka plan iş parçacığı
def _worker():
    st = state
    while not st.stop:
        st.event.wait(0.5)
        st.event.clear()
        with st.lock:
            job, st.pending = st.pending, None
        if job is None or st.stop:
            continue
        header, jpeg = job
        try:
            dets = paper.detect(jpeg, header)
        except Exception as exc:
            dets = []
            st.error = f"Kâğıt bulma: {type(exc).__name__}: {exc}"
        with st.lock:
            st.results.append((time.monotonic(), dets))
            del st.results[:-5]


def submit(header, jpeg):
    """Yeni tablet karesi (ana iş parçacığından). Aralığı kısa ise atlanır."""
    st = state
    if paper.cv2 is None or not jpeg or "intr" not in header or "pose" not in header:
        return
    now = time.monotonic()
    if now - st.last_submit < DETECT_INTERVAL:
        return
    st.last_submit = now
    if st.thread is None or not st.thread.is_alive():
        st.stop = False
        st.thread = threading.Thread(target=_worker, name="KameraKopru-Kagit", daemon=True)
        st.thread.start()
    with st.lock:
        st.pending = (header, jpeg)
    st.event.set()


def shutdown():
    state.stop = True
    state.event.set()
    state.thread = None


# ---------------------------------------------------------------- eşleştirme ve W
def _choose_paper(objs, det_center_world, aligned, active):
    """Bulunan kâğıdın hangi Blender kâğıdı olduğu. (obje | None, not)."""
    if not objs:
        return None, "Sahnede A4 kâğıdı yok"
    if not aligned:
        if len(objs) == 1:
            return objs[0], ""
        if active is not None and active in objs:
            return active, ""
        return None, "Hangi kâğıt? Başlangıç kâğıdını seçin"
    d = sorted((((o.matrix_world.translation - det_center_world).length, i) for i, o in enumerate(objs)))
    if d[0][0] > NEW_PAPER_DIST:
        return None, "new"          # hiçbir Blender kâğıdına yakın değil: başka bir gerçek kâğıt
    if len(d) > 1 and d[0][0] > 0.5 * d[1][0]:
        return None, "Hangi kâğıt olduğu anlaşılamadı"
    return objs[d[0][1]], ""


def _handle(scene, det, now, active):
    st = state
    if det["dist"] > MAX_DIST or det["elev"] < MIN_ELEV or det["px"] < MIN_PX:
        return ""   # uzak / çok yatık: sessizce yok say
    raw = Vector(det["center"].tolist())
    world = st.W @ raw
    objs = paper_objects(scene)
    st.seen_at, st.seen_name = now, ""
    if not objs:
        # Sahnede hiç kâğıt yok: ilk kâğıt da telefonda çerçeve + "Ekle" ile eklenir, Blender'da 0,0,0'a
        return _new_paper(scene, det, world, now, objs)
    target, note = _choose_paper(objs, world, st.aligned, active)
    if note == "new":
        return _new_paper(scene, det, world, now, objs)
    if target is None:
        return note
    if st.aligned and abs(world.z - target.matrix_world.translation.z) > MAX_DZ:
        return ""   # zeminden belirgin yüksek/alçak dörtgen (yatak, masa üstündeki bir şey): kâğıt değil
    st.seen_name = target.name
    t_yaw = _yaw_of(target.matrix_world)
    yaw = det["yaw"]
    if not det["sure"]:
        if not st.aligned:
            return "Kâğıdın işaretli köşesi görülemedi"
        w_yaw = _yaw_of(st.W)   # iki yönden beklenene yakın olanı
        if abs(_wrap(w_yaw + det["yaw_alt"] - t_yaw)) < abs(_wrap(w_yaw + yaw - t_yaw)):
            yaw = det["yaw_alt"]
    elif (st.aligned and len(objs) > 1
          and abs(math.degrees(_wrap(_yaw_of(st.W) + yaw - t_yaw))) > 60.0):
        # Beklenenden çok farklı yön: büyük ihtimalle başka bir kâğıt (en yakın sanılan değil)
        return "Hangi kâğıt olduğu anlaşılamadı"
    w_yaw = _wrap(t_yaw - yaw)
    rot = Matrix.Rotation(w_yaw, 3, 'Z')
    t = target.matrix_world.translation - rot @ raw
    if st.window and st.window[-1][1] != target.name:
        st.window.clear()
    good = det.get("kind", 0) == 0 and det["elev"] >= GOOD_ELEV
    st.window.append((now, target.name, w_yaw, t, det.get("kind", 0), good, raw))
    return ""


def paper_count(scene):
    """Panelde girilen referans kâğıt sayısı."""
    props = getattr(scene, "kamera_kopru", None)
    return max(1, int(getattr(props, "paper_count", 1) or 1))


def _new_paper(scene, det, world, now, objs):
    """Hizalıyken Blender'da karşılığı olmayan kâğıt: hizalamaya dokunulmaz. Kâğıt sayısı
    dolmadıysa yeri ölçülür; tutarlı ölçüm telefonda yeşil çerçeve + "Ekle" olur, eklenmesini
    telefondaki kişi onaylar (aynı kâğıdın takip kayması yüzünden ikinci kez eklenmesine karşı)."""
    st = state
    if len(objs) >= paper_count(scene):
        st.new_window.clear()
        _set_candidate(None)
        return ""   # bütün referans kâğıtlar eklendi: yenisi eklenmez
    if objs:
        near = min(objs, key=lambda o: (o.matrix_world.translation - world).length)
        if abs(world.z - near.matrix_world.translation.z) > MAX_DZ:
            return ""   # zeminden belirgin yüksek/alçak dörtgen: kâğıt değil
    st.seen_name = "yeni kâğıt"
    if not det["sure"]:
        return "Yeni kâğıdın işaretli köşesi görülemedi"   # yönü (180°) belirsiz: eklenmez
    raw = Vector(det["center"].tolist())
    raw_yaw = det["yaw"]
    good = det.get("kind", 0) == 0 and det["elev"] >= GOOD_ELEV
    c = st.candidate
    if c is not None and (c["raw"] - raw).length < 0.3:
        c["seen"] = now             # telefondaki çerçeve kâğıt göründükçe kalır
    if st.new_window and (st.new_window[-1][1] - raw).length > 0.3:
        st.new_window.clear()       # başka bir kâğıt
    st.new_window.append((now, raw, raw_yaw, good))
    while st.new_window and now - st.new_window[0][0] > WINDOW:
        st.new_window.popleft()
    use = [w for w in st.new_window if w[3]]
    if len(use) < MIN_SAMPLES:
        use = list(st.new_window)
    if len(use) < MIN_SAMPLES:
        return ""
    yaws = [w[2] for w in use]
    ref = yaws[-1]
    mean_yaw = _wrap(ref + sum(_wrap(y - ref) for y in yaws) / len(yaws))
    pts = [w[1] for w in use]
    center = sum(pts, Vector()) / len(pts)
    if (max(abs(math.degrees(_wrap(y - mean_yaw))) for y in yaws) > MAX_SPREAD_YAW
            or max((p - center).length for p in pts) > MAX_SPREAD_POS):
        return ""
    # Tutarlı ölçüm: telefonda yeşil çerçeve + "Ekle". Ham dünyada (ARCore) tutulur: çerçeve
    # hizalama değişse de gerçek kâğıdın üstünde kalır. Belirgin değişmediyse yeniden gönderilmez.
    if (c is None or (c["raw"] - center).length > 0.02
            or abs(math.degrees(_wrap(c["raw_yaw"] - mean_yaw))) > 0.5):
        _set_candidate({"raw": center, "raw_yaw": mean_yaw, "seen": now})
    return ""


def _set_candidate(c):
    st = state
    if c is None and st.candidate is None:
        return
    st.candidate = c
    st.candidate_dirty = True
    st.force_changed = True


def candidate_corners():
    """Telefondaki çerçeve: aday kâğıdın 4 köşesi ham dünyada (AR_TO_BLENDER · ARCore); yoksa None."""
    c = state.candidate
    if c is None:
        return None
    rot = Matrix.Rotation(c["raw_yaw"], 3, 'Z')
    return [c["raw"] + rot @ Vector((float(q[0]), float(q[1]), 0.0)) for q in paper.Q]


def add_candidate(scene):
    """Telefonda "Ekle": aday kâğıt o anki hizalamayla Blender'daki yerine A4 nesnesi olarak eklenir
    (ilk kâğıdın koleksiyonuna, seçim değiştirilmeden). Sahnede hiç kâğıt yoksa ilk kâğıt
    Blender'da 0,0,0'a (uzun kenar +Y) konur ve sahne hemen ona hizalanır. Eklenen obje ya da None."""
    from . import loop
    st = state
    c = st.candidate
    if c is not None and c.get("paper"):
        return loop.readd(scene)    # dönüşte kâğıdın ikinci ölçümü (yeni kâğıt oluşmaz)
    objs = paper_objects(scene)
    if c is not None and not objs:
        obj = _make_paper(scene.collection, Vector((0.0, 0.0, 0.0)), A4_NAME, 0.0)
        loop.record(obj.name, c["raw"], c["raw_yaw"], first=True)   # ilk kâğıt: eski ölçümler atılır
        w_yaw = _wrap(-c["raw_yaw"])
        st.W = make_w(w_yaw, -(Matrix.Rotation(w_yaw, 3, 'Z') @ c["raw"]))
        st.glide = None
        st.aligned = True
        st.paper_name, st.aligned_at = obj.name, time.monotonic()
        st.window.clear()
        st.new_window.clear()
        _set_candidate(None)
        st.notices.append("1. kâğıt eklendi")
        st.changed = True
        return obj
    if c is None or not st.aligned or not objs or len(objs) >= paper_count(scene):
        _set_candidate(None)
        return None
    names = {o.name for o in bpy.data.objects}
    k = 2
    while f"{A4_NAME} {k}" in names:
        k += 1
    coll = objs[0].users_collection[0] if objs[0].users_collection else scene.collection
    loc = st.W @ c["raw"]
    loc.z = 0.0   # kâğıtlar zemine yapışık; hepsi aynı yükseklikte (z = 0)
    obj = _make_paper(coll, loc, f"{A4_NAME} {k}", _wrap(_yaw_of(st.W) + c["raw_yaw"]))
    loop.record(obj.name, c["raw"], c["raw_yaw"], new_paper=True)
    st.new_window.clear()
    _set_candidate(None)
    st.notices.append(f"{len(objs) + 1}. kâğıt eklendi")
    st.changed = True
    loop.update(scene)              # son kâğıt eklendiyse dönüş başlar ("3. kâğıdı tekrar ekleyin")
    return obj


def pop_notices():
    """Telefonda gösterilecek kısa mesajlar ("2. kâğıt eklendi")."""
    out, state.notices = state.notices, []
    return out


def _try_apply(now):
    st = state
    window = WINDOW if st.aligned else FIRST_WINDOW
    need = MIN_SAMPLES if st.aligned else FIRST_SAMPLES
    while st.window and now - st.window[0][0] > window:
        st.window.popleft()
    if len(st.window) < need:
        return False
    # En hassas sonuçlar önce: kâğıdın kendi kenarı + dik bakış; yoksa kenar; yoksa hepsi
    use = [w for w in st.window if w[5]]
    if len(use) < need:
        use = [w for w in st.window if w[4] == 0]
    if len(use) < need:
        use = list(st.window)
    yaws = [w[2] for w in use]
    ref = yaws[-1]
    yaw = ref + sum(_wrap(y - ref) for y in yaws) / len(yaws)
    ts = [w[3] for w in use]
    t = sum(ts, Vector()) / len(ts)
    # Dağınıklık ve değişim kâğıdın olduğu yerde ölçülür (W'nin ötelemesi tabletin açıldığı yere göredir;
    # oradan ölçülse küçük yön farkları kâğıttan metrelerce uzakta büyük görünür)
    raw_ref = use[-1][6]
    pts = [Matrix.Rotation(y, 3, 'Z') @ raw_ref + v for y, v in zip(yaws, ts)]
    pmean = sum(pts, Vector()) / len(pts)
    if (max(abs(math.degrees(_wrap(y - yaw))) for y in yaws) > MAX_SPREAD_YAW
            or max((p - pmean).length for p in pts) > MAX_SPREAD_POS):
        st.window.popleft()   # tutarsız (ARCore o an düzeltme yapıyor olabilir): en eskiyi at, bekle
        return False
    name = st.window[-1][1]
    new_w = make_w(_wrap(yaw), t)
    if not st.aligned:
        st.W = new_w                # ilk hizalama: hemen
        st.glide = None
        st.aligned = True
        st.paper_name, st.aligned_at = name, now
        return True
    goal = st.glide[2] if st.glide else st.W   # kayma sürüyorsa varılacak yere göre
    d_pos = ((new_w @ raw_ref) - (goal @ raw_ref)).length
    d_yaw = abs(math.degrees(_wrap(_yaw_of(new_w) - _yaw_of(goal))))
    st.paper_name, st.aligned_at = name, now
    if d_pos < HOLD_POS and d_yaw < HOLD_YAW:
        return False                # küçük fark: sahne yerinde kalır
    st.glide = (now, st.W.copy(), new_w, raw_ref.copy())
    st.glide_step_at = 0.0
    return False                    # W, _glide adımlarıyla değişir


def _glide(now):
    """Süren yavaş düzeltmenin bir adımı. W değiştiyse True.
    Kâğıdın olduğu nokta eski yerinden yenisine düz çizgide gider, dönüş onun etrafında."""
    st = state
    if st.glide is None or now - st.glide_step_at < GLIDE_STEP:
        return False
    t0, w0, w1, raw = st.glide
    s = 1.0 if GLIDE_TIME <= 0 else min(1.0, max(0.0, (now - t0) / GLIDE_TIME))
    if s >= 1.0:
        st.W = w1
        st.glide = None
        return True
    y0 = _yaw_of(w0)
    y = y0 + s * _wrap(_yaw_of(w1) - y0)
    p = (w0 @ raw).lerp(w1 @ raw, s)
    st.W = make_w(_wrap(y), p - Matrix.Rotation(y, 3, 'Z') @ raw)
    st.glide_step_at = now
    return True


def tick(scene, active=None, now=None):
    """Ana zamanlayıcıdan. W değiştiyse True. Panel yazısı değiştiyse state.changed True olur.
    now: kayma adımlarının saati (varsayılan time.monotonic; kayıt canlandırmada kaydın saati)."""
    st = state
    now = time.monotonic() if now is None else now
    with st.lock:
        results, st.results = st.results, []
    changed = False
    if results:
        old_note, old_seen = st.note, st.seen_name if time.monotonic() - st.seen_at < SEEN_HOLD else ""
        for when, dets in results:
            notes = [_handle(scene, d, when, active) for d in dets]
            notes = [n for n in notes if n]
            if notes:
                st.note = notes[0]
            elif dets:
                st.note = ""
            if _try_apply(when):
                changed = True
                # İlk hizalama: kâğıtlar eklenirken (kurulumda) telefona "1. kâğıt eklendi"
                n = len(paper_objects(scene))
                if n <= 1 or n < paper_count(scene):
                    st.notices.append("1. kâğıt eklendi")
        from . import loop
        loop.candidate_check(scene, results[-1][0])   # dönüşte sıradaki kâğıda çerçeve + Ekle
        new_seen = st.seen_name if time.monotonic() - st.seen_at < SEEN_HOLD else ""
        st.changed = changed or st.note != old_note or new_seen != old_seen or st.force_changed
        st.force_changed = False
    c = st.candidate
    if c is not None and time.monotonic() - c["seen"] > CANDIDATE_HOLD:
        _set_candidate(None)        # kâğıt artık görülmüyor: telefondaki çerçeve ve "Ekle" kalkar
        st.changed = True
    if _glide(now):
        changed = True
    return changed


def reset():
    """Hizalamayı kaldırır (tabletin açıldığı yer yeniden (0, 0, 0))."""
    st = state
    from . import loop
    loop.new_session()              # yeni ARCore dünyası: önceki ölçümler yenileriyle eşleşmez
    st.W = Matrix.Identity(4)
    st.glide = None
    st.aligned = False
    st.paper_name = ""
    st.window.clear()
    st.new_window.clear()
    _set_candidate(None)
    st.note = ""
    st.changed = True


# ---------------------------------------------------------------- tablet uygulaması yeniden açıldı mı
# Oturum kimliği gelmezse: uygulama yeniden açılınca ARCore dünyası baştan başlar
# (tabletin o anki yeri 0,0,0) ve eski hizalama yanlış olur. Yeniden bağlanınca ilk poz başlangıç
# noktasındaysa ama bağlantı kopmadan önce tablet oradan uzaktaysa yeni oturum sayılır.
NEW_SESSION_NEAR = 0.15
NEW_SESSION_FAR = 0.5


def on_hello(ar_session=None):
    """ar_session: ARCore oturumunun kimliği. Değiştiyse telefonun dünyası baştan kurulmuştur
    (uygulama yeniden açıldı): eski hizalama ve ölçümler silinir. Kimlik yoksa ilk poza bakılır."""
    st = state
    st.candidate = None             # yeni bağlantı: telefonda çerçeve yok
    st.candidate_dirty = False
    if ar_session:
        st.check_session = False
        if st.ar_session and ar_session != st.ar_session:
            reset()
        st.ar_session = ar_session
    else:
        st.check_session = True


def on_pose(t):
    st = state
    if st.check_session:
        st.check_session = False
        near = math.sqrt(sum(float(v) ** 2 for v in t)) < NEW_SESSION_NEAR
        if near and st.last_dist > NEW_SESSION_FAR and st.aligned:
            reset()
    st.last_dist = math.sqrt(sum(float(v) ** 2 for v in t))


# ---------------------------------------------------------------- panel yazıları
def status_lines():
    """[(metin, simge, uyarı mı)]"""
    st = state
    now = time.monotonic()
    out = []
    if paper.cv2 is None:
        return [("Kâğıt bulma çalışmıyor (OpenCV yüklenemedi)", 'ERROR', True)]
    if now - st.seen_at < SEEN_HOLD:
        name = f" ({st.seen_name})" if st.seen_name else ""
        out.append((f"Kâğıt: görülüyor{name}", 'HIDE_OFF', False))
    else:
        out.append(("Kâğıt: görülmüyor", 'HIDE_ON', False))
    if st.note:
        out.append((st.note, 'ERROR', True))
    if st.aligned:
        ago = int(now - st.aligned_at)
        when = "az önce" if ago < 5 else (f"{ago} sn önce" if ago < 120 else f"{ago // 60} dk önce")
        out.append((f"Hizalama: {st.paper_name} ({when})", 'CHECKMARK', False))
    else:
        out.append(("Hizalama: yok (tabletin açıldığı yer)", 'TIME', False))
    from . import loop
    ls = loop.status_line()
    if ls is not None:
        out.append((ls[0], ls[1], False))
    if st.candidate is not None and not st.candidate.get("paper"):
        out.append(("Yeni kâğıt görüldü: telefonda Ekle", 'ADD', False))
    if st.error and paper.cv2 is not None:
        out.append((st.error, 'ERROR', True))
    return out
