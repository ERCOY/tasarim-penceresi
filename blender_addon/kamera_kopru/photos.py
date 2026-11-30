"""Fotoğraflar: tablet görüntüsünü, çekildiği andaki kamerayla birlikte saklar.

Fotoğraflar .blend dosyasının yanındaki "<dosya adı>_fotograflar" klasörüne JPEG olarak
kaydedilir (.blend hafif kalır) ve göreli yolla bağlanır. Her fotoğrafın sabit bir kamerası
olur; bu kameralar "Tasarım Penceresi Fotoğraflar" koleksiyonunda toplanır.
"""

import os
import re

import bpy

from . import sync

COLLECTION_NAME = "Tasarım Penceresi Fotoğraflar"
OLD_COLLECTION_NAME = "Kamera Köprü Fotoğraflar"   # eski ad: eski dosyalarda yeni ada çevrilir
_FILE_RE = re.compile(r"^Fotograf_(\d+)\.jpg$", re.IGNORECASE)


def photo_folder(blend_path=None):
    """Fotoğraf klasörü. Dosya hiç kaydedilmemişse None.
    blend_path: kaydedilmek üzere olan dosyanın yolu (kayıt anında, bpy.data.filepath henüz eski)."""
    path = blend_path or bpy.data.filepath
    if not path:
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    return os.path.join(os.path.dirname(path), f"{stem}_fotograflar")


def _next_number(folder):
    used = [int(m.group(1)) for f in os.listdir(folder) if (m := _FILE_RE.match(f))]
    return max(used, default=0) + 1


def _next_display_name():
    """Kullanılmayan en küçük "Fotoğraf N" adı. Adı değiştirilen fotoğrafların numaraları
    boşa çıkar ve yeniden kullanılır; yeni bir dosyada ilk fotoğraf "Fotoğraf 1" olur.
    (Diskteki dosya adı bundan bağımsız, sıralıdır: eski fotoğrafların üzerine yazılmaz.)"""
    taken = {obj.name for obj in bpy.data.objects}
    n = 1
    while f"Fotoğraf {n}" in taken:
        n += 1
    return f"Fotoğraf {n}"


def _collection(scene):
    coll = bpy.data.collections.get(COLLECTION_NAME)
    if coll is None and bpy.data.collections.get(OLD_COLLECTION_NAME) is not None:
        coll = bpy.data.collections[OLD_COLLECTION_NAME]
        coll.name = COLLECTION_NAME
    if coll is None:
        coll = bpy.data.collections.new(COLLECTION_NAME)
    if scene.collection.children.get(coll.name) is None:
        scene.collection.children.link(coll)
    return coll


def set_background(cam, img, alpha):
    data = cam.data
    data.show_background_images = True
    data.background_images.clear()
    bg = data.background_images.new()
    bg.image = img
    bg.source = 'IMAGE'
    bg.display_depth = 'BACK'
    bg.frame_method = 'STRETCH'
    bg.alpha = alpha


def capture(scene, frame=None, blend_path=None):
    """Tablet görüntüsünü kaydeder ve sabit kamerasını oluşturur. Hata metni ya da None döner.
    frame: (başlık, jpeg). Verilmezse son gelen canlı kare kullanılır (tasarımcı çekimi);
    tablettan çekimde tabletin deklanşöre basıldığı andaki karesi gelir."""
    folder = photo_folder(blend_path)
    if folder is None:
        return "Fotoğraf çekmek için önce dosyayı kaydedin"
    frame = frame or sync.state.latest_frame
    if not frame or not frame[1]:
        return "Tablet görüntüsü yok"
    header, jpeg = frame
    props = scene.kamera_kopru
    live = sync.ensure_camera(props)

    os.makedirs(folder, exist_ok=True)
    n = _next_number(folder)
    path = os.path.join(folder, f"Fotograf_{n:03d}.jpg")
    with open(path, "wb") as f:
        f.write(jpeg)

    name = _next_display_name()
    img = bpy.data.images.load(path, check_existing=False)
    img.name = os.path.splitext(os.path.basename(path))[0]   # görüntü adı = dosya adı
    try:   # göreli yol: klasör .blend ile birlikte taşınabilsin
        base = os.path.dirname(blend_path or bpy.data.filepath)
        img.filepath = "//" + os.path.relpath(path, base).replace("\\", "/")
    except ValueError:   # farklı sürücü: mutlak yol kalır
        pass

    # Görüntünün çekildiği andaki kamera (karenin kendi pozu ve lensi)
    data = live.data.copy()
    data.name = name
    cam = bpy.data.objects.new(name, data)
    intr = header.get("intr")
    if intr:
        sync.apply_intrinsics(cam, intr)
    pose = header.get("pose")
    cam.matrix_world = (sync.world_camera_matrix(pose["t"], pose["q"]) if pose
                        else live.matrix_world.copy())
    set_background(cam, img, props.feed_alpha)
    _collection(scene).objects.link(cam)

    item = props.photos.add()
    item.name = name
    item.camera = cam
    return None


def _view_through(context, cam):
    context.scene.camera = cam
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.region_3d.view_perspective = 'CAMERA'


def show_photo(context, index):
    props = context.scene.kamera_kopru
    if not 0 <= index < len(props.photos):
        return
    cam = props.photos[index].camera
    if cam is not None:
        _view_through(context, cam)


def show_live(context):
    _view_through(context, sync.ensure_camera(context.scene.kamera_kopru))


def apply_alpha(props):
    """Saydamlık hem canlı görüntüye hem tüm fotoğraflara uygulanır."""
    cams = [props.camera] + [p.camera for p in props.photos]
    for cam in cams:
        if cam and cam.type == 'CAMERA':
            for bg in cam.data.background_images:
                bg.alpha = props.feed_alpha
