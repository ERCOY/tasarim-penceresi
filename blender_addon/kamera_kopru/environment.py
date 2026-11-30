"""Ortam ışığı ve sahne ışıkları -> tablet.

World (gökyüzü, HDRI, düz renk… ne olursa) arka planda AYRI bir Blender'da Cycles ile küçük bir
panoramaya çevrilir (env_render.py). Kullanıcının Blender'ı beklemez; dosyası değişmez.
Sky Texture'ın güneşi ayrıca ölçülür ve yönlü ışık olarak gönderilir.

Mesajlar (Blender -> tablet)
    İkili, tür 11 (ortam):
        [1B=11][4B başlık uzunluğu][başlık JSON][float32 gen*yük*3, little-endian]
        başlık: {"w": gen, "h": yük, "sh": [27], "rot": [9]}
        harita Blender dünyasında (Z yukarı); düzeni env_render.py'de. sh: ışınım (irradiance) için
        9 küresel harmonik katsayısı (r,g,b sırayla, Blender dünyasında). rot: ARCore -> Blender (satır sıralı).
    Metin:
        {"type": "lights", "exposure": 2^pozlama, "view": 0 Standard | 1 AgX/Filmic,
         "lights": [{"k": 0 güneş | 1 nokta/spot | 2 alan, "p": konum, "d": yön, "c": renk*güç,
                     "co": dış koni cos, "ci": iç koni cos}]}   (ARCore dünyasında)
        güneş: d = ışığa doğru yön, c = ışınım (W/m²). nokta/spot: c = ışık şiddeti (W/sr),
        d = spotun baktığı yön. alan: d = yüzeyin baktığı yön, c = dik doğrultudaki şiddet.
"""

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time

import bpy
import numpy as np
from mathutils import Vector

ENV_W, ENV_H = 128, 64
MAX_LIGHTS = 8
LIGHTS_INTERVAL = 0.1
DEBOUNCE = 0.5
TIMEOUT = 120.0
_RENDER_SCRIPT = os.path.join(os.path.dirname(__file__), "env_render.py")


class _EnvState:
    def __init__(self):
        self.proc = None
        self.tmp = None
        self.started = 0.0
        self.dirty = True
        self.last_dirty = 0.0
        self.msg = None
        self.sent = False
        self.sun = None             # {"dir": Blender dünyasında, "irr": [3]}
        self.world_name = None
        self.last_lights = 0.0
        self.lights_payload = None
        self.error = ""
        self.msg_sky = None
        self.sky = None             # son panorama (hizalama dönünce mesaj yeniden kurulur)
        self.msg_rot = None         # mesajdaki dönüş


env_state = _EnvState()


def mark_dirty():
    env_state.dirty = True
    env_state.last_dirty = time.monotonic()


def reset_for_new_client():
    env_state.sent = False
    env_state.lights_payload = None


def shutdown():
    st = env_state
    if st.proc is not None and st.proc.poll() is None:
        try:
            st.proc.kill()
        except Exception:
            pass
    st.proc = None
    _cleanup()


def _cleanup():
    if env_state.tmp:
        shutil.rmtree(env_state.tmp, ignore_errors=True)
        env_state.tmp = None


# ---------------------------------------------------------------- küresel harmonikler
def directions(w=ENV_W, h=ENV_H):
    az = (np.arange(w) + 0.5) / w * 2.0 * np.pi - np.pi
    el = (np.arange(h) + 0.5) / h * np.pi - np.pi / 2.0
    A, E = np.meshgrid(az, el)
    d = np.stack([np.cos(E) * np.cos(A), np.cos(E) * np.sin(A), np.sin(E)], -1)
    solid = (2.0 * np.pi / w) * (np.pi / h) * np.cos(E)
    return d, solid


def sh_basis(d):
    x, y, z = d[..., 0], d[..., 1], d[..., 2]
    return np.stack([
        0.282095 * np.ones_like(x),
        0.488603 * y, 0.488603 * z, 0.488603 * x,
        1.092548 * x * y, 1.092548 * y * z, 0.315392 * (3.0 * z * z - 1.0),
        1.092548 * x * z, 0.546274 * (x * x - y * y)], -1)


def irradiance_sh(sky):
    """Ortam haritasından ışınım katsayıları (9x3). E(n) = Σ k_i Y_i(n)."""
    h, w, _ = sky.shape
    d, solid = directions(w, h)
    Y = sh_basis(d)                                   # h, w, 9
    L = np.einsum('hwk,hwc,hw->kc', Y, sky, solid)    # ışıma katsayıları
    band = np.array([np.pi] + [2.0 * np.pi / 3.0] * 3 + [np.pi / 4.0] * 5)[:, None]
    return (L * band).astype(np.float32)


# ---------------------------------------------------------------- ortam mesajı
def build_env_message(sky, blender_to_ar):
    sky = np.ascontiguousarray(sky, dtype=np.float32)
    h, w, _ = sky.shape
    sh = irradiance_sh(sky)
    rot = blender_to_ar.inverted().to_3x3()
    header = json.dumps({"w": int(w), "h": int(h),
                         "sh": [round(float(v), 6) for v in sh.ravel()],
                         "rot": [round(rot[r][c], 6) for r in range(3) for c in range(3)]}).encode("utf-8")
    return b"\x0b" + struct.pack("!I", len(header)) + header + sky.astype("<f4").tobytes()


def _rot_key(blender_to_ar):
    m = blender_to_ar.to_3x3()
    return tuple(round(m[r][c], 4) for r in range(3) for c in range(3))


def _start(scene):
    st = env_state
    _cleanup()
    world = scene.world
    st.dirty = False
    if world is None:
        st.sun = None
        st.msg_sky = np.zeros((ENV_H, ENV_W, 3), np.float32)
        return None
    st.tmp = tempfile.mkdtemp(prefix="kamera_kopru_ortam_")
    src = os.path.join(st.tmp, "world.blend")
    bpy.data.libraries.write(src, {world}, path_remap='ABSOLUTE', fake_user=True)
    cmd = [bpy.app.binary_path, "-b", "--factory-startup", "--python", _RENDER_SCRIPT,
           "--", src, st.tmp, str(ENV_W), str(ENV_H)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    st.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, creationflags=flags)
    st.started = time.monotonic()
    return st.proc


def _finish(blender_to_ar):
    st = env_state
    try:
        sky = np.load(os.path.join(st.tmp, "sky.npy"))
        with open(os.path.join(st.tmp, "sun.json")) as f:
            st.sun = json.load(f)
        sky = np.nan_to_num(np.maximum(sky, 0.0), nan=0.0, posinf=0.0)
        st.sky, st.msg_rot = sky, _rot_key(blender_to_ar)
        st.msg = build_env_message(sky, blender_to_ar)
        st.sent = False
        st.lights_payload = None   # güneş değişmiş olabilir
        st.error = ""
    except Exception as exc:
        st.error = f"Ortam ışığı okunamadı: {exc}"
    _cleanup()


def tick(server, scene, blender_to_ar):
    st = env_state
    now = time.monotonic()
    wname = scene.world.name_full if scene.world else ""
    if wname != st.world_name:
        st.world_name = wname
        st.dirty = True

    if st.proc is not None:
        code = st.proc.poll()
        if code is None:
            if now - st.started > TIMEOUT:
                shutdown()
                st.error = "Ortam ışığı zaman aşımı"
        else:
            st.proc = None
            if code == 0:
                _finish(blender_to_ar)
            else:
                st.error = f"Ortam ışığı hesaplanamadı (kod {code})"
                _cleanup()

    if st.dirty and st.proc is None and now - st.last_dirty >= DEBOUNCE:
        if _start(scene) is None:   # World yok: karanlık ortam
            st.sky, st.msg_rot = st.msg_sky, _rot_key(blender_to_ar)
            st.msg = build_env_message(st.msg_sky, blender_to_ar)
            st.sent = False
            st.lights_payload = None

    # Hizalama (A4 kâğıt) sahneyi döndürdüyse ortam haritasının yönü de değişir
    if st.sky is not None and st.msg_rot != _rot_key(blender_to_ar):
        st.msg_rot = _rot_key(blender_to_ar)
        st.msg = build_env_message(st.sky, blender_to_ar)
        st.sent = False

    if st.msg is not None and not st.sent:
        server.send_binary(st.msg, key="env")
        st.sent = True

    if now - st.last_lights >= LIGHTS_INTERVAL:
        st.last_lights = now
        payload = lights_payload(scene, blender_to_ar)
        if payload != st.lights_payload:
            server.send_text(json.dumps(payload), key="lights")
            st.lights_payload = payload


# ---------------------------------------------------------------- sahne ışıkları
def _r(v):
    return [round(float(c), 5) for c in v]


def lights_payload(scene, blender_to_ar):
    rot = blender_to_ar.to_3x3()
    out = []
    for ob in scene.objects:
        if ob.type != 'LIGHT':
            continue
        try:
            if not ob.visible_get():
                continue
        except RuntimeError:
            continue
        L = ob.data
        col = Vector(L.color) * L.energy
        if max(col) <= 0.0:
            continue
        mw = ob.matrix_world
        z = (mw.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
        pos = blender_to_ar @ mw.translation
        if L.type == 'SUN':
            out.append({"k": 0, "p": [0, 0, 0], "d": _r(rot @ z), "c": _r(col), "co": -2.0, "ci": -1.0})
        elif L.type == 'POINT':
            out.append({"k": 1, "p": _r(pos), "d": [0, -1, 0], "c": _r(col / (4.0 * math.pi)), "co": -2.0, "ci": -1.0})
        elif L.type == 'SPOT':
            half = L.spot_size / 2.0
            out.append({"k": 1, "p": _r(pos), "d": _r(rot @ -z), "c": _r(col / (4.0 * math.pi)),
                        "co": round(math.cos(half), 5), "ci": round(math.cos(half * (1.0 - L.spot_blend)), 5)})
        elif L.type == 'AREA':
            out.append({"k": 2, "p": _r(pos), "d": _r(rot @ -z), "c": _r(col / math.pi), "co": -2.0, "ci": -1.0})
    sun = env_state.sun
    if sun and max(sun["irr"]) > 0.0:
        out.append({"k": 0, "p": [0, 0, 0], "d": _r(rot @ Vector(sun["dir"])), "c": _r(sun["irr"]),
                    "co": -2.0, "ci": -1.0})
    out.sort(key=lambda l: (l["k"] != 0, -max(l["c"])))
    vs = scene.view_settings
    return {"type": "lights", "lights": out[:MAX_LIGHTS],
            "exposure": round(2.0 ** vs.exposure, 5), "view": 0 if vs.view_transform == 'Standard' else 1}
