"""Ortam (World) görüntüsünü AYRI, arka planda çalışan bir Blender'da çıkarır.

Kullanıcının Blender'ı beklemez, dosyası ve "Render Result"ı değişmez. environment.py çağırır:
    blender -b --factory-startup --python env_render.py -- <world.blend> <çıktı klasörü> <gen> <yük>

Çıktı:
    sky.npy   : (yük, gen, 3) float32 doğrusal ışıma; satır 0 = alt (-Z), sütun 0 = -X yönü,
                yön: d = (cos(el)*cos(az), cos(el)*sin(az), sin(el)),
                az = (sütun+0.5)/gen*2π - π, el = (satır+0.5)/yük*π - π/2   (Blender dünyası, Z yukarı)
    sun.json  : {"dir": [x,y,z], "irr": [r,g,b]}  Sky Texture güneşi (görüntüden çıkarılıp ayrıca ölçülür)
"""

import json
import math
import os
import sys

import bpy
import numpy as np


def _sun_dir(node):
    if node.sky_type in ('PREETHAM', 'HOSEK_WILKIE'):
        d = node.sun_direction
        n = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2) or 1.0
        return [d[0] / n, d[1] / n, d[2] / n]
    el, rot = node.sun_elevation, node.sun_rotation
    return [math.cos(el) * math.sin(rot), math.cos(el) * math.cos(rot), math.sin(el)]


def _render(scene, path):
    bpy.ops.render.render(write_still=False)
    bpy.data.images['Render Result'].save_render(path)
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)[:, :, :3].copy()


def main(src, out_dir, w, h):
    with bpy.data.libraries.load(src, link=False) as (data_from, data_to):
        data_to.worlds = list(data_from.worlds)
    world = data_to.worlds[0] if data_to.worlds else None

    scene = bpy.context.scene
    for ob in list(scene.objects):
        bpy.data.objects.remove(ob)
    scene.world = world
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = False
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.film_transparent = False

    cam_data = bpy.data.cameras.new("pano")
    cam = bpy.data.objects.new("pano", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam

    # Güneşli gökyüzü: güneş diski küçük olduğu için görüntüde gürültülü çıkar; diski kapatıp
    # gökyüzünü ayrı, güneşi ayrı (dar açılı ikinci çekimle) ölçeriz.
    sky_nodes = []
    if world is not None and world.use_nodes and world.node_tree:
        sky_nodes = [n for n in world.node_tree.nodes if n.type == 'TEX_SKY' and getattr(n, "sun_disc", False)]
    for n in sky_nodes:
        n.sun_disc = False

    # 1) Panorama (eş-dikdörtgen). Kamera +X'e bakar, Z yukarı.
    cam_data.type = 'PANO'
    cam_data.panorama_type = 'EQUIRECTANGULAR'
    cam.rotation_euler = (math.pi / 2, 0.0, -math.pi / 2)
    scene.render.resolution_x, scene.render.resolution_y = w, h
    sky = _render(scene, os.path.join(out_dir, "sky.exr"))
    # Kamera +X'e bakınca görüntünün ortası +X, sol kenarı -X'tir; bizim düzenimizde
    # sütun 0 = az -π (-X), orta = az 0 (+X). Blender panoramasında yatay yön ters (sağa doğru az azalır).
    sky = sky[:, ::-1, :]
    np.save(os.path.join(out_dir, "sky.npy"), sky.astype(np.float32))

    sun = None
    if sky_nodes:
        node = sky_nodes[0]
        node.sun_disc = True
        d = _sun_dir(node)
        if d[2] > -0.05:
            fov = max(node.sun_size * 4.0, math.radians(1.0))
            cam_data.type = 'PERSP'
            cam_data.lens_unit = 'FOV'
            cam_data.angle = fov
            scene.render.resolution_x = scene.render.resolution_y = 32
            scene.cycles.samples = 64
            from mathutils import Vector
            cam.location = (0, 0, 0)
            cam.rotation_euler = Vector(d).to_track_quat('-Z', 'Y').to_euler()
            with_sun = _render(scene, os.path.join(out_dir, "sun.exr"))
            node.sun_disc = False
            without = _render(scene, os.path.join(out_dir, "sun0.exr"))
            # Görüş alanının katı açısı (küçük açı yaklaşımı) x ortalama fark ışıması = ışınım
            omega = fov * fov
            irr = np.maximum((with_sun - without).reshape(-1, 3).mean(axis=0), 0.0) * omega
            sun = {"dir": d, "irr": [float(c) for c in irr]}
    with open(os.path.join(out_dir, "sun.json"), "w") as f:
        json.dump(sun, f)


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:]
    main(argv[0], argv[1], int(argv[2]), int(argv[3]))
