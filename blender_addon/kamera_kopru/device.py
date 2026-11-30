"""Bağlanan cihaza göre tablete/telefona giden model miktarı. Panelde ayar yok, otomatik.

Uygulama hello mesajında belleğini ("ram_mb", "low_ram"), ekranını ("screen") ve ekran kartını
("gpu") bildirir; çalışırken 2 sn'de bir saniyedeki kare sayısını gönderir: {"type":"perf","fps","ov"}.
* Başlangıç sınırı bellekten seçilir (thinning.DRAW_BUDGET / SHAPE_CAP, doku kenarı).
* Cihaz zorlanırsa (art arda üç ölçümde < 22 kare/sn) sınır %30 düşer; uzun süre rahatsa (30 sn ≥ 28 kare/sn)
  yavaşça başlangıç sınırına geri çıkar. Değişiklik yalnız sahne bütçeyi aşıyorsa modeli etkiler
  (thinning.ratios), Blender'daki model hiç değişmez.
Eski uygulama (bilgi göndermez): bugünkü sınırlar (Tab S8+ için ayarlı) aynen kalır.
"""

import time

from . import thinning

# ad: (toplam üçgen, tek şekil üst sınırı, doku kenarı px)
PROFILES = {
    "yüksek": (3_000_000, 800_000, 2048),
    "orta": (1_500_000, 500_000, 2048),
    "düşük": (800_000, 300_000, 1024),
    "çok düşük": (400_000, 200_000, 1024),
}
MIN_BUDGET = 300_000
LOW_FPS = 22.0
HIGH_FPS = 28.0
LOW_COUNT = 3              # art arda bu kadar düşük ölçüm (2 sn'de bir) -> hafiflet
DOWN_COOLDOWN = 15.0       # iki hafifletme arasında en az (sn)
UP_AFTER = 30.0            # bu kadar süre rahatsa bir basamak geri çık (sn)
UP_COOLDOWN = 60.0


class _State:
    def __init__(self):
        self.profile = "yüksek"
        self.max_budget, self.max_cap, self.tex = PROFILES["yüksek"]
        self.budget = self.max_budget
        self.low = 0
        self.high_since = None
        self.last_change = 0.0
        self.fps = None


state = _State()


def _apply():
    st = state
    thinning.DRAW_BUDGET = int(st.budget)
    thinning.SHAPE_CAP = int(min(st.max_cap, st.budget))


def profile_for(msg):
    """hello mesajından başlangıç profili."""
    ram = msg.get("ram_mb")
    if ram is None:
        return "yüksek"           # eski uygulama: bugünkü davranış
    try:
        ram = float(ram)
    except (TypeError, ValueError):
        return "yüksek"
    if msg.get("low_ram"):
        return "çok düşük"
    if ram >= 7000:              # 8 GB (bildirilen toplam bellek 8 GB'ın biraz altındadır)
        return "yüksek"
    if ram >= 5000:
        return "orta"
    if ram >= 3200:
        return "düşük"
    return "çok düşük"


def apply_hello(msg):
    st = state
    st.profile = profile_for(msg)
    st.max_budget, st.max_cap, st.tex = PROFILES[st.profile]
    st.budget = st.max_budget
    st.low, st.high_since, st.last_change, st.fps = 0, None, 0.0, None
    _apply()


def reset():
    """Bağlantı yok: varsayılana dön (bir sonraki cihaz kendi bilgisini gönderir)."""
    apply_hello({})


def on_perf(msg, now=None):
    """Kare hızı ölçümü. Sınır değiştiyse True."""
    st = state
    now = time.monotonic() if now is None else now
    try:
        fps = float(msg.get("fps"))
    except (TypeError, ValueError):
        return False
    st.fps = fps
    if msg.get("ov"):            # hibrit görüntü ekranı kaplıyor: cihaz modeli çizmiyor, ölçüm sayılmaz
        st.low, st.high_since = 0, None
        return False
    if fps < LOW_FPS:
        st.low += 1
        st.high_since = None
        if st.low >= LOW_COUNT and now - st.last_change >= DOWN_COOLDOWN and st.budget > MIN_BUDGET:
            st.budget = max(MIN_BUDGET, int(st.budget * 0.7))
            st.low, st.last_change = 0, now
            _apply()
            return True
        return False
    st.low = 0
    if fps >= HIGH_FPS and st.budget < st.max_budget:
        if st.high_since is None:
            st.high_since = now
        elif now - st.high_since >= UP_AFTER and now - st.last_change >= UP_COOLDOWN:
            st.budget = min(st.max_budget, int(st.budget * 1.25))
            st.high_since, st.last_change = None, now
            _apply()
            return True
    else:
        st.high_since = None
    return False


def tex_side():
    return state.tex


def summary():
    st = state
    return f"{st.profile}, {st.budget // 1000} bin üçgen" + (f", {st.fps:.0f} kare/sn" if st.fps is not None else "")
