"""Tasarım Penceresi (eski adı Kamera Köprü): tablet kamerasıyla Blender kamerasını eş zamanlı sürer, tablet görüntüsünü
kameranın arka planında gösterir ve sahnedeki objeleri tablete gönderir.

Dosyalar
--------
__init__.py    kayıt / kaldırma (bu dosya)
properties.py  ayarlar
operators.py   butonlar
panels.py      arayüz panelleri
handlers.py    Blender olay dinleyicileri (sahne değişikliği, dosya açma)
photos.py      fotoğraf çekme, fotoğraf ve canlı görünüm arasında geçiş
sync.py        kamera senkronu ve arka plan görüntüsü
scene_sync.py  objeleri tablete gönderme
materials.py   malzemeden tablete gidecek bilgiyi çıkarma (renk, doku, pürüzlülük, metal, normal map…)
environment.py ortam ışığı (World) ve sahne ışıklarını tablete gönderme
thinning.py    tablete giden kopyayı hafifletme (Blender modeli değişmez)
hybrid.py      hibrit render: tablet sabitken EEVEE görüntüsünü tablete gönderme
alignment.py   konumlama: A4 kâğıtlarla tablet dünyasını sahneye oturtma
paper.py       tablet görüntüsünde A4 kâğıdı bulma (OpenCV, arka plan iş parçacığı)
device.py      bağlanan cihazın gücüne göre giden model miktarı
env_render.py  World'ü arka planda ayrı bir Blender'da panoramaya çeviren betik
ws_server.py   ağ bağlantısı (WebSocket sunucusu)
"""

import bpy
from bpy.props import PointerProperty

from . import handlers, operators, panels, properties, sync

_classes = (
    *properties.classes,
    *operators.classes,
    *panels.classes,
)


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.kamera_kopru = PointerProperty(type=properties.KameraKopruProps)
    handlers.register()


def unregister():
    handlers.unregister()
    sync.stop()
    del bpy.types.Scene.kamera_kopru
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
