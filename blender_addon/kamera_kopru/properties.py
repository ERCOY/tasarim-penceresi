"""Eklenti ayarları (sahneye, .blend dosyasına kaydedilir)."""

import bpy
from bpy.props import CollectionProperty, FloatProperty, IntProperty, PointerProperty


def _alpha_changed(self, context):
    from . import photos
    photos.apply_alpha(self)


class KameraKopruPhoto(bpy.types.PropertyGroup):
    # name: listede görünen ad ("Fotoğraf 1")
    camera: PointerProperty(type=bpy.types.Object)


class KameraKopruProps(bpy.types.PropertyGroup):
    camera: PointerProperty(type=bpy.types.Object)  # iç kullanım: tabletin sürdüğü canlı kamera
    feed_alpha: FloatProperty(name="Saydamlık", default=1.0, min=0.0, max=1.0, update=_alpha_changed,
                              description="Arka plandaki mekân görüntüsünün saydamlığı")
    photos: CollectionProperty(type=KameraKopruPhoto)
    paper_count: IntProperty(name="Kâğıt sayısı", default=1, min=1, max=20,
                             description="Evde kaç referans kâğıt kullanılacak. Bu sayıya ulaşana kadar telefonun "
                                         "gördüğü yeni kâğıtlar kendiliğinden eklenir; sonra yenisi eklenmez")


classes = (
    KameraKopruPhoto,
    KameraKopruProps,
)
