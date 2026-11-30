"""Blender malzemesinden tablete gidecek gerçekçi (PBR) bilgiyi çıkarır.

Okunanlar (Principled BSDF; Diffuse / Glossy / Glass / Emission düğümleri de tanınır):
    temel renk ya da resim dokusu (araya Mix, Hue/Saturation, Color Ramp vb. girse de, düğüm grubu
    içinde olsa da bulunur), pürüzlülük, metal, saydamlık (Alpha), cam (Transmission), ışık verme
    (Emission), normal map (Bump'ın arkasında olsa da), Mapping düğümündeki doku ölçeği/dönmesi/kayması.
Resme dönüştürülmesi gereken (procedural) dokular gönderilmez; o girişin ortalama değeri kullanılır.

describe(mat) -> sözlük; resimler bpy.types.Image olarak döner (baytları scene_sync okur).
"""

import os

import bpy
import numpy as np

IDENTITY_UV = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)   # u' = a*u + b*v + c ; v' = d*u + e*v + f
MAX_TEX_BYTES = 8 * 1024 * 1024
MODE_OPAQUE, MODE_CLIP, MODE_BLEND = 0, 1, 2

_bytes_cache = {}


# ---------------------------------------------------------------- düğüm bağlantılarını izleme
def _resolve(sock, ctx=()):
    """Bir girişin gerçek kaynağı. Ara yönlendirme (Reroute) ve düğüm grubu sınırları geçilir.
    ('node', düğüm, çıkış soketi, ctx) ya da ('value', soket) döner (bağlı değilse kendi değeri)."""
    for _ in range(64):
        if not sock.is_linked:
            return ('value', sock)
        link = sock.links[0]
        if getattr(link, "is_muted", False):
            return ('value', sock)
        n, s = link.from_node, link.from_socket
        if n.type == 'REROUTE':
            sock = n.inputs[0]
            continue
        if n.type == 'GROUP' and n.node_tree is not None:
            outs = [x for x in n.node_tree.nodes if x.type == 'GROUP_OUTPUT']
            out = next((x for x in outs if x.is_active_output), outs[0] if outs else None)
            inner = next((i for i in out.inputs if i.identifier == s.identifier), None) if out else None
            if inner is None:
                return ('value', sock)
            sock, ctx = inner, ctx + (n,)
            continue
        if n.type == 'GROUP_INPUT':
            if not ctx:
                return ('value', sock)
            g, ctx = ctx[-1], ctx[:-1]
            outer = next((i for i in g.inputs if i.identifier == s.identifier), None)
            if outer is None:
                return ('value', sock)
            sock = outer
            continue
        return ('node', n, s, ctx)
    return ('value', sock)


def _num(sock):
    """Soketin kendi (bağlı değilken geçerli) değeri: sayı ya da renk ortalaması."""
    v = getattr(sock, "default_value", 0.0)
    try:
        return float(v)
    except TypeError:
        vals = list(v)[:3]
        return sum(vals) / len(vals) if vals else 0.0


def _value(sock, ctx):
    """Girişin sabit değeri (bağlıysa ve çözülemiyorsa girişin kendi değeri)."""
    r = _resolve(sock, ctx)
    return _num(r[1]) if r[0] == 'value' else _num(sock)


def _vec(sock, ctx):
    r = _resolve(sock, ctx)
    s = r[1] if r[0] == 'value' else sock
    try:
        return [float(c) for c in s.default_value]
    except TypeError:
        return [float(s.default_value)] * 3


def _inp(node, *names):
    for nm in names:
        i = node.inputs.get(nm)
        if i is not None:
            return i
    return None


def _image_ok(node):
    img = node.image
    return img is not None and img.source in ('FILE', 'TILED') and img.type == 'IMAGE'


def _is_data(img):
    cs = img.colorspace_settings
    return bool(getattr(cs, "is_data", False)) or cs.name in ("Non-Color", "Raw", "Utility - Raw")


# ---------------------------------------------------------------- resim dokusu arama
def _color_image(sock, ctx, depth=0):
    """Renk girişinin arkasındaki ilk renkli resim dokusu: (düğüm, ctx) | None.
    Mix gibi düğümlerde yalnızca renk girişleri izlenir (karışım oranı/maske atlanır)."""
    r = _resolve(sock, ctx)
    if r[0] == 'value':
        return None
    _, n, s, ctx = r
    if n.type == 'TEX_IMAGE':
        if _image_ok(n) and s.name == 'Color' and not _is_data(n.image):
            return n, ctx
        return None
    if depth > 10:
        return None
    for inp in n.inputs:
        if inp.enabled and inp.type == 'RGBA' and inp.is_linked:
            found = _color_image(inp, ctx, depth + 1)
            if found:
                return found
    return None


def _any_image(sock, ctx, depth=0):
    """Veri (Non-Color) girişlerin arkasındaki resim: (düğüm, ctx, kanal) | None."""
    r = _resolve(sock, ctx)
    if r[0] == 'value':
        return None
    _, n, s, ctx = r
    if n.type == 'TEX_IMAGE':
        return (n, ctx, 3 if s.name == 'Alpha' else 0) if _image_ok(n) else None
    if depth > 10:
        return None
    for inp in n.inputs:
        if inp.enabled and inp.type in ('RGBA', 'VALUE') and inp.is_linked:
            found = _any_image(inp, ctx, depth + 1)
            if found:
                return found
    return None


def _scalar(sock, ctx):
    """Sayı girişi (pürüzlülük, metal, alfa): (ortalama değer, harita | None).
    harita = (resim düğümü, ctx, kanal, (A, B)); dokudan okunan x için değer = A + B*x.
    Color Ramp ve Invert bu doğrusal eşlemeye çevrilir."""
    if sock is None:
        return 0.0, None
    A, B = 0.0, 1.0
    channel = None
    cur = sock
    for _ in range(16):
        r = _resolve(cur, ctx)
        if r[0] == 'value':
            if cur is sock:
                return _num(r[1]), None
            return min(max(A + B * _num(r[1]), 0.0), 1.0), None
        _, n, s, ctx = r
        t = n.type
        if t == 'TEX_IMAGE':
            if not _image_ok(n):
                break
            ch = channel if channel is not None else (3 if s.name == 'Alpha' else 0)
            return min(max(A + B * 0.5, 0.0), 1.0), (n, ctx, ch, (A, B))
        if t == 'VALTORGB':
            r0 = n.color_ramp.evaluate(0.0)[0]
            r1 = n.color_ramp.evaluate(1.0)[0]
            A, B = A + B * r0, B * (r1 - r0)
            cur = n.inputs[0]
            continue
        if t == 'INVERT':
            fac = _value(n.inputs[0], ctx)
            A, B = A + B * fac, B * (1.0 - 2.0 * fac)
            cur = _inp(n, "Color")
            continue
        if t in ('SEPARATE_COLOR', 'SEPRGB', 'SEPARATE_RGB'):
            idx = [o.identifier for o in n.outputs].index(s.identifier)
            channel = min(idx, 2)
            cur = n.inputs[0]
            continue
        if t in ('RGBTOBW', 'BRIGHTCONTRAST', 'GAMMA', 'HUE_SAT', 'CURVE_RGB', 'MIX', 'MIX_RGB', 'MATH'):
            nxt = next((i for i in n.inputs if i.enabled and i.is_linked and i.type in ('RGBA', 'VALUE')
                        and i.name not in ("Fac", "Factor")), None)
            if nxt is None:
                nxt = next((i for i in n.inputs if i.enabled and i.is_linked), None)
            if nxt is None:
                break
            cur = nxt
            continue
        break
    # Resme dönüştürülmesi gereken düğüm (procedural): ortalama değer
    return min(max(A + B * 0.5, 0.0), 1.0), None


def _normal(sock, ctx, depth=0):
    """Normal girişinin arkasındaki normal map: (resim düğümü, ctx, güç) | None."""
    if sock is None or depth > 6:
        return None
    r = _resolve(sock, ctx)
    if r[0] == 'value':
        return None
    _, n, _s, ctx = r
    if n.type == 'NORMAL_MAP':
        if getattr(n, "space", 'TANGENT') != 'TANGENT':
            return None
        found = _any_image(n.inputs["Color"], ctx)
        if not found:
            return None
        return found[0], found[1], _value(n.inputs["Strength"], ctx)
    if n.type == 'BUMP':
        return _normal(_inp(n, "Normal"), ctx, depth + 1)
    return None


# ---------------------------------------------------------------- Mapping düğümü
def _mapping_matrix(n, ctx):
    import math
    vt = n.vector_type
    if vt == 'NORMAL':
        return None
    loc = _vec(n.inputs["Location"], ctx) if "Location" in n.inputs and n.inputs["Location"].enabled else [0, 0, 0]
    rot = _vec(n.inputs["Rotation"], ctx)[2]
    sc = _vec(n.inputs["Scale"], ctx)
    if vt == 'VECTOR':
        loc = [0, 0, 0]
    c, s = math.cos(rot), math.sin(rot)
    if vt == 'TEXTURE':   # ters dönüşüm: S⁻¹ R⁻¹ (v - L)
        sx = 1.0 / sc[0] if abs(sc[0]) > 1e-9 else 0.0
        sy = 1.0 / sc[1] if abs(sc[1]) > 1e-9 else 0.0
        a, b, d, e = c * sx, s * sx, -s * sy, c * sy
        return [[a, b, -(a * loc[0] + b * loc[1])], [d, e, -(d * loc[0] + e * loc[1])], [0, 0, 1]]
    return [[c * sc[0], -s * sc[1], loc[0]], [s * sc[0], c * sc[1], loc[1]], [0, 0, 1]]


def _mul(m, k):
    return [[sum(m[i][t] * k[t][j] for t in range(3)) for j in range(3)] for i in range(3)]


def _uv_matrix(tex_node, ctx):
    m = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    sock = tex_node.inputs.get("Vector")
    for _ in range(8):
        if sock is None:
            break
        r = _resolve(sock, ctx)
        if r[0] == 'value':
            break
        _, n, _s, ctx = r
        if n.type != 'MAPPING':
            break   # UV / UV Map: dönüşüm yok (diğer koordinatlar desteklenmez)
        mm = _mapping_matrix(n, ctx)
        if mm is None:
            break
        m = _mul(m, mm)
        sock = n.inputs.get("Vector")
    return tuple(round(float(v), 6) for v in (m[0][0], m[0][1], m[0][2], m[1][0], m[1][1], m[1][2]))


# ---------------------------------------------------------------- gölgelendirici bulma
_SHADERS = ('BSDF_PRINCIPLED', 'BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_ANISOTROPIC', 'BSDF_GLASS', 'EMISSION')


def _find_shader(sock, ctx, depth=0):
    if sock is None or depth > 8:
        return None
    r = _resolve(sock, ctx)
    if r[0] == 'value':
        return None
    _, n, _s, ctx = r
    if n.type in _SHADERS:
        return n, ctx
    if n.type in ('MIX_SHADER', 'ADD_SHADER'):
        shader_inputs = [i for i in n.inputs if i.type == 'SHADER']
        # Önce Principled'a giden, yoksa herhangi bir gölgelendirici
        found = [f for f in (_find_shader(i, ctx, depth + 1) for i in shader_inputs) if f]
        for f in found:
            if f[0].type == 'BSDF_PRINCIPLED':
                return f
        return found[0] if found else None
    return None


def _shader(mat):
    tree = mat.node_tree
    if tree is None:
        return None
    out = None
    for target in ('EEVEE', 'ALL'):
        try:
            out = tree.get_output_node(target)
        except Exception:
            out = None
        if out is not None:
            break
    if out is not None:
        found = _find_shader(out.inputs.get("Surface"), ())
        if found:
            return found
    # Çıkışa bağlı değilse: ağaçta (ya da bir grubun içinde) ilk Principled
    for n in tree.nodes:
        if n.type == 'BSDF_PRINCIPLED':
            return n, ()
    for g in tree.nodes:
        if g.type == 'GROUP' and g.node_tree is not None:
            for n in g.node_tree.nodes:
                if n.type == 'BSDF_PRINCIPLED':
                    return n, (g,)
    return None


# ---------------------------------------------------------------- dışa açık
def default():
    return {"color": [0.8, 0.8, 0.8, 1.0], "base": None, "base_uv": IDENTITY_UV, "base_alpha": False,
            "rough": 0.5, "metal": 0.0, "spec": 0.5, "alpha": 1.0, "trans": 0.0,
            "emit": [0.0, 0.0, 0.0], "mode": MODE_OPAQUE, "maps": []}


def describe(mat):
    """Malzemenin tablete gidecek özeti. maps: [{"k": tür, "img": Image, "uv": 6 sayı, "ch": kanal,
    "rm": (A, B), "s": güç}] türler: normal, rough, metal, alpha, emit."""
    d = default()
    if mat is None:
        return d
    d["color"] = list(mat.diffuse_color)
    d["rough"] = float(getattr(mat, "roughness", 0.5))
    d["metal"] = float(getattr(mat, "metallic", 0.0))
    try:
        found = _shader(mat)
    except Exception:
        found = None
    if not found:
        return d
    node, ctx = found
    t = node.type
    maps = d["maps"]

    def scalar_map(kind, sock):
        val, mp = _scalar(sock, ctx)
        if mp is not None:
            img_node, ictx, ch, rm = mp
            maps.append({"k": kind, "img": img_node.image, "uv": _uv_matrix(img_node, ictx),
                         "ch": ch, "rm": (round(rm[0], 4), round(rm[1], 4)), "s": 1.0})
        return val

    color_in = _inp(node, "Base Color", "Color")
    if color_in is not None and t != 'EMISSION':
        r = _resolve(color_in, ctx)
        if r[0] == 'value':
            d["color"] = list(r[1].default_value)
        else:
            img = _color_image(color_in, ctx)
            if img:
                d["base"] = img[0].image
                d["base_uv"] = _uv_matrix(img[0], img[1])
                d["color"] = [1.0, 1.0, 1.0, 1.0]

    if t in ('BSDF_PRINCIPLED', 'BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_ANISOTROPIC', 'BSDF_GLASS'):
        rin = _inp(node, "Roughness")
        d["rough"] = scalar_map("rough", rin) if rin is not None else (1.0 if t == 'BSDF_DIFFUSE' else 0.0)
    if t == 'BSDF_PRINCIPLED':
        d["metal"] = scalar_map("metal", _inp(node, "Metallic"))
        d["spec"] = _value(_inp(node, "Specular IOR Level", "Specular"), ctx) if _inp(node, "Specular IOR Level", "Specular") else 0.5
        tin = _inp(node, "Transmission Weight", "Transmission")
        d["trans"] = _value(tin, ctx) if tin is not None else 0.0
        ain = _inp(node, "Alpha")
        if ain is not None:
            val, mp = _scalar(ain, ctx)
            if mp is not None and d["base"] is not None and mp[0].image == d["base"] and mp[2] == 3:
                d["base_alpha"] = True
                d["alpha"] = 1.0
            elif mp is not None:
                img_node, ictx, ch, rm = mp
                maps.append({"k": "alpha", "img": img_node.image, "uv": _uv_matrix(img_node, ictx),
                             "ch": ch, "rm": (round(rm[0], 4), round(rm[1], 4)), "s": 1.0})
                d["alpha"] = 1.0
            else:
                d["alpha"] = val
        nm = _normal(_inp(node, "Normal"), ctx)
        if nm:
            maps.append({"k": "normal", "img": nm[0].image, "uv": _uv_matrix(nm[0], nm[1]),
                         "ch": 0, "rm": (0.0, 1.0), "s": round(nm[2], 4)})
        ecol, estr = _inp(node, "Emission Color", "Emission"), _inp(node, "Emission Strength")
    elif t in ('BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_ANISOTROPIC', 'BSDF_GLASS'):
        d["metal"] = 1.0 if t in ('BSDF_GLOSSY', 'BSDF_ANISOTROPIC') else 0.0
        d["trans"] = 1.0 if t == 'BSDF_GLASS' else 0.0
        nm = _normal(_inp(node, "Normal"), ctx)
        if nm:
            maps.append({"k": "normal", "img": nm[0].image, "uv": _uv_matrix(nm[0], nm[1]),
                         "ch": 0, "rm": (0.0, 1.0), "s": round(nm[2], 4)})
        ecol = estr = None
    else:   # EMISSION
        ecol, estr = _inp(node, "Color"), _inp(node, "Strength")
        d["color"] = [0.0, 0.0, 0.0, 1.0]
        d["rough"] = 1.0

    if ecol is not None and estr is not None:
        strength = _value(estr, ctx)
        if strength > 0.0:
            r = _resolve(ecol, ctx)
            if r[0] == 'value':
                c = list(r[1].default_value)[:3]
                d["emit"] = [c[0] * strength, c[1] * strength, c[2] * strength]
            else:
                img = _color_image(ecol, ctx)
                if img:
                    maps.append({"k": "emit", "img": img[0].image, "uv": _uv_matrix(img[0], img[1]),
                                 "ch": 0, "rm": (0.0, 1.0), "s": 1.0})
                    d["emit"] = [strength] * 3

    has_alpha_map = d["base_alpha"] or any(m["k"] == "alpha" for m in maps)
    blended = getattr(mat, "surface_render_method", "") == 'BLENDED' or getattr(mat, "blend_method", "") == 'BLEND'
    if d["trans"] > 0.01 or d["alpha"] < 0.999:
        d["mode"] = MODE_BLEND
    elif has_alpha_map:
        d["mode"] = MODE_BLEND if blended else MODE_CLIP
    return d


def signature(mat):
    """Malzeme özetinin hafif parmak izi (doku baytları okunmaz; yalnızca resmin adı/yolu)."""
    d = describe(mat)

    def img_key(img):
        return (img.name, img.filepath) if img is not None else None

    maps = tuple((m["k"], img_key(m["img"]), m["uv"], m["ch"], m["rm"], m["s"]) for m in d["maps"])
    return (mat.name if mat else "", tuple(round(c, 3) for c in d["color"]), img_key(d["base"]), d["base_uv"],
            d["base_alpha"], round(d["rough"], 3), round(d["metal"], 3), round(d["spec"], 3),
            round(d["alpha"], 3), round(d["trans"], 3), tuple(round(c, 3) for c in d["emit"]), d["mode"], maps)


MAX_SIDE = 2048   # tablet daha büyüğünü zaten küçültür


def _png(rgb_u8):
    """(yük, gen, 3|4) uint8 dizisini PNG baytlarına çevirir (ek kütüphane gerekmez)."""
    import struct
    import zlib
    h, w, c = rgb_u8.shape
    raw = np.empty((h, w * c + 1), np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb_u8[::-1].reshape(h, w * c)   # Blender'da satır 0 alttadır, PNG'de üstte

    def chunk(kind, data):
        body = kind + data
        return struct.pack("!I", len(data)) + body + struct.pack("!I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", w, h, 8, 6 if c == 4 else 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw.tobytes(), 3))
            + chunk(b"IEND", b""))


def _jpeg(rgb_u8):
    """(yük, gen, 3) uint8 -> JPEG baytları (Blender'ın kendi kaydedicisiyle, kalite 85). Olmazsa None."""
    import tempfile
    h, w, _ = rgb_u8.shape
    path = os.path.join(tempfile.gettempdir(), f"kamera_kopru_doku_{os.getpid()}.jpg")
    tmp = bpy.data.images.new("KameraKopru_doku", w, h, alpha=False)
    try:
        px = np.ones((h, w, 4), np.float32)
        px[:, :, :3] = rgb_u8.astype(np.float32) / 255.0
        tmp.pixels.foreach_set(px.ravel())
        tmp.filepath_raw = path
        tmp.file_format = 'JPEG'
        tmp.save(filepath=path, quality=85)
        with open(path, "rb") as f:
            data = f.read()
        return data if data[:3] == b"\xff\xd8\xff" else None
    except Exception:
        return None
    finally:
        bpy.data.images.remove(tmp)
        try:
            os.remove(path)
        except OSError:
            pass


def _convert(img, side=MAX_SIDE):
    """Resmi tablete uygun hâle getirir: en fazla side px. Alfası olan PNG, olmayan JPEG (kalite 85;
    olmazsa PNG). Renk resimleri sRGB'ye, veri (Non-Color) resimleri olduğu gibi 0..1 aralığında yazılır.
    Dönen: (baytlar, biçim) | None."""
    tmp = None
    try:
        w, h = img.size
        if w <= 0 or h <= 0:
            return None
        src = img
        while True:
            if max(w, h) > side:
                k = side / max(w, h)
                tw, th = max(1, int(w * k)), max(1, int(h * k))
                tmp = img.copy()
                tmp.scale(tw, th)
                src = tmp
            else:
                tw, th = w, h
            px = np.empty(tw * th * 4, np.float32)
            src.pixels.foreach_get(px)
            px = px.reshape(th, tw, 4)
            rgb = px[:, :, :3]
            if src.is_float and not _is_data(img):
                rgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(np.maximum(rgb, 0.0), 1 / 2.4) - 0.055)
            keep_alpha = float(px[:, :, 3].min()) < 0.999
            out = np.concatenate([rgb, px[:, :, 3:4]], axis=2) if keep_alpha else rgb
            u8 = (np.clip(out, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
            if tmp is not None:
                bpy.data.images.remove(tmp)
                tmp = None
            data, fmt = None, "png"
            if not keep_alpha:
                data = _jpeg(u8)
                fmt = "jpg"
            if data is None:
                data, fmt = _png(u8), "png"
            if len(data) <= MAX_TEX_BYTES or side <= 256:
                return (data, fmt) if len(data) <= MAX_TEX_BYTES else None
            side //= 2   # sığmadıysa yarı boyutla yeniden dene
    except Exception:
        return None
    finally:
        if tmp is not None:
            try:
                bpy.data.images.remove(tmp)
            except Exception:
                pass


def image_bytes(img, side=MAX_SIDE):
    """Resmin tablete gidecek baytları: jpg/png ve en fazla side px ise dosyanın kendisi (paketli ya
    da diskte); değilse (EXR/TIFF/TGA, 8 MB'tan büyük ya da side'dan büyük) küçültülüp JPEG'e
    (alfalıysa PNG'ye) çevrilmiş hâli. (baytlar, biçim) | (None, "")."""
    if img is None:
        return None, ""
    try:
        key = (img.name, img.filepath, img.packed_file.size if img.packed_file else -1, side)
    except Exception:
        key = None
    if key is not None and key in _bytes_cache:
        return _bytes_cache[key]
    res = (None, "")
    try:
        if img.packed_file is not None:
            data = bytes(img.packed_file.data)
        else:
            path = bpy.path.abspath(img.filepath, library=img.library)
            data = None
            if path and os.path.isfile(path) and os.path.getsize(path) <= MAX_TEX_BYTES:
                with open(path, "rb") as f:
                    data = f.read()
        small = max(img.size[0], img.size[1]) <= side
        if data and len(data) <= MAX_TEX_BYTES and small:
            if data[:3] == b"\xff\xd8\xff":
                res = (data, "jpg")
            elif data[:8] == b"\x89PNG\r\n\x1a\n":
                res = (data, "png")
    except Exception:
        res = (None, "")
    if res[0] is None:
        conv = _convert(img, side)   # bir kez çevrilir, sonra önbellekten gelir
        if conv:
            res = conv
    if key is not None:
        if len(_bytes_cache) > 48:
            _bytes_cache.clear()
        _bytes_cache[key] = res
    return res
