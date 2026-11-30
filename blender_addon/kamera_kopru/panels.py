"""Arayüz panelleri (3B görünüm > yan panel > Tasarım Penceresi sekmesi)."""

import bpy

from . import alignment, sync


class _Base:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tasarım Penceresi"


class KAMERAKOPRU_PT_connection(_Base, bpy.types.Panel):
    bl_label = "Bağlantı"
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        st = sync.state
        running = st.server is not None
        connected = st.status == "Bağlı"

        box = layout.box()
        icon = 'CHECKMARK' if connected else ('TIME' if running else 'CANCEL')
        box.label(text=f"Durum: {st.status}", icon=icon)
        if running:
            address, via_tailscale = sync.address_info()
            row = box.row(align=True)
            row.label(text=f"Adres: {address}", icon='URL')
            row.operator("kamera_kopru.copy_address", text="", icon='COPYDOWN')
            if not via_tailscale:
                box.label(text="Tailscale kapalı: yalnız aynı Wi-Fi'den bağlanılabilir", icon='INFO')
        if connected and st.device:
            box.label(text=f"Cihaz: {st.device}")
        if st.save_info:
            row = box.row()
            row.alert = "kaydedilemedi" in st.save_info
            row.label(text=st.save_info, icon='FILE_TICK')
        if st.last_error:
            box.label(text=st.last_error, icon='ERROR')

        col = layout.column()
        col.scale_y = 1.3
        if running:
            col.operator("kamera_kopru.stop", icon='PAUSE')
        else:
            col.operator("kamera_kopru.start", icon='PLAY')


class KAMERAKOPRU_PT_position(_Base, bpy.types.Panel):
    bl_label = "Konum"
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        col = box.column(align=True)
        for text, icon, alert in alignment.status_lines():
            row = col.row()
            row.alert = alert
            row.label(text=text, icon=icon)
        props = context.scene.kamera_kopru
        n = len(alignment.paper_objects(context.scene))
        row = layout.row(align=True)
        row.prop(props, "paper_count")
        row.label(text=f"Kâğıtlar: {n} / {props.paper_count}")
        # kâğıt sayısı dolunca zemin düzlemi (yalnız tasarımcı görür)
        layout.operator("kamera_kopru.add_floor", icon='MESH_GRID')
        # "A4 Kâğıdı Ekle" kalktı; kâğıtlar (ilki dahil) telefonda yeşil çerçeve + "Ekle" ile eklenir


class KAMERAKOPRU_PT_photos(_Base, bpy.types.Panel):
    bl_label = "Fotoğraf"
    bl_order = 2

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = scene.kamera_kopru
        pending = len(sync.state.pending_captures)
        if pending:
            box = layout.box()
            box.alert = True   # kırmızı zemin: gözden kaçmasın
            col = box.column(align=True)
            col.label(text="Danışan fotoğraf çekti", icon='ERROR')
            col.label(text=f"Kaydetmek için dosyayı kaydedin ({pending} bekliyor)")
        layout.prop(props, "feed_alpha", slider=True)

        col = layout.column(align=True)
        live = props.camera
        col.operator("kamera_kopru.live", icon='RADIOBUT_ON',
                     depress=live is not None and scene.camera == live)
        for i, item in enumerate(props.photos):
            cam = item.camera
            if cam is None or scene.objects.get(cam.name) is not cam:
                continue   # kamerası silinmiş fotoğraf listede gösterilmez
            # Kameranın adı gösterilir: Outliner'da yapılan ad değişikliği burada da görünür
            op = col.operator("kamera_kopru.show_photo", text=cam.name, icon='IMAGE_DATA',
                              depress=scene.camera == cam)
            op.index = i

        col = layout.column()
        col.scale_y = 1.3
        col.operator("kamera_kopru.capture", icon='RENDER_STILL')


classes = (
    KAMERAKOPRU_PT_connection,
    KAMERAKOPRU_PT_position,
    KAMERAKOPRU_PT_photos,
)
