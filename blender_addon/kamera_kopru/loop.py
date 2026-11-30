"""Kâğıtların dönüşle düzeltilmesi.

Kâğıtlar sırayla "Ekle" ile eklenir (gidiş). Her ekleme, kâğıdın telefonun ham (ARCore) dünyasındaki yerini
ve yönünü verir; art arda eklenen iki kâğıt, birbirlerine göre yerlerini ölçer. Gidişte her ekleme o anki
telefon kaymasını yeni kâğıda işler (hata birikir).

Dönüş: paneldeki kâğıt sayısı tamamlanınca telefon son kâğıttan ilkine doğru her kâğıdı "tekrar ekle"
ister (sıradaki kâğıtta yeşil çerçeve + Ekle). Böylece her kâğıt çifti ikinci kez, başka bir kaymayla
ölçülür. İlk kâğıt tekrar eklenince bütün ölçümler birlikte ortalanır: ilk kâğıt yerinde kalır, diğerleri
ölçümlerin ortalamasına taşınır (z = 0). Sonra kâğıtların yeri bir daha kendiliğinden değişmez; tamamlanan
dönüş .blend'e yazılır (kâğıt eklenir/silinirse dönüş yeniden istenir). O anki hizalama da birlikte
güncellenir (telefondaki sahne ~1 sn'de yumuşakça oturur).
"""

import math
import re
import time

from mathutils import Vector

DONE_PROP = "kamera_kopru_donus"   # sahne: dönüşü tamamlanan kâğıtların listesi


class _State:
    def __init__(self):
        self.events = []      # [(oturum, kâğıt adı, ham merkez, ham yön)] ekleme sırasıyla
        self.session = 0      # ARCore oturumu değişince artar (farklı oturumların ölçümü eşleşmez)
        self.active = False   # dönüş sürüyor
        self.expect = []      # dönüşte sırayla tekrar eklenecek kâğıtlar
        self.sig = None
        self.info = ""        # panel: son düzeltme


state = _State()


def paper_no(name):
    """'A4 Kâğıt' -> 1, 'A4 Kâğıt 3' -> 3."""
    m = re.search(r"(\d+)\s*$", name)
    return int(m.group(1)) if m else 1


def _numbered(name):
    return name == "A4 Kâğıt" or re.search(r"\d+\s*$", name) is not None


def lbl(name, case=""):
    """Yazılarda kâğıdın adı: "3. kâğıt" (numaralı) ya da "A4 Mutfak" kâğıdı. case: "" | "i" (-ı) | "e" (-a)."""
    if _numbered(name):
        return f"{paper_no(name)}. " + {"": "kâğıt", "i": "kâğıdı", "e": "kâğıda"}[case]
    return f'"{name}" ' + {"": "kâğıdı", "i": "kâğıdını", "e": "kâğıdına"}[case]


def _sig(objs):
    """Kâğıt listesinin imzası: ad + kimlik (silinip aynı adla eklenen kâğıt farklı imza verir)."""
    return "|".join(sorted(f"{o.name}#{o.get('kamera_kopru_id', '')}" for o in objs))


def _cleanup(scene, objs):
    """Silinen kâğıtların izi bellekten temizlenir (ölçümler, hizalama penceresi, telefondaki çerçeve).
    Bütün kâğıtlar silindiyse hizalama sıfırlanır."""
    from . import alignment
    names = {o.name for o in objs}
    _forget_missing(names)
    st = alignment.state
    if st.window and any(w[1] not in names for w in st.window):
        st.window.clear()
    c = st.candidate
    if c is not None and c.get("paper") and c["paper"] not in names:
        alignment._set_candidate(None)
    if not objs and st.aligned:
        alignment.reset()
        state.info = ""
    elif st.paper_name and st.paper_name not in names:
        st.paper_name = ""


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def new_session():
    """ARCore dünyası baştan başladı: önceki ölçümler yenileriyle eşleştirilmez."""
    state.session += 1


def record(name, raw, raw_yaw, new_paper=False, first=False):
    """Kâğıt eklendi / tekrar eklendi: ham dünyadaki yeri ve yönü.
    new_paper: kâğıt yeni oluşturuldu (aynı adlı eski kâğıdın ölçümleri atılır); first: ilk kâğıt baştan
    eklendi (bütün eski ölçümler atılır)."""
    if first:
        state.events.clear()
    elif new_paper:
        state.events[:] = [e for e in state.events if e[1] != name]
    state.events.append((state.session, name, Vector(raw).copy(), float(raw_yaw)))


def _forget_missing(names):
    """Silinmiş kâğıtların ölçümleri atılır."""
    state.events[:] = [e for e in state.events if e[1] in names]


# Ölçüm, kâğıtların bilinen düzeniyle bundan fazla çelişirse yanlış kâğıt / eski kayıt sayılır (kayma bu kadar olmaz)
MAX_EDGE_POS = 1.0     # m
MAX_EDGE_YAW = 20.0    # derece


def _pose_of(obj, alignment):
    t = obj.matrix_world.translation
    return (t.x, t.y, alignment._yaw_of(obj.matrix_world))


def _plausible(rel_meas, pose_i, pose_j):
    """Ölçülen göreli yer, kâğıtların Blender'daki göreli yerine yakın mı?"""
    pred = _compose(pose_i, rel_meas)
    return (math.hypot(pred[0] - pose_j[0], pred[1] - pose_j[1]) <= MAX_EDGE_POS
            and abs(math.degrees(_wrap(pred[2] - pose_j[2]))) <= MAX_EDGE_YAW)


def expected():
    return state.expect[0] if state.active and state.expect else None


def _notice(text):
    from . import alignment
    alignment.state.notices.append(text)


def update(scene):
    """Dönüş gerekli mi (saniyede bir ve her eklemeden sonra)."""
    from . import alignment
    objs = alignment.paper_objects(scene)
    _cleanup(scene, objs)
    sig = _sig(objs)
    # Kimliksiz kâğıtlarla (yalnız adlarla) kaydedilmiş dönüş: tamamlanmış sayılır, kayıt yeni biçime geçer
    if (objs and scene.get(DONE_PROP) == "|".join(sorted(o.name for o in objs))
            and not any(o.get("kamera_kopru_id") for o in objs)):
        scene[DONE_PROP] = sig
    need = len(objs) >= max(2, alignment.paper_count(scene)) and scene.get(DONE_PROP) != sig
    if not need:
        state.active, state.expect, state.sig = False, [], None
        return
    if state.active and state.sig == sig:
        return
    state.active, state.sig = True, sig
    state.expect = [o.name for o in sorted(objs, key=lambda o: (paper_no(o.name), o.name), reverse=True)]
    _notice(f"Şimdi geri dönün: {lbl(state.expect[0], 'i')} tekrar ekleyin")


def candidate_check(scene, now):
    """Dönüşte sıradaki kâğıt tutarlı görülüyorsa telefonda çerçeve + Ekle (alignment.tick'ten)."""
    from . import alignment
    name = expected()
    if name is None:
        return
    st = alignment.state
    obj = next((o for o in alignment.paper_objects(scene) if o.name == name), None)
    if obj is None:
        return
    t_yaw = alignment._yaw_of(obj.matrix_world)
    use = [w for w in st.window if w[1] == name and now - w[0] <= alignment.WINDOW]
    good = [w for w in use if w[5]]
    if len(good) >= alignment.MIN_SAMPLES:
        use = good
    if len(use) < alignment.MIN_SAMPLES:
        return
    yaws = [_wrap(t_yaw - w[2]) for w in use]          # kâğıdın ham yönü
    ref = yaws[-1]
    yaw = _wrap(ref + sum(_wrap(y - ref) for y in yaws) / len(yaws))
    pts = [w[6] for w in use]
    center = sum(pts, Vector()) / len(pts)
    if (max(abs(math.degrees(_wrap(y - yaw))) for y in yaws) > alignment.MAX_SPREAD_YAW
            or max((p - center).length for p in pts) > alignment.MAX_SPREAD_POS):
        return
    c = st.candidate
    if (c is not None and c.get("paper") == name and (c["raw"] - center).length < 0.02
            and abs(math.degrees(_wrap(c["raw_yaw"] - yaw))) < 0.5):
        c["seen"] = time.monotonic()
        return
    alignment._set_candidate({"raw": center, "raw_yaw": yaw, "seen": time.monotonic(), "paper": name})


def readd(scene):
    """Telefonda dönüşte "Ekle": sıradaki kâğıdın ikinci ölçümü. Son kâğıtta (ilk kâğıt) düzeltme yapılır."""
    from . import alignment
    st = alignment.state
    c = st.candidate
    alignment._set_candidate(None)
    name = expected()
    if c is None or c.get("paper") != name:
        return None
    objs = {o.name: o for o in alignment.paper_objects(scene)}
    # Önceki ölçümle birlikte kâğıtların bilinen düzenine uymuyorsa (yanlış kâğıt) kaydedilmez
    prev = state.events[-1] if state.events else None
    if prev is not None and prev[0] == state.session and prev[1] != name and prev[1] in objs and name in objs:
        rel = _rel((prev[2], prev[3]), (Vector(c["raw"]), float(c["raw_yaw"])))
        if not _plausible(rel, _pose_of(objs[prev[1]], alignment), _pose_of(objs[name], alignment)):
            _notice(f"Bu kâğıt beklenen kâğıt değil gibi: {lbl(name, 'e')} bakın")
            return None
    record(name, c["raw"], c["raw_yaw"])
    state.expect.pop(0)
    obj = objs.get(name)
    st.force_changed = True
    if state.expect:
        _notice(f"{lbl(name)} tekrar eklendi; sırada {lbl(state.expect[0])}")
        return obj
    moved = solve_and_apply(scene)
    scene[DONE_PROP] = _sig(alignment.paper_objects(scene))
    state.active, state.sig = False, None
    _notice("Kâğıtlar düzeltildi" if moved is not None else "Kâğıtlar düzeltilemedi (ölçüm yetersiz)")
    return obj


# ---------------------------------------------------------------- ortalama (2B: x, y, yön)
def _rel(a, b):
    """b kâğıdının a kâğıdına göre yeri: (dx, dy, dyaw), a'nın kendi ekseninde."""
    (ca, ya), (cb, yb) = a, b
    dx, dy = cb.x - ca.x, cb.y - ca.y
    c, s = math.cos(-ya), math.sin(-ya)
    return (c * dx - s * dy, s * dx + c * dy, _wrap(yb - ya))


def _inv(r):
    dx, dy, dyaw = r
    c, s = math.cos(-dyaw), math.sin(-dyaw)
    return (-(c * dx - s * dy), -(s * dx + c * dy), -dyaw)


def _compose(p, r):
    x, y, yaw = p
    dx, dy, dyaw = r
    c, s = math.cos(yaw), math.sin(yaw)
    return (x + c * dx - s * dy, y + s * dx + c * dy, _wrap(yaw + dyaw))


def edges(events=None):
    """Art arda eklenen iki farklı kâğıdın (aynı ARCore oturumunda) ölçtüğü göreli yerler."""
    ev = state.events if events is None else events
    out = []
    for a, b in zip(ev, ev[1:]):
        if a[0] != b[0] or a[1] == b[1]:
            continue
        out.append((a[1], b[1], _rel((a[2], a[3]), (b[2], b[3]))))
    return out


def solve(poses, fixed, edge_list, iterations=200):
    """poses: {ad: (x, y, yön)} başlangıç; fixed yerinde kalır. Her kâğıt, komşularından gelen tahminlerin
    ortalamasına taşınır (yinelemeli; zincir ve döngülerde ölçümlerin ortalamasına yakınsar)."""
    poses = dict(poses)
    for _ in range(iterations):
        delta = 0.0
        for name in poses:
            if name == fixed:
                continue
            ests = [_compose(poses[i], r) for i, j, r in edge_list if j == name and i in poses]
            ests += [_compose(poses[j], _inv(r)) for i, j, r in edge_list if i == name and j in poses]
            if not ests:
                continue
            x = sum(e[0] for e in ests) / len(ests)
            y = sum(e[1] for e in ests) / len(ests)
            ref = ests[0][2]
            yaw = _wrap(ref + sum(_wrap(e[2] - ref) for e in ests) / len(ests))
            old = poses[name]
            delta = max(delta, math.hypot(x - old[0], y - old[1]), abs(_wrap(yaw - old[2])))
            poses[name] = (x, y, yaw)
        if delta < 1e-7:
            break
    return poses


def solve_and_apply(scene):
    """Kâğıtları ölçümlerin ortalamasına taşır, hizalamayı da günceller. En büyük kayma (m) ya da None."""
    from . import alignment
    objs = {o.name: o for o in alignment.paper_objects(scene)}
    if len(objs) < 2:
        return None
    start = {n: _pose_of(o, alignment) for n, o in objs.items()}
    # Kâğıtların bilinen düzeniyle 1 m / 20°'den fazla çelişen ölçüm (eski kayıt, yanlış kâğıt) kullanılmaz
    el = [e for e in edges() if e[0] in objs and e[1] in objs and _plausible(e[2], start[e[0]], start[e[1]])]
    if not el:
        return None
    fixed = min(objs, key=paper_no)
    new = solve(start, fixed, el)
    if any(math.hypot(new[n][0] - start[n][0], new[n][1] - start[n][1]) > MAX_EDGE_POS
           or abs(math.degrees(_wrap(new[n][2] - start[n][2]))) > MAX_EDGE_YAW for n in new):
        state.info = "Kâğıtlar düzeltilmedi: ölçümler tutarsız"
        return None
    old_m = {n: o.matrix_world.copy() for n, o in objs.items()}
    moved, turned = 0.0, 0.0
    for n, (x, y, yaw) in new.items():
        o = objs[n]
        moved = max(moved, math.hypot(x - start[n][0], y - start[n][1]))
        turned = max(turned, abs(math.degrees(_wrap(yaw - start[n][2]))))
        o.location.x, o.location.y, o.location.z = x, y, 0.0
        o.rotation_euler.z = yaw
    # Hizalama: telefonun şu an hizalı olduğu kâğıt gerçekte aynı yerde kalsın (W' = Yeni · Eski⁻¹ · W)
    st = alignment.state
    p = st.paper_name
    if st.aligned and p in new and p in old_m:
        x, y, yaw = new[p]
        o_old = old_m[p]
        o_old = alignment.make_w(alignment._yaw_of(o_old), Vector((o_old.translation.x, o_old.translation.y, 0.0)))
        o_new = alignment.make_w(yaw, Vector((x, y, 0.0)))
        base = st.glide[2] if st.glide else st.W
        w_new = o_new @ o_old.inverted() @ base
        raw_ref = st.W.inverted() @ old_m[p].translation
        st.glide = (time.monotonic(), st.W.copy(), w_new, raw_ref)
        st.glide_step_at = 0.0
    state.info = (f"Kâğıtlar düzeltildi: en çok {moved * 100:.0f} cm, {turned:.1f}° "
                  f"({time.strftime('%H:%M')})")
    return moved


def status_line():
    """Panel satırı (metin, simge) ya da None."""
    name = expected()
    if name is not None:
        return (f"Dönüş: {lbl(name, 'i')} tekrar ekleyin (telefonda Ekle)", 'LOOP_BACK')
    if state.info:
        return (state.info, 'CHECKMARK')
    return None
