"""Kâğıt (A4) bulma — tablet görüntüsünden gerçek kâğıdın yeri ve yönü.

bpy kullanmaz: arka plan iş parçacığında çalışır (alignment.py).

Yöntem
------
1. Görüntüde beyaz, dörtgen, içi dolu bölgeler aranır (OpenCV). Köşelerdeki bordo işaretler
   beyaz sayılmaz; bu yüzden her kenarın yalnız ORTA kısmına doğru oturtulur, köşe = iki kenar
   doğrusunun kesişimi.
2. Kâğıdın yatay bir yüzeyde (zemin, masa) yattığı varsayılır. ARCore yerçekimini bilir; köşe
   ışınları kamera merkezinin 1 m altındaki yatay düzlemle kesilir. Bu dört nokta A4'e benzerlik
   dönüşümüyle oturtulur: bulunan ölçek s ise kâğıt kameranın 1/s m altındadır (gerçek boy bilinir).
3. Kâğıdın iki ucu (180°) ancak farklı yapılmış köşeyle ayırt edilir: görüntü kâğıt düzlemine
   açılır, dört köşedeki mürekkep oranı ölçülür; diğerlerinden belirgin farklı olan köşe işaretli
   köşedir. Kâğıdın yerel ekseninde işaretli köşe +Y (üst) kısa kenarındadır.

Kâğıdın yerel ekseni: merkez (0, 0), X kısa kenar (0,21 m), Y uzun kenar (0,297 m), Z yukarı.
Dünya: "ham" Blender dünyası = AR_TO_BLENDER · ARCore (Z yukarı, tabletin açıldığı nokta 0).
"""

import math

import numpy as np

try:
    import cv2
    CV_ERROR = ""
except Exception as exc:   # tekerlek (wheel) kurulamadıysa eklentinin geri kalanı çalışsın
    cv2 = None
    CV_ERROR = f"{type(exc).__name__}: {exc}"

A4_W, A4_H = 0.210, 0.297
# Kâğıt köşeleri (yerel, saat yönünün tersine, üstten bakınca): sol alt, sağ alt, sağ üst, sol üst
Q = np.array([[-A4_W / 2, -A4_H / 2], [A4_W / 2, -A4_H / 2],
              [A4_W / 2, A4_H / 2], [-A4_W / 2, A4_H / 2]])
TOP_CORNERS = (2, 3)            # +Y kısa kenarındaki köşeler

_AR_TO_BLENDER = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])

WORK_SIDE = 640                 # kaba arama bu boyuta küçültülmüş görüntüde
MIN_AREA_FRAC = 0.0012          # kâğıt görüntünün en az bu kadarını kaplamalı (~3 m'ye kadar)
SAT_MAX = 80                    # beyaz sayılan en yüksek doygunluk (0-255)
SOLIDITY_MIN = 0.85
EDGE_T = (0.3, 0.7)             # kenarın yalnız bu kısmı (köşe işaretlerinden uzak) kullanılır
MAX_RMS = 0.008                 # A4'e oturtma hatası (m) bunu aşarsa kâğıt değildir / yatay değildir
INK_PX_PER_MM = 2.0
INK_PATCH_MM = 45.0
INK_INSET_MM = 3.0
INK_MIN_GAP = 0.12              # işaretli köşenin mürekkep oranı diğerlerinden en az bu kadar farklı


# ---------------------------------------------------------------- kamera
def quat_to_mat(q):
    x, y, z, w = (float(v) for v in q)
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def camera_raw(pose):
    """ARCore kamera pozu -> (R, c) ham Blender dünyasında (sync.blender_camera_matrix ile aynı)."""
    R = _AR_TO_BLENDER @ quat_to_mat(pose["q"])
    c = _AR_TO_BLENDER @ np.asarray(pose["t"], float)
    return R, c


def pixel_rays(pts, intr, R):
    """Görüntü noktaları -> dünya doğrultuları. Kamera yerel ekseni OpenGL/Blender: +X sağ, +Y yukarı,
    -Z ileri; görüntüde v aşağı doğru artar."""
    fx, fy = float(intr["fx"]), float(intr.get("fy", intr["fx"]))
    cx, cy = float(intr["cx"]), float(intr["cy"])
    pts = np.asarray(pts, float)
    d = np.stack([(pts[:, 0] - cx) / fx, -(pts[:, 1] - cy) / fy, -np.ones(len(pts))], 1)
    return d @ R.T


def project(points, intr, R, c):
    """Dünya noktaları -> görüntü pikseli (testler ve doğrulama için)."""
    fx, fy = float(intr["fx"]), float(intr.get("fy", intr["fx"]))
    cx, cy = float(intr["cx"]), float(intr["cy"])
    loc = (np.asarray(points, float) - c) @ R
    z = -loc[:, 2]
    return np.stack([cx + fx * loc[:, 0] / z, cy - fy * loc[:, 1] / z], 1)


# ---------------------------------------------------------------- dörtgen bulma
def _paper_mask(img, thr):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    v = cv2.GaussianBlur(hsv[..., 2], (5, 5), 0)
    mask = ((v > thr) & (hsv[..., 1] < SAT_MAX)).astype(np.uint8) * 255
    k = np.ones((3, 3), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)


def _rough_quad(cnt):
    hull = cv2.convexHull(cnt)
    peri = cv2.arcLength(hull, True)
    for eps in (0.02, 0.03, 0.04, 0.05, 0.06, 0.08):
        ap = cv2.approxPolyDP(hull, eps * peri, True)
        if len(ap) == 4:
            quad = ap.reshape(4, 2).astype(np.float64)
            return quad if cv2.isContourConvex(ap) else None
        if len(ap) < 4:
            return None
    return None


def _intersect(l1, l2):
    (p1, d1), (p2, d2) = l1, l2
    a = np.array([[d1[0], -d2[0]], [d1[1], -d2[1]]])
    if abs(np.linalg.det(a)) < 1e-9:
        return None
    s = np.linalg.solve(a, p2 - p1)
    return p1 + s[0] * d1


def _edge_offset(gray, p, d, n, a, b, fracs=None, polarity=1, rmax=5.0):
    """Doğrunun (p, d) dışa normali n boyunca gerçek kenarın kaç piksel ötede olduğu: parlaklığın en
    hızlı değiştiği yer (iki yüzeyin ortası). Eşikten bağımsızdır; açık zeminde yüksek eşik kâğıdı içeri
    doğru küçültür, bu düzeltilmezse kâğıt uzak görünür. polarity 1: içerisi açık (kâğıt), -1: içerisi
    koyu (köşe işareti). fracs: kenar boyunca örnek yerleri (0-1). Bulunamazsa None."""
    ta, tb = (a - p) @ d, (b - p) @ d
    if fracs is None:
        fracs = np.linspace(EDGE_T[0], EDGE_T[1], 24)
    ts = ta + (tb - ta) * np.asarray(fracs)
    rs = np.arange(-rmax, rmax + 0.01, 0.5)
    pts = p[None, None, :] + ts[:, None, None] * d + rs[None, :, None] * n
    prof = cv2.remap(gray, pts[..., 0].astype(np.float32), pts[..., 1].astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    der = np.diff(prof, axis=1) * polarity          # dışa doğru: kâğıttan zemine düşüş (negatif)
    offs = []
    for row, pr in zip(der, prof):
        k = int(np.argmin(row))
        if row[k] > -3.0 or abs(float(pr[0] - pr[-1])) < 8.0 or k == 0 or k == len(row) - 1:
            continue                                # belirgin kenar yok
        y0, y1, y2 = row[k - 1], row[k], row[k + 1]
        den = y0 - 2 * y1 + y2
        sub = 0.5 * (y0 - y2) / den if abs(den) > 1e-6 else 0.0
        offs.append(rs[k] + 0.25 + 0.5 * float(np.clip(sub, -1, 1)))   # türev iki örneğin ortasında
    if len(offs) < max(4, len(ts) // 3):
        return None
    offs = np.array(offs)
    med = float(np.median(offs))
    if abs(med) > rmax - 0.5 or float(np.median(np.abs(offs - med))) > 1.0:
        return None
    return med


def _refine(pts, quad, gray=None):
    """Kaba köşeler + tam çözünürlüklü kontur -> kenar doğrularının kesişimiyle hassas köşeler."""
    lines = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        L = np.linalg.norm(b - a)
        if L < 8:
            return None
        d = (b - a) / L
        t = (pts - a) @ d / L
        mid = (t > EDGE_T[0]) & (t < EDGE_T[1])
        # Kaba köşeler köşe işaretleri yüzünden kenardan birkaç piksel sapabilir: önce geniş bir
        # bantla doğru oturtulur, sonra bu doğruya yakın noktalarla yeniden (iki geçiş).
        p0, n, tol = a, np.array([-d[1], d[0]]), max(4.0, 0.12 * L)
        line = None
        for _ in range(2):
            sel = pts[mid & (np.abs((pts - p0) @ n) < tol)]
            if len(sel) < 6:
                return None
            vx, vy, x0, y0 = cv2.fitLine(sel.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
            line = (np.array([x0, y0], float), np.array([vx, vy], float))
            p0, n, tol = line[0], np.array([-vy, vx], float), 2.5
        lines.append(line)
    # Kenar konumu: önce parlaklık geçişinden (eşikten bağımsız). Olmazsa: kontur maskenin içteki
    # piksel merkezlerinden geçer, gerçek kenar ~0,5 px dışarıdadır. Düzeltilmezse kâğıt küçük,
    # dolayısıyla uzak görünür (koyu zeminde uzaklığın ~%0,6'sı, açık zeminde birkaç katı).
    center = quad.mean(0)
    for i, (p, d) in enumerate(lines):
        n = np.array([-d[1], d[0]])
        if (p - center) @ n < 0:
            n = -n
        off = None
        if gray is not None:
            off = _edge_offset(gray, p, d, n, quad[i], quad[(i + 1) % 4])
        lines[i] = (p + (0.5 if off is None else off) * n, d)
    out = []
    for i in range(4):
        p = _intersect(lines[i - 1], lines[i])
        if p is None or np.linalg.norm(p - quad[i]) > 0.3 * np.linalg.norm(quad[i] - quad[i - 1]) + 6:
            return None
        out.append(p)
    return np.array(out)


def find_quads(img):
    """BGR görüntüde kâğıt adayları: [4x2 köşe (piksel, tam çözünürlük)] listesi."""
    return [c for c, _ in find_candidates(img)]


def find_candidates(img):
    """[(köşeler, tür)]: tür 0 = kâğıdın kendi kenarından (daha hassas), 1 = köşe işaretlerinden."""
    P = _Prep(img)
    return _dedupe(_bright_candidates(P) + _mark_candidates(P))


def _dedupe(cands):
    found = []
    for corners, kind in cands:   # neredeyse aynı adaylar bir kez (doğrusu detect'te A4 uyumuyla seçilir)
        if all(np.abs(corners - f[0]).max() > 3 for f in found):
            found.append((corners, kind))
    return found


class _Prep:
    """Bir kare için bir kez hesaplanan ara görüntüler (her aday için yeniden hesaplanmasın)."""

    def __init__(self, img):
        self.img = img
        self.h, self.w = img.shape[:2]
        self.s = min(1.0, WORK_SIDE / max(self.h, self.w))
        self.small = (cv2.resize(img, (round(self.w * self.s), round(self.h * self.s)),
                                 interpolation=cv2.INTER_AREA) if self.s < 1.0 else img)
        self.v_small = cv2.cvtColor(self.small, cv2.COLOR_BGR2HSV)[..., 2]
        self.gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[..., 2], (3, 3), 0).astype(np.float32)
        self.ref_v = float(np.median(self.v_small))
        self._mark_pts = None

    def mark_points(self):
        """Tam çözünürlükte bütün işaret lekelerinin kontur noktaları (bir kez)."""
        if self._mark_pts is None:
            cs, _ = cv2.findContours(_mark_mask(self.img, self.ref_v), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            self._mark_pts = (np.vstack([c.reshape(-1, 2) for c in cs]).astype(np.float64)
                              if cs else np.zeros((0, 2)))
        return self._mark_pts


def _bright_candidates(P):
    v = cv2.GaussianBlur(P.v_small, (5, 5), 0)
    # Eşikler: koyu zeminde tek Otsu yeter; açık (krem, beyaz) zeminde kâğıt yalnızca biraz daha
    # parlaktır: parlak kısmın içinde yeniden Otsu (en çok beş kademe) kâğıdı zeminden ayırır.
    thrs, sub = [], v.ravel()
    for _ in range(5):
        if sub.size < 500:
            break
        t, _ = cv2.threshold(sub.reshape(1, -1), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        t = max(float(t), 60.0)
        if thrs and t - thrs[-1] < 6:
            break
        thrs.append(t)
        sub = sub[sub > t]
    bright = sorted((a for t in thrs for a in _quads_at(P.img, P.small, P.s, t, P.gray)), key=lambda a: -a[0])
    return [(c, 0) for _, c in bright]


def _mark_candidates(P, check=None):
    return [(c, 1) for _, c in _quads_from_marks(P, check)]


# ---------------------------------------------------------------- bordo köşe işaretlerinden
MARK_MAX = 8                    # en büyük kaç işaret lekesi denenir


def _mark_mask(img, ref_v=None):
    """Bordo köşe işaretleri: ışığa göre bordo ya da neredeyse siyah görünür. Ortak özellikleri:
    çevredeki açık zemin ve kâğıttan belirgin koyu olmaları. ref_v: görüntünün ortanca parlaklığı."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, sat, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    if ref_v is None:
        ref_v = float(np.median(v))
    dark = v < 0.6 * ref_v
    maroon = ((h >= 150) | (h <= 8)) & (sat >= 55) & (v <= 175)
    m = ((dark | maroon) & (v >= 12)).astype(np.uint8) * 255
    k = np.ones((3, 3), np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)


def _fit_side(pts, a, b, tol0):
    """a-b doğrusuna yakın noktalara (işaretlerin dış kenarı) iki geçişle doğru oturtur."""
    L = np.linalg.norm(b - a)
    d = (b - a) / L
    p0, n, tol = a, np.array([-d[1], d[0]]), tol0
    line = None
    for _ in range(2):
        sel = pts[np.abs((pts - p0) @ n) < tol]
        if len(sel) < 6:
            return None
        vx, vy, x0, y0 = cv2.fitLine(sel.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        line = (np.array([x0, y0], float), np.array([vx, vy], float))
        p0, n, tol = line[0], np.array([-vy, vx], float), max(1.2, 0.6 * tol0)
    return line


def _quads_from_marks(P, check=None):
    """Dört bordo L işaretinden kâğıt adayları. Köşe = her L'nin dış köşesi; kenarlar L kollarının
    dış kenarlarına oturtulur (bordo ile zemin arası keskin: kâğıt zemine yakın renkte olsa da).
    Leke başına bilgiler bir kez hesaplanır; dörtlüler önce ucuz denetimlerden geçer."""
    from itertools import combinations
    s, vs = P.s, P.v_small
    mm = _mark_mask(P.small, P.ref_v)
    n_lab, lab, stats, cents = cv2.connectedComponentsWithStats(mm)
    mh, mw = mm.shape
    min_area = MIN_AREA_FRAC * mh * mw

    def _inside(i):   # kadraj kenarına değen leke köşe işareti sayılmaz
        x, y, bw, bh = stats[i, :4]
        return x > 1 and y > 1 and x + bw < mw - 1 and y + bh < mh - 1
    blobs = [i for i in range(1, n_lab) if 6 <= stats[i, cv2.CC_STAT_AREA] <= 0.03 * mh * mw and _inside(i)]
    blobs = sorted(blobs, key=lambda i: -stats[i, cv2.CC_STAT_AREA])[:MARK_MAX]
    if len(blobs) < 4:
        return []
    pts, med_v = {}, {}
    for i in blobs:
        x, y, bw, bh = stats[i, :4]
        sub = lab[y:y + bh, x:x + bw] == i
        ys, xs = np.nonzero(sub)
        pts[i] = np.column_stack([xs + x, ys + y]).astype(np.float64)
        med_v[i] = float(np.median(vs[y:y + bh, x:x + bw][sub]))
    inner = np.zeros_like(mm)
    out = []
    for combo in combinations(blobs, 4):
        cs = np.array([cents[i] for i in combo])
        mid = cs.mean(0)
        order = np.argsort(np.arctan2(cs[:, 1] - mid[1], cs[:, 0] - mid[0]))
        combo = [combo[k] for k in order]
        # her lekenin merkeze en uzak noktası: kâğıdın köşesi (kaba)
        rough = np.array([pts[i][np.argmax(((pts[i] - mid) ** 2).sum(1))] for i in combo])
        r32 = rough.astype(np.float32)
        if not cv2.isContourConvex(r32):
            continue
        sides = [np.linalg.norm(rough[k] - rough[k - 1]) for k in range(4)]
        quad_area = cv2.contourArea(r32)
        if min(sides) < 12 or quad_area < min_area:
            continue
        if max(stats[i, cv2.CC_STAT_AREA] for i in combo) > 0.2 * quad_area:
            continue        # köşe işareti kâğıdın küçük bir parçasıdır
        # İşaretler kâğıdın küçük bir kısmı: dörtgenin içi açık renkli (kâğıt) olmalı
        x0s, y0s = np.maximum(0, rough.min(0).astype(int))
        x1s, y1s = rough.max(0).astype(int) + 1
        win = inner[y0s:y1s, x0s:x1s]
        win[:] = 0
        cv2.fillConvexPoly(win, np.int32(rough - (x0s, y0s)), 255)
        mwin = mm[y0s:y1s, x0s:x1s]
        ins = win > 0
        if mwin[ins].mean() / 255.0 > 0.5:
            continue
        paper_v = vs[y0s:y1s, x0s:x1s][ins & (mwin == 0)]
        if paper_v.size == 0 or float(paper_v.mean()) < float(np.median([med_v[i] for i in combo])) + 40:
            continue        # içi işaretlerden belirgin açık değil: kâğıt değil
        q = rough / s
        if check is not None and not check(q):
            continue        # kaba köşeler bile A4'e benzemiyor: pahalı kenar hesabına girme
        # Tam çözünürlükte işaret konturları (bir kez hesaplanmış; yalnız bu dörtgenin çevresi)
        lo, hi = q.min(0) - 12, q.max(0) + 12
        allpts = P.mark_points()
        allpts = allpts[(allpts[:, 0] >= lo[0]) & (allpts[:, 0] <= hi[0]) &
                        (allpts[:, 1] >= lo[1]) & (allpts[:, 1] <= hi[1])]
        if len(allpts) < 24:
            continue
        lines = []
        for k in range(4):
            a, b = q[k], q[(k + 1) % 4]
            line = _fit_side(allpts, a, b, max(2.0, 0.012 * np.linalg.norm(b - a)))
            if line is None:
                break
            lines.append(line)
        if len(lines) < 4:
            continue
        center = q.mean(0)
        ends = np.r_[np.linspace(0.02, 0.10, 6), np.linspace(0.90, 0.98, 6)]   # yalnız işaret kolları
        for k, (p, d) in enumerate(lines):
            nrm = np.array([-d[1], d[0]])
            if (p - center) @ nrm < 0:
                nrm = -nrm
            off = _edge_offset(P.gray, p, d, nrm, q[k], q[(k + 1) % 4], fracs=ends, polarity=-1, rmax=3.0)
            lines[k] = (p + (0.5 if off is None else off) * nrm, d)   # olmazsa: kontur iç piksellerde
        corners = []
        for k in range(4):
            p = _intersect(lines[k - 1], lines[k])
            if p is None or np.linalg.norm(p - q[k]) > 0.1 * min(sides) / s + 4:
                break
            corners.append(p)
        if len(corners) == 4:
            out.append((quad_area, np.array(corners)))
    return out


def _quads_at(img, small, s, thr, gray):
    h, w = img.shape[:2]
    mask = _paper_mask(small, thr)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    found = []
    mh, mw = mask.shape
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < MIN_AREA_FRAC * mh * mw:
            continue
        hull_area = cv2.contourArea(cv2.convexHull(cnt))
        if hull_area <= 0 or area / hull_area < SOLIDITY_MIN:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        if x <= 1 or y <= 1 or x + bw >= mw - 1 or y + bh >= mh - 1:
            continue   # kâğıt kadrajdan taşıyor: köşeleri güvenilmez
        quad = _rough_quad(cnt)
        if quad is None:
            continue
        # Tam çözünürlükte, yalnız bu bölgede yeniden maske + kontur
        pad = 12
        x0, y0 = max(0, int(x / s) - pad), max(0, int(y / s) - pad)
        x1, y1 = min(w, int((x + bw) / s) + pad), min(h, int((y + bh) / s) + pad)
        roi = _paper_mask(img[y0:y1, x0:x1], thr)
        cs, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cs:
            continue
        big = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64) + (x0, y0)
        corners = _refine(big, quad / s, gray)
        if corners is not None:
            found.append((area, corners))
    return found


# ---------------------------------------------------------------- işaretli köşe
def corner_ink(img, corners, qidx):
    """corners[i] kâğıdın Q[qidx[i]] köşesi. Dönen: Q sırasıyla 4 köşenin mürekkep oranı."""
    k = INK_PX_PER_MM
    W, H = int(round(A4_W * 1000 * k)), int(round(A4_H * 1000 * k))
    dst = np.array([[(Q[j][0] + A4_W / 2) * 1000 * k, (A4_H / 2 - Q[j][1]) * 1000 * k] for j in qidx],
                   np.float32)
    M = cv2.getPerspectiveTransform(np.asarray(corners, np.float32), dst)
    flat = cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_LINEAR)
    hsv = cv2.cvtColor(flat, cv2.COLOR_BGR2HSV).astype(np.int32)
    mid = hsv[H // 4:3 * H // 4, W // 4:3 * W // 4]
    vref = float(np.median(mid[..., 2]))
    sref = float(np.median(mid[..., 1]))
    ink = (hsv[..., 2] < 0.7 * vref) | (hsv[..., 1] > sref + 60)
    p, a = int(INK_PATCH_MM * k), int(INK_INSET_MM * k)
    patch = {3: ink[a:a + p, a:a + p], 2: ink[a:a + p, W - a - p:W - a],
             1: ink[H - a - p:H - a, W - a - p:W - a], 0: ink[H - a - p:H - a, a:a + p]}
    return np.array([patch[j].mean() for j in range(4)])


def special_corner(f):
    """Diğer üçünden belirgin farklı köşenin Q numarası; yoksa None."""
    best, best_gap = None, 0.0
    for j in range(4):
        others = np.delete(f, j)
        gap = abs(f[j] - float(np.median(others)))
        if gap > best_gap and others.max() - others.min() <= 0.6 * gap:
            best, best_gap = j, gap
    return best if best_gap >= INK_MIN_GAP else None


# ---------------------------------------------------------------- 3B konum
def _similarity(src, dst):
    """dst ≈ s·R(θ)·src + t (2B). Dönen: s, θ, t, kök ortalama kare hata (dst biriminde)."""
    ms, md = src.mean(0), dst.mean(0)
    a_, b_ = src - ms, dst - md
    a = float((a_ * b_).sum())
    b = float((a_[:, 0] * b_[:, 1] - a_[:, 1] * b_[:, 0]).sum())
    th = math.atan2(b, a)
    s = math.hypot(a, b) / float((a_ ** 2).sum())
    R = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    t = md - s * (R @ ms)
    rms = float(np.sqrt((((src @ R.T) * s + t - dst) ** 2).sum(1).mean()))
    return s, th, t, rms


def solve(corners, intr, pose, img=None, max_rms=MAX_RMS):
    """Köşelerden kâğıdın ham dünyadaki yeri. None ya da dict:
    center (3), yaw (rad; kâğıdın +X ekseninin açısı), sure (işaretli köşe görüldü mü),
    yaw_alt (180° öbür çözüm), dist (kameraya uzaklık m), elev (bakış açısı, derece), rms (m), px."""
    R, c = camera_raw(pose)
    d = pixel_rays(corners, intr, R)
    if np.any(d[:, 2] > -1e-3):
        return None                    # köşelerden biri ufkun üstünde: yatay kâğıt olamaz
    P = c + d * (-1.0 / d[:, 2])[:, None]          # kameranın 1 m altındaki düzlem
    xy = P[:, :2]
    order = np.arange(4)
    area = 0.5 * float(np.sum(xy[:, 0] * np.roll(xy[:, 1], -1) - np.roll(xy[:, 0], -1) * xy[:, 1]))
    if area < 0:
        order = order[::-1]            # üstten bakınca saat yönünün tersine sırala
    best = None
    for k in (0, 1):                   # uzun/kısa kenar eşleşmesi (k ve k+2 aynı sonuç)
        qidx = (np.arange(4) + k) % 4
        s, th, t, rms = _similarity(Q[qidx], xy[order])
        if s <= 0:
            continue
        err = rms / s                  # gerçek boyda (m)
        if best is None or err < best[0]:
            best = (err, k, s, th, t)
    if best is None:
        return None
    err, k, s, th, t = best
    if err > max_rms:
        return None
    depth = 1.0 / s
    if not 0.05 < depth < 5.0:
        return None
    center_xy = c[:2] + (t - c[:2]) * depth
    center = np.array([center_xy[0], center_xy[1], c[2] - depth])
    horiz = float(np.linalg.norm(center_xy - c[:2]))
    res = {"center": center, "yaw": th, "yaw_alt": th + math.pi, "sure": False,
           "dist": float(np.linalg.norm(center - c)), "elev": math.degrees(math.atan2(depth, horiz)),
           "rms": err, "px": float(max(np.linalg.norm(corners[i] - corners[i - 1]) for i in range(4))),
           "corners": np.asarray(corners)}
    if img is not None:
        qidx_img = np.empty(4, int)
        qidx_img[order] = (np.arange(4) + k) % 4     # görüntü köşesi i -> Q köşesi
        try:
            f = corner_ink(img, corners, qidx_img)
        except cv2.error:
            f = None
        if f is not None:
            res["ink"] = f
            j = special_corner(f)
            if j is not None:
                res["sure"] = True
                if j not in TOP_CORNERS:   # işaretli köşe alt kenarda: kâğıt 180° ters
                    res["yaw"], res["yaw_alt"] = th + math.pi, th
    return res


def detect(jpeg, header):
    """JPEG + kare başlığı -> bulunan kâğıtlar (solve sonuçları), en büyüğü önce."""
    if cv2 is None:
        return []
    intr, pose = header.get("intr"), header.get("pose")
    if not intr or not pose:
        return []
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return []
    h, w = img.shape[:2]
    if abs(w - float(intr["w"])) > 1 or abs(h - float(intr["h"])) > 1:
        sx, sy = w / float(intr["w"]), h / float(intr["h"])
        intr = {"fx": float(intr["fx"]) * sx, "fy": float(intr.get("fy", intr["fx"])) * sy,
                "cx": float(intr["cx"]) * sx, "cy": float(intr["cy"]) * sy, "w": w, "h": h}
    P = _Prep(img)
    out = []
    # Önce kâğıdın kendi kenarı (hızlı, hassas); bulunamazsa köşe işaretleri (daha ağır)
    def rough_ok(q):   # köşe işaretleri: kaba köşelerle gevşek A4 denetimi (çoğu yanlış aday burada elenir)
        return solve(q, intr, pose, None, max_rms=0.03) is not None
    for source in (_bright_candidates, lambda P_: _mark_candidates(P_, rough_ok)):
        for corners, kind in _dedupe(source(P)):
            r = solve(corners, intr, pose, None)
            if r is not None:
                r["kind"] = kind
                out.append(r)
        if out:
            break
    # Aynı kâğıdın birden çok adayı: kâğıdın kendi kenarından bulunan (daha hassas) önce, sonra
    # köşe işaretlerinden; aynı türde A4'e en iyi uyan kalır
    out.sort(key=lambda r: (r["kind"], r["rms"]))
    kept = []
    for r in out:
        if all(np.linalg.norm(r["center"] - k["center"]) > 0.1 for k in kept):
            kept.append(r)
    res = []
    for r in kept:   # işaretli köşe yalnız seçilenler için (görüntü kâğıda açılır)
        rr = solve(r["corners"], intr, pose, img)
        if rr is not None:
            rr["kind"] = r["kind"]
            res.append(rr)
    res.sort(key=lambda r: -r["px"])
    return res
