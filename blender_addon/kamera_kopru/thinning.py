"""Tablete giden kopyanın hafifletilmesi (Blender'daki model DEĞİŞMEZ).

Sahnede tabletin çizeceği toplam üçgen (örnekler dahil) bütçeyi aşarsa her şekil orantılı
hafifletilir:
* Yaprak/çimen gibi çok parçalı şekiller (kartlar): kartlar parçalanmaz, bir kısmı bütün olarak
  bırakılır; kalanlar kendi merkezlerinde biraz büyütülür (uzaktan aynı yoğunlukta görünür).
* Az parçalı yüzeyler (gövde, saksı, zemin): köşe kümeleme ile sadeleştirme.
"""

import numpy as np

DRAW_BUDGET = 3_000_000   # tabletin bir karede çizeceği toplam üçgen (bütün örnekler dahil)
SHAPE_CAP = 800_000       # tek şeklin tablete giden kopyası en fazla bu kadar üçgen
# Oran basamakları: küçük değişikliklerde (bir kopya eklemek gibi) şekil yeniden üretilmez
STEPS = (1.0, 0.75, 0.5, 0.35, 0.25, 0.18, 0.12, 0.08, 0.05, 0.03, 0.02)
CARD_MIN_PARTS = 50       # bu kadar ayrı parçası olan alt parça "kart" sayılır


def step_ratio(r):
    """Oranı bir alttaki basamağa yuvarlar (bütçe aşılmasın)."""
    for s in STEPS:
        if s <= r + 1e-9:
            return s
    return STEPS[-1]


def ratios(shapes):
    """shapes: {kimlik: (şeklin üçgeni, örnek sayısı)} -> {kimlik: oran}."""
    total = sum(t * n for t, n in shapes.values())
    g = 1.0 if total <= DRAW_BUDGET else DRAW_BUDGET / total
    out = {}
    for k, (t, n) in shapes.items():
        r = g
        if t * r > SHAPE_CAP:
            r = SHAPE_CAP / t
        out[k] = step_ratio(r) if r < 1.0 else 1.0
    return out


def tri_components(tri_loops, loop_vert):
    """Bağlı parçalar (ortak köşe ile). Dönen: (parça kimlikleri, üçgen başına parça sırası)."""
    tv = loop_vert[tri_loops]
    nv = int(tv.max()) + 1
    lab = np.arange(nv, dtype=np.int64)
    for _ in range(40):          # etiket yayma; çok uzun parçalar bölünebilir (sorun değil)
        m = lab[tv].min(axis=1)
        new = lab.copy()
        for k in range(3):
            np.minimum.at(new, tv[:, k], m)
        new = new[new]
        if np.array_equal(new, lab):
            break
        lab = new
    uniq, cinv = np.unique(lab[tv[:, 0]], return_inverse=True)
    return uniq, cinv.ravel()


def card_thin(tri_loops, cinv, uniq, pos, ratio):
    """Kartların bir kısmını bütün olarak bırakır, kalanları büyütür. pos (köşe başına konum) yerinde
    değiştirilir. Dönen: kalan üçgenler."""
    ntri = len(tri_loops)
    r = ((uniq * 2654435761) % 1000003) / 1000003.0     # parçaya sabit "rastgele" sayı: seçim değişmez
    keep = (r < ratio)[cinv]
    if not keep.any():
        keep[0] = True
    kept = tri_loops[keep]
    s = min(1.5, (ntri / max(int(keep.sum()), 1)) ** 0.5)
    if s > 1.01:
        corners = kept.ravel()
        cid = np.repeat(cinv[keep], 3)
        nc = int(cid.max()) + 1
        sums = np.zeros((nc, 3))
        np.add.at(sums, cid, pos[corners])
        cnt = np.bincount(cid, minlength=nc).astype(np.float64)
        ctr = (sums / np.maximum(cnt, 1)[:, None]).astype(np.float32)
        pos[corners] = ctr[cid] + (pos[corners] - ctr[cid]) * s
    return kept


def cluster_decimate(tri_loops, pos, target_tris):
    """Köşe kümeleme: aynı ızgara hücresindeki köşeler hücre ortalamasına birleşir, çökmüş üçgenler
    atılır. Hücre boyu ikili aramayla bulunur. pos (köşe başına) yerinde değiştirilir."""
    ntri = len(tri_loops)
    if ntri <= target_tris:
        return tri_loops
    corners = np.unique(tri_loops.ravel())
    p = pos[corners].astype(np.float64)
    lo = p.min(axis=0)
    diag = float(np.linalg.norm(p.max(axis=0) - lo)) or 1.0
    rel = p - lo
    remap = np.full(len(pos), -1, np.int64)
    remap[corners] = np.arange(len(corners))
    tl = remap[tri_loops]

    def keys_for(cell):
        g = np.floor(rel / cell).astype(np.int64)
        return (g[:, 0] << 42) ^ (g[:, 1] << 21) ^ g[:, 2]

    def survivors(keys):
        k = keys[tl]
        return (k[:, 0] != k[:, 1]) & (k[:, 1] != k[:, 2]) & (k[:, 0] != k[:, 2])

    a, b = diag / 4000.0, diag / 4.0
    best = None
    for _ in range(14):
        cell = (a * b) ** 0.5
        keys = keys_for(cell)
        keep = survivors(keys)
        cnt = int(keep.sum())
        if cnt > target_tris:
            a = cell
        else:
            b = cell
            best = (keys, keep)
            if cnt > target_tris * 0.8:
                break
    if best is None:
        keys = keys_for(b); best = (keys, survivors(keys))
    keys, keep = best
    uniq, inv = np.unique(keys, return_inverse=True)
    inv = inv.ravel()
    sums = np.zeros((len(uniq), 3))
    np.add.at(sums, inv, p)
    cnts = np.bincount(inv, minlength=len(uniq)).astype(np.float64)
    centers = (sums / cnts[:, None]).astype(np.float32)
    pos[corners] = centers[inv]
    return tri_loops[keep]


def thin(tri_loops, loop_vert, pos, ratio):
    """Bir alt parçayı (aynı malzemeli üçgenler) orana göre hafifletir. pos yerinde değişir."""
    if ratio >= 0.999 or len(tri_loops) < 64:
        return tri_loops
    uniq, cinv = tri_components(tri_loops, loop_vert)
    if len(uniq) >= CARD_MIN_PARTS:
        return card_thin(tri_loops, cinv, uniq, pos, ratio)
    return cluster_decimate(tri_loops, pos, max(16, int(len(tri_loops) * ratio)))
