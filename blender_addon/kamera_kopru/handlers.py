"""Blender olay dinleyicileri."""

import bpy
from bpy.app.handlers import persistent

from . import hybrid, scene_sync, sync


@persistent
def _on_depsgraph_update(scene, depsgraph):
    scene_sync.on_depsgraph_update(scene, depsgraph)
    hybrid.on_depsgraph_update(scene, depsgraph)


@persistent
def _on_load_post(*_args):
    # Başka bir dosya açıldı: tablettekileri yenisiyle değiştir
    scene_sync.reset_for_new_client()
    sync.clear_pending()
    hybrid.reset()
    hybrid.state.watching = False   # dosya açılınca etkinlik izleyici kapanır


@persistent
def _on_save_pre(*args):
    # Dosya kaydediliyor: danışanın beklettiği fotoğraflar klasöre yazılır ve aynı kayda girer
    path = next((a for a in args if isinstance(a, str) and a), None) or bpy.data.filepath
    sync.flush_pending(path)


_HANDLERS = (
    (bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update),
    (bpy.app.handlers.load_post, _on_load_post),
    (bpy.app.handlers.save_pre, _on_save_pre),
)


def register():
    for lst, fn in _HANDLERS:
        if fn not in lst:
            lst.append(fn)


def unregister():
    for lst, fn in _HANDLERS:
        if fn in lst:
            lst.remove(fn)
