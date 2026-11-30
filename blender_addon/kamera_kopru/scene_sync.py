"""Sahnedeki objeleri tablete gönderir (tablet yalnızca gösterir, müşteri değiştiremez).

Mesajlar (Blender -> tablet)
----------------------------
İkili, tür 10 (obje şekli):
    [1B=10][4B başlık uzunluğu][başlık JSON][veri]
    başlık: {"id": ad, "rev": n, "sub": [{"verts": n, "tris": m, "uv": bool,
             "color": [r,g,b,a], "tex": bayt, "tex_fmt": "jpg"|"png",
             # malzeme (materials.py):
             "uvm": [a,b,c,d,e,f] temel doku UV dönüşümü (u'=a*u+b*v+c, v'=d*u+e*v+f),
             "talpha": temel dokunun alfası saydamlık mı, "rough", "metal", "spec", "alpha",
             "trans" (cam), "emit": [r,g,b], "mode": 0 opak | 1 alfa kesme | 2 saydam,
             "maps": [{"k": "normal"|"rough"|"metal"|"alpha"|"emit", "len": bayt, "fmt",
                       "uvm": [6], "ch": kanal, "rm": [A,B] (değer = A + B*doku), "s": güç}]}, ...]}
    veri (her alt parça için sırayla, little-endian):
        konum float32 n*3, normal float32 n*3, [uv float32 n*2], indeks uint32 m*3, [doku baytları]
    sonra: tüm alt parçaların "maps" dokuları sırayla (eski tablet sürümü bunları okumaz, uyumlu kalır).
    Konum ve normaller objenin YEREL uzayındadır.
Ortam ve ışıklar: environment.py (tür 11, "lights").
Şekil ve örnek: aynı mesh verisini, modifier yığınını ve malzemeleri paylaşan objeler
(Alt+D kopyaları) TEK şekil olarak gider; kimliği gruptaki alfabetik ilk objenin adıdır. Bütün
örneklerin matrisleri xform mesajındaki "ms" listesiyle gider. Tabletin çizeceği toplam üçgen
bütçeyi aşarsa tablete giden kopya hafifletilir (thinning.py; Blender'daki model değişmez).
Metin:
    {"type":"xform","id":ad,"m":[16],"ms":[[16],...]}  ARCore dünyasındaki matris(ler) (satır sıralı);
                                        "ms" yalnızca birden çok örnek varsa, "m" = ilk örnek
    {"type":"remove","id":ad}
    {"type":"scene_reset"}              tablet tüm objeleri siler (yeni bağlantıda)
Sunum: telefon {"type":"save_request"} gönderir; her şey gönderilmiş olunca Blender
    save_package() ile {"type":"save", ...} yollar, telefon sahneyi saklar ve {"type":"saved"} döner.

Değişiklik takibi: taşıma/döndürme/ölçek hemen (en fazla 30/sn). Şekil ve malzeme
değişiklikleri düzenlerken de CANLI gider; her objenin gönderim aralığı ağırlığına göre
kendiliğinden ayarlanır (küçük obje ~0,1 sn, büyük obje daha seyrek). Gönderim arka planda
yapılır ve aynı objenin henüz gitmemiş eski sürümü yenisiyle değiştirilir.
"""

import json
import struct
import time

import bpy
import numpy as np

from . import device, environment, floor, materials, thinning

MIN_GEOM_INTERVAL = 0.1   # bir objenin şekli en sık bu aralıkla gönderilir (sn)
MAX_GEOM_INTERVAL = 2.0   # çok ağır objelerde en seyrek aralık (sn)
NET_BYTES_PER_SEC = 1.5e6 # gönderim aralığı hesabında varsayılan ağ hızı
MAX_QUEUED_BYTES = 3_000_000  # gönderim kuyruğu bundan doluysa yeni şekil bekletilir
XFORM_INTERVAL = 0.033    # konum güncellemesi en fazla 30/sn
MAX_TRIS = 1_500_000      # tek obje sınırı (daha ağırı gönderilmez)
TEX_SIDE_THIN = 1024      # hafifletilen şekillerin dokuları tablete en fazla bu boyutta gider
TICK_BUILD_BUDGET = 0.1   # bir turda şekil hazırlamaya ayrılan süre (sn); tek ağır şekil aşabilir
SUPPORTED = {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'}
SKIP_PREFIX = "KameraKopru_"


class _SceneState:
    def __init__(self):
        self.sent_matrix = {}       # ad -> gönderilen matris (tuple)
        self.sent_geom = set()      # şekli gönderilmiş objeler
        self.dirty_geom = set()     # şekli değişmiş objeler
        self.all_dirty = False      # malzeme değişti: hepsini yeniden gönder
        self.last_xform = 0.0
        self.skipped = {}           # ad -> neden (çok ağır vb.)
        self.revision = 0
        self.need_reset = False
        self.fingerprint = {}       # ad -> gönderilen şeklin parmak izi
        self.last_check = 0.0
        self.last_sent = {}         # ad -> son şekil gönderim zamanı
        self.interval = {}          # ad -> bu objenin gönderim aralığı (ağırlığına göre)
        self.tris = {}              # şekil kimliği -> Blender'daki üçgen sayısı
        self.ratio = {}             # şekil kimliği -> tablete giden kopyanın oranı (hafifletme)


scene_state = _SceneState()


def reset_for_new_client():
    """Yeni tablet bağlandı: her şeyi baştan gönder."""
    s = scene_state
    s.sent_matrix.clear()
    s.sent_geom.clear()
    s.dirty_geom.clear()
    s.skipped.clear()
    s.fingerprint.clear()
    s.last_sent.clear()
    s.interval.clear()
    s.tris.clear()
    s.ratio.clear()
    s.need_reset = True
    environment.reset_for_new_client()


# ---------------------------------------------------------------- hangi objeler
def _eligible(scene):
    out = {}
    for obj in scene.objects:
        if obj.type not in SUPPORTED or obj.name.startswith(SKIP_PREFIX):
            continue
        if floor.designer_only(obj):
            continue   # kâğıtlar ve Zemin yalnız tasarımcı içindir, telefonda çizilmez
        try:
            if not obj.visible_get():
                continue
        except RuntimeError:
            continue
        out[obj.name] = obj
    return out


# ---------------------------------------------------------------- şekil çıkarma
def _material_info(mat, side=materials.MAX_SIDE):
    """(alt parça başlığına eklenecek alanlar, temel doku baytları|None, ek doku baytları listesi)."""
    try:
        d = materials.describe(mat)
    except Exception:
        d = materials.default()
    color = list(d["color"])
    tex, fmt = materials.image_bytes(d["base"], side) if d["base"] is not None else (None, "")
    if d["base"] is not None and not tex:
        color = list(mat.diffuse_color) if mat is not None else [0.8, 0.8, 0.8, 1.0]
    info = {"color": [float(c) for c in color], "tex": len(tex) if tex else 0, "tex_fmt": fmt,
            "uvm": list(d["base_uv"]), "talpha": bool(d["base_alpha"] and tex),
            "rough": float(d["rough"]), "metal": float(d["metal"]), "spec": float(d["spec"]),
            "alpha": float(d["alpha"]), "trans": float(d["trans"]), "emit": [float(c) for c in d["emit"]],
            "mode": int(d["mode"]), "maps": []}
    extras = []
    for m in d["maps"]:
        data, mfmt = materials.image_bytes(m["img"], side)
        if not data:
            continue
        info["maps"].append({"k": m["k"], "len": len(data), "fmt": mfmt, "uvm": list(m["uv"]),
                             "ch": int(m["ch"]), "rm": [float(m["rm"][0]), float(m["rm"][1])], "s": float(m["s"])})
        extras.append(data)
    # Saydamlık kaynağı (doku) gönderilemediyse ve sabit değerler de opaksa: opak çiz
    alpha_src = info["talpha"] or any(x["k"] == "alpha" for x in info["maps"])
    if not alpha_src and d["alpha"] >= 0.999 and d["trans"] <= 0.01:
        info["mode"] = materials.MODE_OPAQUE
    return info, tex, extras


def _merge_corners(used, inv, loop_vert, nrm, uv):
    """used: kullanılan köşe (loop) numaraları, inv: üçgen köşelerinin used içindeki sırası.
    Konumu, normali ve UV'si birebir aynı olan köşeleri birleştirir; (yeni used, yeni inv) döner."""
    cols = [loop_vert[used].astype(np.int32)[:, None], nrm[used].view(np.int32)]
    if uv is not None:
        cols.append(uv[used].view(np.int32))
    keys = np.ascontiguousarray(np.concatenate(cols, axis=1))
    row = keys.view(np.dtype((np.void, keys.dtype.itemsize * keys.shape[1]))).ravel()
    _, first, back = np.unique(row, return_index=True, return_inverse=True)
    return used[first], back.ravel()[inv]


def build_mesh_message(obj, depsgraph, sid=None, ratio=1.0):
    """Objenin değerlendirilmiş (modifier'lı) şeklinden tür-10 mesajı üretir. Çok ağırsa None.
    sid: tabletteki şekil kimliği (varsayılan obje adı). ratio < 1: tablete giden kopya hafifletilir."""
    obj_eval = obj.evaluated_get(depsgraph)
    try:
        mesh = obj_eval.to_mesh()
    except RuntimeError:
        return None, "şekle çevrilemedi"
    if mesh is None:
        return None, "şekil yok"
    try:
        mesh.calc_loop_triangles()
        ntri = len(mesh.loop_triangles)
        if ntri == 0:
            return None, "boş"
        if ntri > MAX_TRIS and ntri * ratio > thinning.SHAPE_CAP:
            return None, f"çok ağır ({ntri:,} üçgen)".replace(",", ".")

        tri_loops = np.empty(ntri * 3, np.int32)
        mesh.loop_triangles.foreach_get("loops", tri_loops)
        tri_loops = tri_loops.reshape(-1, 3)
        tri_mat = np.empty(ntri, np.int32)
        mesh.loop_triangles.foreach_get("material_index", tri_mat)

        nloop = len(mesh.loops)
        loop_vert = np.empty(nloop, np.int32)
        mesh.loops.foreach_get("vertex_index", loop_vert)
        co = np.empty(len(mesh.vertices) * 3, np.float32)
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        nrm = np.empty(nloop * 3, np.float32)
        mesh.corner_normals.foreach_get("vector", nrm)
        nrm = nrm.reshape(-1, 3)
        uv = None
        if mesh.uv_layers.active is not None:
            uv = np.empty(nloop * 2, np.float32)
            mesh.uv_layers.active.data.foreach_get("uv", uv)
            uv = uv.reshape(-1, 2)

        subs, chunks, tail = [], [], []
        mats = obj.material_slots
        mat_cache = {}
        corner_pos = co[loop_vert]   # köşe başına konum (hafifletme değiştirebilir)
        for mi in np.unique(tri_mat):
            tl = tri_loops[tri_mat == mi]
            if ratio < 0.999:
                tl = thinning.thin(tl, loop_vert, corner_pos, ratio)
            used, inv = np.unique(tl.ravel(), return_inverse=True)
            # Aynı köşe + aynı normal + aynı UV olan köşeler tek köşe olarak gider (mesaj ~yarıya iner)
            used, inv = _merge_corners(used, inv, loop_vert, nrm, uv)
            idx = inv.astype(np.uint32)
            pos = corner_pos[used].astype("<f4")
            nr = nrm[used].astype("<f4")
            mat = mats[mi].material if mi < len(mats) else None
            key = mat.name if mat is not None else ""
            if key not in mat_cache:
                side = device.tex_side()   # cihazın gücüne göre
                mat_cache[key] = _material_info(mat, min(TEX_SIDE_THIN, side) if ratio < 0.999 else side)
            info, tex, extras = mat_cache[key]
            sub = {"verts": int(len(used)), "tris": int(len(tl)), "uv": uv is not None}
            sub.update(info)
            subs.append(sub)
            tail.extend(extras)   # ek dokular mesajın sonuna (eski tablet sürümü bunları okumaz)
            chunks.append(pos.tobytes())
            chunks.append(nr.tobytes())
            if uv is not None:
                chunks.append(uv[used].astype("<f4").tobytes())
            chunks.append(idx.astype("<u4").tobytes())
            if tex:
                chunks.append(tex)
    finally:
        obj_eval.to_mesh_clear()

    scene_state.revision += 1
    header = json.dumps({"id": sid or obj.name, "rev": scene_state.revision, "sub": subs}).encode("utf-8")
    return b"\x0a" + struct.pack("!I", len(header)) + header + b"".join(chunks) + b"".join(tail), ""


FINGERPRINT_INTERVAL = 0.1


def _mat_signature(mat, cache=None):
    """cache: bir turluk {malzeme: özet}; aynı malzemeyi paylaşan objelerde düğüm ağacı bir kez gezilir."""
    if mat is None:
        return ("",)
    if cache is not None:
        key = mat.name_full
        sig = cache.get(key)
        if sig is None:
            sig = cache[key] = _mat_signature(mat)
        return sig
    try:
        return materials.signature(mat)   # hafif özet: doku baytları okunmaz
    except Exception:
        return (mat.name,)


def fingerprint(obj, depsgraph, mat_cache=None):
    """Şeklin ucuz parmak izi: değerlendirilmiş (modifier'lı, düzenleme modundaki hâli dahil)
    sınır kutusu, köşe/yüz sayısı, modifier yığını ve malzemeler. Değişirse şekil yeniden gönderilir.
    mat_cache: aynı turda çağrılar arasında paylaşılan malzeme özeti önbelleği."""
    ev = obj.evaluated_get(depsgraph)
    bb = tuple(round(c, 4) for v in ev.bound_box for c in v)
    counts = ()
    data = ev.data
    if obj.type == 'MESH' and data is not None:
        try:
            counts = (len(data.vertices), len(data.polygons))
        except Exception:
            counts = ()
    mods = tuple((m.name, m.type, m.show_viewport) for m in obj.modifiers)
    mats = tuple(_mat_signature(sl.material, mat_cache) for sl in obj.material_slots)
    return hash((bb, counts, mods, mats, obj.data.name if obj.data else ""))


def _shape_key(obj):
    """Aynı şekli paylaşan objeler (Alt+D kopyaları) aynı anahtarı alır: ortak mesh verisi, aynı
    modifier yığını ve aynı malzemeler. Diğer objeler kendi adlarıyla tek başınadır."""
    if obj.type != 'MESH' or obj.data is None:
        return ("obj", obj.name)
    mods = tuple((m.type, m.name, m.show_viewport) for m in obj.modifiers)
    mats = tuple(sl.material.name if sl.material else "" for sl in obj.material_slots)
    return ("mesh", obj.data.name_full, mods, mats)


def group_shapes(objs):
    """{şekil kimliği: [objeler]}. Kimlik, gruptaki alfabetik ilk objenin adıdır."""
    by_key = {}
    for name in sorted(objs):
        by_key.setdefault(_shape_key(objs[name]), []).append(objs[name])
    return {ms[0].name: ms for ms in by_key.values()}


def tri_count(obj, depsgraph):
    """Değerlendirilmiş şeklin üçgen sayısı (hızlı; şekil çıkarılmaz)."""
    data = obj.evaluated_get(depsgraph).data
    if obj.type == 'MESH' and data is not None:
        n = len(data.polygons)
        if n == 0:
            return 0
        lt = np.empty(n, np.int32)
        data.polygons.foreach_get("loop_total", lt)
        return int(lt.sum() - 2 * n)
    return 1000


def save_package(scene, base_to_ar, papers):
    """Telefonda saklanacak sunumun Blender tarafı: o an tablette olan her şeyin
    HİZALAMASIZ (W = birim: Blender dünyası) matrisleri, ışıklar, ortamın dönüşü ve kâğıtlar.
    Şekiller (tür 10) telefonda zaten var (yerel uzayda, hizalamadan bağımsız); telefon onları saklar.
    Hazır değilse (gönderilmemiş/değişmiş şekil, ortam hesaplanıyor) (None, neden)."""
    s = scene_state
    groups = group_shapes(_eligible(scene))
    objs = {sid: ms[0] for sid, ms in groups.items()}
    waiting = [sid for sid in objs if (sid not in s.sent_geom and sid not in s.skipped)
               or sid in s.dirty_geom]
    if waiting or s.need_reset:
        return None, "Objeler telefona gönderiliyor"
    est = environment.env_state
    if est.proc is not None or (est.dirty and est.sky is None):
        return None, "Ortam ışığı hesaplanıyor"
    xforms = []
    for sid in sorted(s.sent_geom):
        members = groups.get(sid)
        if not members:
            continue
        ms = [list(ar_matrix(o, base_to_ar)) for o in members]
        m = {"type": "xform", "id": sid, "m": ms[0]}
        if len(ms) > 1:
            m["ms"] = ms
        xforms.append(m)
    rot = base_to_ar.inverted().to_3x3()
    pkg = {
        "type": "save",
        "made": time.strftime("%d.%m.%Y %H:%M"),
        "file": bpy.path.basename(bpy.data.filepath) or "",
        "objects": xforms,
        "lights": environment.lights_payload(scene, base_to_ar),
        "env_rot": [round(rot[r][c], 6) for r in range(3) for c in range(3)] if est.sky is not None else None,
        "papers": [{"name": p.name, "m": list(ar_matrix(p, base_to_ar))} for p in papers],
        "skipped": sorted(s.skipped),
    }
    return pkg, ""


def ar_matrix(obj, blender_to_ar):
    """Objenin ARCore dünyasındaki matrisi (satır sıralı 16 sayı)."""
    m = blender_to_ar @ obj.matrix_world
    return tuple(round(m[r][c], 6) for r in range(4) for c in range(4))


# ---------------------------------------------------------------- değişiklik takibi
def on_depsgraph_update(scene, depsgraph):
    """Blender'ın değişiklik bildirimi. Eklentinin KENDİ değişiklikleri (tablet kamerası, saniyede
    ~11 kez yenilenen arka plan görüntüsü) yok sayılır; yoksa "düzenleme bitti" sessizliği hiç
    oluşmaz ve şekil değişiklikleri hiç gönderilmez."""
    s = scene_state
    for upd in depsgraph.updates:
        idb = getattr(upd.id, "original", upd.id)
        name = getattr(idb, "name", "")
        if name.startswith(SKIP_PREFIX):
            continue
        if isinstance(idb, bpy.types.Object):
            if idb.type in SUPPORTED and upd.is_updated_geometry:
                s.dirty_geom.add(name)
        elif isinstance(idb, bpy.types.World):
            environment.mark_dirty()
        elif isinstance(idb, bpy.types.NodeTree) and any(w.node_tree == idb for w in bpy.data.worlds):
            environment.mark_dirty()
        elif isinstance(idb, (bpy.types.Material, bpy.types.NodeTree)):
            s.all_dirty = True


# ---------------------------------------------------------------- gönderim
def tick(server, scene, blender_to_ar):
    """Zamanlayıcıdan çağrılır: silinenleri, yenileri, değişenleri gönderir."""
    s = scene_state
    if server is None or server.client is None or not server.client.alive:
        return
    if s.need_reset:
        server.send_text(json.dumps({"type": "scene_reset"}))
        s.need_reset = False

    environment.tick(server, scene, blender_to_ar)   # ortam ışığı + sahne ışıkları

    now = time.monotonic()
    # Aynı şekli paylaşan objeler (Alt+D) tek şekil olarak gider; aşağıda "objs" şekil kimliği ->
    # temsilci obje, "groups" şekil kimliği -> bütün örnekler.
    groups = group_shapes(_eligible(scene))
    owner = {o.name: sid for sid, ms in groups.items() for o in ms}
    s.dirty_geom = {owner.get(n, n) for n in s.dirty_geom}
    objs = {sid: ms[0] for sid, ms in groups.items()}

    # Silinen / gizlenen objeler
    for name in list(s.sent_geom | set(s.sent_matrix)):
        if name not in objs:
            server.drop([f"mesh:{name}", f"xform:{name}"])   # kuyrukta bekleyenleri at
            server.send_text(json.dumps({"type": "remove", "id": name}))
            s.sent_geom.discard(name)
            s.sent_matrix.pop(name, None)
            s.fingerprint.pop(name, None)
    for name in list(s.skipped):
        if name not in objs:
            s.skipped.pop(name, None)
            s.fingerprint.pop(name, None)

    # Şekil değişikliğini doğrudan kontrol et (Blender'ın değişiklik bildirimi her düzenleme
    # yolunda gelmeyebilir; ör. düzenleme modunda yapılan değişiklikler).
    depsgraph = None
    mat_cache = {}   # bu turda malzeme özetleri (aynı malzeme her objede yeniden incelenmesin)
    watched = s.sent_geom | set(s.skipped)
    if now - s.last_check >= FINGERPRINT_INTERVAL and watched:
        s.last_check = now
        depsgraph = bpy.context.evaluated_depsgraph_get()
        for name in watched:
            obj = objs.get(name)
            if obj is None:
                continue
            try:
                fp = fingerprint(obj, depsgraph, mat_cache)
            except Exception:
                continue
            if s.fingerprint.get(name) != fp:
                s.fingerprint[name] = fp
                s.dirty_geom.add(name)
                s.skipped.pop(name, None)   # değiştiyse (ör. hafifletildiyse) yeniden dene

    if s.all_dirty:
        # Malzeme değişti: hepsini değil, yalnızca malzeme özeti değişen objeleri gönder
        # (parmak izi malzeme özetini içerir; bir sonraki tick'te hemen kontrol edilir).
        s.last_check = 0.0
        s.all_dirty = False

    # Hafifletme: tabletin çizeceği toplam üçgen (örnekler dahil) bütçeyi aşarsa şekiller orantılı
    # hafifletilir. Üçgen sayısı yeni şekilde ve şekil değişince ölçülür.
    for sid in list(s.tris):
        if sid not in objs:
            s.tris.pop(sid, None); s.ratio.pop(sid, None)
    need = [sid for sid in objs if sid not in s.tris or sid in s.dirty_geom]
    if need:
        if depsgraph is None:
            depsgraph = bpy.context.evaluated_depsgraph_get()
        for sid in need:
            try:
                s.tris[sid] = tri_count(objs[sid], depsgraph)
            except Exception:
                s.tris[sid] = 0
    new_ratio = thinning.ratios({sid: (s.tris.get(sid, 0), len(groups[sid])) for sid in objs})
    for sid, r in new_ratio.items():
        if sid in s.sent_geom and s.ratio.get(sid, 1.0) != r:
            s.dirty_geom.add(sid)          # oran değişti: şekil yeniden hazırlanır
            s.skipped.pop(sid, None)
    s.ratio = new_ratio

    # Şekil: yeni objeler hemen; değişenler düzenlerken de, her objenin kendi aralığıyla.
    # Gönderim kuyruğu doluysa (ağ yetişemiyor) yeni şekil bekletilir; son hâl mutlaka gider.
    if server.queued_bytes() > MAX_QUEUED_BYTES:
        todo = []
    else:
        todo = [n for n in objs if n not in s.sent_geom and n not in s.skipped]
        for n in list(s.dirty_geom):
            if n not in objs:
                s.dirty_geom.discard(n)
            elif n not in todo and now - s.last_sent.get(n, 0.0) >= s.interval.get(n, MIN_GEOM_INTERVAL):
                todo.append(n)
    if todo:
        if depsgraph is None:
            depsgraph = bpy.context.evaluated_depsgraph_get()
        tick_start = time.perf_counter()
        for name in todo:
            # Bir turda en fazla ~0,1 sn hazırlık (ağır sahnede Blender donmasın); kuyruk dolarsa
            # da bekle. Kalanlar sonraki turlarda gider.
            if name is not todo[0] and (time.perf_counter() - tick_start > TICK_BUILD_BUDGET
                                        or server.queued_bytes() > MAX_QUEUED_BYTES):
                break
            t0 = time.perf_counter()
            msg, why = build_mesh_message(objs[name], depsgraph, name, s.ratio.get(name, 1.0))
            build_time = time.perf_counter() - t0
            s.dirty_geom.discard(name)
            if msg is None:
                if name in s.sent_geom:
                    server.drop([f"mesh:{name}", f"xform:{name}"])
                    server.send_text(json.dumps({"type": "remove", "id": name}))
                    s.sent_geom.discard(name)
                s.skipped[name] = why
                continue
            s.skipped.pop(name, None)
            server.send_binary(msg, key=f"mesh:{name}")
            s.sent_geom.add(name)
            s.last_sent[name] = now
            # Ağır objeler daha seyrek gönderilir: hazırlama süresi + ağda geçen süre
            s.interval[name] = min(MAX_GEOM_INTERVAL,
                                   max(MIN_GEOM_INTERVAL, build_time * 4 + len(msg) / NET_BYTES_PER_SEC))
            try:
                s.fingerprint[name] = fingerprint(objs[name], depsgraph, mat_cache)
            except Exception:
                pass
            s.sent_matrix.pop(name, None)  # matrisi de hemen gönder

    # Konum / dönüş / ölçek
    if now - s.last_xform >= XFORM_INTERVAL:
        s.last_xform = now
        for name in s.sent_geom:
            members = groups.get(name)
            if not members:
                continue
            ms = tuple(ar_matrix(o, blender_to_ar) for o in members)
            if s.sent_matrix.get(name) != ms:
                msg = {"type": "xform", "id": name, "m": ms[0]}
                if len(ms) > 1:
                    msg["ms"] = ms      # bütün örnekler (eski tablet yalnızca ilkini çizer)
                # Anahtarlı: kuyrukta bekleyen eski konum yenisiyle değişir (birikme olmaz)
                server.send_text(json.dumps(msg), key=f"xform:{name}")
                s.sent_matrix[name] = ms
