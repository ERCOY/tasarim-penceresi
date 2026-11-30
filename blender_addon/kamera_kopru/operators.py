"""Butonlar."""

import bpy
from bpy.props import IntProperty

from . import floor, hybrid, photos, sync


class KAMERAKOPRU_OT_start(bpy.types.Operator):
    bl_idname = "kamera_kopru.start"
    bl_label = "Bağlantıyı Başlat"
    bl_description = "Tabletin bağlanabilmesi için sunucuyu başlatır"

    def execute(self, context):
        sync.ensure_camera(context.scene.kamera_kopru)
        try:
            sync.start()
        except OSError as exc:
            self.report({'ERROR'}, f"Sunucu başlatılamadı: {exc}")
            return {'CANCELLED'}
        try:
            bpy.ops.kamera_kopru.input_watch('INVOKE_DEFAULT')
        except RuntimeError:
            pass
        return {'FINISHED'}


class KAMERAKOPRU_OT_input_watch(bpy.types.Operator):
    """Tasarımcının fare/klavye kullanımını izler (hibrit render, çalışırken alınmasın diye).
    Olayları engellemez."""
    bl_idname = "kamera_kopru.input_watch"
    bl_label = "Tasarım Penceresi etkinlik izleyici"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if hybrid.state.watching:
            return {'CANCELLED'}
        hybrid.state.watching = True
        hybrid.note_input()
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if sync.state.server is None or not hybrid.state.watching:
            hybrid.state.watching = False
            return {'CANCELLED'}
        t = event.type
        if not (t.startswith('TIMER') or t in {'NONE', 'WINDOW_DEACTIVATE'}):
            hybrid.note_input()
        return {'PASS_THROUGH'}


class KAMERAKOPRU_OT_stop(bpy.types.Operator):
    bl_idname = "kamera_kopru.stop"
    bl_label = "Bağlantıyı Durdur"

    def execute(self, context):
        sync.stop()
        return {'FINISHED'}


class KAMERAKOPRU_OT_copy_address(bpy.types.Operator):
    bl_idname = "kamera_kopru.copy_address"
    bl_label = "Kopyala"
    bl_description = "Tablete girilecek adresi panoya kopyalar"

    def execute(self, context):
        address = sync.server_address()
        context.window_manager.clipboard = address
        self.report({'INFO'}, f"Adres kopyalandı: {address}")
        return {'FINISHED'}


class KAMERAKOPRU_OT_live(bpy.types.Operator):
    bl_idname = "kamera_kopru.live"
    bl_label = "Canlı"
    bl_description = "Tabletle canlı takibe döner"

    def execute(self, context):
        photos.show_live(context)
        return {'FINISHED'}


class KAMERAKOPRU_OT_capture(bpy.types.Operator):
    bl_idname = "kamera_kopru.capture"
    bl_label = "Fotoğraf Çek"
    bl_description = "Tablet görüntüsünü, o anki kamerayla birlikte proje klasörüne kaydeder"

    @classmethod
    def poll(cls, context):
        # Buton soluksa nedeni, üzerine gelince açıklamada görünür
        if photos.photo_folder() is None:
            cls.poll_message_set("Fotoğraf çekmek için önce dosyayı kaydedin")
            return False
        if sync.state.latest_frame is None:
            cls.poll_message_set("Tablet görüntüsü yok")
            return False
        return True

    def execute(self, context):
        error = photos.capture(context.scene)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class KAMERAKOPRU_OT_show_photo(bpy.types.Operator):
    bl_idname = "kamera_kopru.show_photo"
    bl_label = "Fotoğrafı Göster"
    bl_description = "Bu fotoğrafın kamerasına geçer ve fotoğrafı arka planda gösterir"

    index: IntProperty(options={'HIDDEN'})

    def execute(self, context):
        photos.show_photo(context, self.index)
        return {'FINISHED'}


class KAMERAKOPRU_OT_add_floor(bpy.types.Operator):
    bl_idname = "kamera_kopru.add_floor"
    bl_label = "Zemin Ekle"
    bl_description = ("Kâğıtlardan zemin düzlemini (z = 0) oluşturur; varsa yenisiyle değiştirir. "
                      "Yalnız tasarımcı görür, telefona gitmez")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ok, why = floor.can_add(context.scene)
        if not ok:
            cls.poll_message_set(why)
        return ok

    def execute(self, context):
        obj = floor.add_floor(context.scene)
        self.report({'INFO'}, f"{obj.name} eklendi")
        return {'FINISHED'}


classes = (
    KAMERAKOPRU_OT_add_floor,
    KAMERAKOPRU_OT_start,
    KAMERAKOPRU_OT_input_watch,
    KAMERAKOPRU_OT_stop,
    KAMERAKOPRU_OT_copy_address,
    KAMERAKOPRU_OT_live,
    KAMERAKOPRU_OT_capture,
    KAMERAKOPRU_OT_show_photo,
)
