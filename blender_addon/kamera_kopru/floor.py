"""Zemin ve tasarımcıya özel nesneler.

* Kâğıtlar zemine yapışıktır: hepsi z = 0'da durur (yükseklikleri kilitli).
* "Zemin ekle" (panel): kâğıt sayısı paneldeki sayıya ulaşınca kâğıtları 1 m payla kapsayan, 50 cm kafesli
  "Zemin" düzlemi z = 0'a konur. Yalnız tasarımcı içindir: seçilemez, render'a girmez. Yeniden basılınca
  eski Zemin yenisiyle değişir (kâğıtlar kaydırıldıysa).
* Kâğıtlar ve Zemin müşterinin telefonuna gönderilmez, hibrit görüntüde de çizilmez (designer_only).
  Kâğıtların konumu hizalama ve sunum kaydı için ayrıca gider.
"""

import math

import bpy
from mathutils import Vector

from . import alignment

FLOOR_NAME = "Zemin"
FLOOR_PROP = "kamera_kopru_zemin"
MARGIN = 1.0       # Zemin kâğıtların bu kadar dışına taşar (m)
CELL = 0.5         # kafes aralığı (m)
MAX_CELLS = 200    # bir kenarda en fazla bu kadar kare


def designer_only(obj):
    """Yalnız tasarımcının gördüğü nesne mi (kâğıt ya da Zemin)?"""
    try:
        return bool(obj.get(alignment.PROP) or obj.get(FLOOR_PROP))
    except ReferenceError:
        return False


def snap_papers(scene):
    """Zeminden kalkmış kâğıtları z = 0'a indirir ve yüksekliklerini kilitler. İndirilen sayı."""
    n = 0
    for o in alignment.paper_objects(scene):
        if abs(o.location.z) > 1e-6 and o.parent is None:
            o.location.z = 0.0
            n += 1
        if not o.lock_location[2]:
            o.lock_location[2] = True
    return n


def floor_objects(scene=None):
    objs = scene.objects if scene is not None else bpy.data.objects
    return [o for o in objs if o.get(FLOOR_PROP)]


def can_add(scene):
    """(eklenebilir mi, neden değilse açıklama)."""
    n = len(alignment.paper_objects(scene))
    need = alignment.paper_count(scene)
    if n < need:
        return False, f"Zemin için {need} kâğıt gerekli (sahnede {n})"
    return True, ""


def add_floor(scene):
    """Kâğıtlardan Zemin'i oluşturur (varsa yenisiyle değiştirir). Oluşan obje."""
    snap_papers(scene)
    papers = alignment.paper_objects(scene)
    xs, ys = [], []
    for p in papers:
        for c in p.bound_box:
            w = p.matrix_world @ Vector(c)
            xs.append(w.x); ys.append(w.y)
    # Kafes çizgileri dünya ızgarasına oturur (ilk kâğıt 0,0,0'da)
    x0 = math.floor((min(xs) - MARGIN) / CELL) * CELL
    x1 = math.ceil((max(xs) + MARGIN) / CELL) * CELL
    y0 = math.floor((min(ys) - MARGIN) / CELL) * CELL
    y1 = math.ceil((max(ys) + MARGIN) / CELL) * CELL
    nx = max(1, min(MAX_CELLS, round((x1 - x0) / CELL)))
    ny = max(1, min(MAX_CELLS, round((y1 - y0) / CELL)))
    dx, dy = (x1 - x0) / nx, (y1 - y0) / ny
    verts = [(x0 + i * dx, y0 + j * dy, 0.0) for j in range(ny + 1) for i in range(nx + 1)]
    faces = [(j * (nx + 1) + i, j * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i + 1, (j + 1) * (nx + 1) + i)
             for j in range(ny) for i in range(nx)]

    # Eski Zemin (varsa) kalkar
    for o in floor_objects(scene):
        me = o.data
        bpy.data.objects.remove(o)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)

    me = bpy.data.meshes.new(FLOOR_NAME)
    me.from_pydata(verts, [], faces)
    me.update()
    obj = bpy.data.objects.new(FLOOR_NAME, me)
    obj[FLOOR_PROP] = 1
    coll = papers[0].users_collection[0] if papers and papers[0].users_collection else scene.collection
    coll.objects.link(obj)
    obj.display_type = 'WIRE'      # kamera görüntüsünü kapatmaz
    obj.hide_select = True         # yanlışlıkla taşınmasın
    obj.hide_render = True         # render'a girmez
    obj.lock_location = obj.lock_rotation = obj.lock_scale = (True, True, True)
    return obj
