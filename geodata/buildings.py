"""Здания: Overture Maps (высота и этажность), кэш квадратов, резерв из прежних файлов.

Часть пакета geodata (бывший obstacles.py); старое имя `import obstacles` продолжает работать."""
from __future__ import annotations
import math
import os
import threading
import time
from typing import (Dict, List, Optional, Sequence, Tuple)
from .common import (CACHE_TTL_DAYS, DEFAULT_MARGIN_KM, _ring_area_m2, cell_bbox, route_cells)
from .overture import (
    FLOOR_HEIGHT_M,
    OVERTURE_CACHE_VERSION,
    OVERTURE_MAX_FAILS,
    OvertureReader,
    ROOF_ALLOWANCE_M,
    _wkb_outer_ring,
    overture_available,
)

_gc_lock = threading.Lock()
_gc_users = 0


class gc_paused:
    """with gc_paused(): -- автоматическая сборка мусора Python выключена, пока внутри хоть один поток; включается, когда
    вышел последний (и только если была включена до первого). Временные объекты освобождаются и так (счётчик ссылок).
    Перед включением -- gc.freeze(): уже живые объекты сборка больше не обходит (освобождаются они по-прежнему)."""

    def __enter__(self):
        global _gc_users
        import gc
        with _gc_lock:
            if _gc_users == 0:
                gc_paused._was_on = gc.isenabled()
                gc.disable()
            _gc_users += 1
        return self

    def __exit__(self, *_exc):
        global _gc_users
        import gc
        with _gc_lock:
            _gc_users -= 1
            if _gc_users == 0 and getattr(gc_paused, "_was_on", True):
                gc.freeze()          # живое сейчас -- в постоянное поколение: иначе первая же сборка после включения
                gc.enable()          # обходит всё накопленное за загрузку и стоит секунды (проверено на Python 3.14)
        return False


# =====================================================================================================================
# ЗДАНИЯ: Microsoft Global ML Building Footprints (контуры, найденные нейросетью на снимках; лицензия ODbL, как у OSM)
#
# Зачем. Ориентиры на малой высоте, ночной тепловизор (дома -- тёплые), удар о здания при низких проходах.
# Данные. Готовые файлы по квадратам quadkey уровня 9 (~45 x 45 км): сжатый GeoJSON по строке на здание. Сервер ничего не
# считает -- просто отдаёт файл (Overpass с объёмными запросами у нас не справлялся). Квадрат скачивается один раз в папку
# buildings рядом с кэшем, переводится в компактные массивы (npz); дальше -- офлайн.
# ДОПУЩЕНИЯ: высоты в наборе есть не везде (в нашем районе -- ни одной): нет высоты -- условная по площади контура
# (BUILDING_HEIGHT_BY_AREA), такая помечается «умовна»; контур -- внешнее кольцо (дворы-колодцы не вырезаются).
# =====================================================================================================================
BUILDINGS_DIRNAME = "buildings"


BUILDINGS_QK_ZOOM = 9


# Отдельный загрузчик Microsoft убран: его дома входят в Overture (заполняют пустоты после OSM). Старые файлы ms_v1_*
# остаются резервом, если Overture для квадрата не ответил.
BUILDINGS_CACHE_VERSION = 1


# Признаки домов из Overture (11.12.2026): тип OSM, форма крыши, цвета, материал фасада, источник (Microsoft ML), имя --
# для формы и цвета дома в камере (gl_meshes.bld_shapes). Кэш квадратов с признаками -- ovt_v3_* (v3, 17.12.2026: только
# свои дома квадрата, без перекрытий OSM -- overlap_clean); старые ovt_v1_* -- резерв без признаков (дом без типа, как
# раньше). Подземные здания не берутся.
BUILDINGS_OVT_VERSION = 3
BTYPES = ("house", "detached", "residential", "semidetached_house", "terrace", "bungalow", "apartments", "dormitory",
          "garage", "garages", "shed", "service", "carport", "hut", "cabin", "warehouse", "industrial", "manufacture",
          "storage_tank", "barn", "farm_auxiliary", "farm", "greenhouse", "office", "commercial", "retail", "supermarket",
          "kiosk", "hotel", "school", "university", "college", "kindergarten", "hospital", "public", "civic", "government",
          "church", "chapel", "cathedral", "mosque", "synagogue", "temple", "religious", "train_station", "transportation",
          "hangar", "terminal", "parking", "stadium", "sports_hall", "grandstand", "pavilion", "military", "bunker",
          "fire_station", "toilets", "transformer_tower", "water_tower", "tower", "bridge", "roof", "ruins", "construction",
          "boathouse", "stable", "cowshed", "sty", "allotment_house", "shelter")
ROOFS = ("flat", "gabled", "hipped", "pyramidal", "skillion", "dome", "round", "mansard", "gambrel", "half_hipped",
         "onion", "saltbox", "butterfly", "sawtooth", "quadruple_saltbox", "spherical")
FMATS = ("brick", "glass", "stone", "wood", "plaster", "concrete", "metal", "panel", "cement_block", "timber_framing")
_BT = {k: i + 1 for i, k in enumerate(BTYPES)}
_RF = {k: i + 1 for i, k in enumerate(ROOFS)}
_FM = {k: i + 1 for i, k in enumerate(FMATS)}
ATTR_KEYS = ("btype", "roof", "fmat", "fcol", "rcol", "ml", "name")


def _code(table, v):
    if not v:
        return 0
    return table.get(str(v).strip().lower().replace("-", "_"), 255)


def _rgb(v) -> int:
    """'#RRGGBB' / 'RRGGBB' -> 0xRRGGBB или -1."""
    try:
        s = str(v).strip().lstrip("#")
        return int(s[:6], 16) if len(s) >= 6 else -1
    except (TypeError, ValueError):
        return -1


def btype_name(code: int):
    return BTYPES[code - 1] if 0 < code <= len(BTYPES) else None


def roof_name(code: int):
    return ROOFS[code - 1] if 0 < code <= len(ROOFS) else None


SHED_MAX_M2 = 50.0               # хозпостройка: условная высота и площадь меньше этой (50 -- порог osm2city, 11.12.2026) ...
SHED_YARD_MAX_M2 = 60.0          # ... или меньше этой, а рядом (SHED_YARD_R_M) дом крупнее в SHED_YARD_RATIO раз
SHED_YARD_R_M = 25.0
SHED_YARD_RATIO = 1.5
BUILDING_HEIGHT_BY_AREA = ((40.0, 3.0), (250.0, 6.0), (1500.0, 9.0), (float("inf"), 12.0))   # (площадь до, м2) -> высота, м


def quadkey(lat: float, lon: float, z: int = BUILDINGS_QK_ZOOM) -> str:
    n = 2 ** z
    x = min(n - 1, max(0, int((lon + 180.0) / 360.0 * n)))
    s_ = math.sin(math.radians(max(-85.05, min(85.05, lat))))
    y = min(n - 1, max(0, int((0.5 - math.log((1 + s_) / (1 - s_)) / (4 * math.pi)) * n)))
    return "".join(str(((x >> i) & 1) + 2 * ((y >> i) & 1)) for i in range(z - 1, -1, -1))


def quadkey_bbox(qk: str) -> Tuple[float, float, float, float]:
    """(юг, запад, север, восток) квадрата quadkey."""
    x = y = 0
    for ch in qk:
        d = int(ch)
        x, y = x * 2 + (d & 1), y * 2 + (d >> 1)
    n = 2 ** len(qk)

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return lat(y + 1), x / n * 360.0 - 180.0, lat(y), (x + 1) / n * 360.0 - 180.0


def buildings_quadkeys_for_route(route_points: Sequence[Tuple[float, float]], margin_km: float = DEFAULT_MARGIN_KM) -> List[str]:
    """Квадраты, покрывающие коридор маршрута (ближние к старту -- первыми)."""
    keys: List[str] = []
    for i, j in route_cells(route_points, margin_km):
        s_, w, n_, e = cell_bbox(i, j)
        for a in range(5):
            for b in range(5):
                k = quadkey(s_ + (n_ - s_) * a / 4.0 - (1e-9 if a == 4 else 0), w + (e - w) * b / 4.0 - (1e-9 if b == 4 else 0))
                if k not in keys:
                    keys.append(k)
    pts = [(la, lo) for la, lo in route_points if la or lo]
    if pts:
        la0, lo0 = pts[0]

        def dist(k):
            s_, w, n_, e = quadkey_bbox(k)
            return ((s_ + n_) / 2 - la0) ** 2 + ((w + e) / 2 - lo0) ** 2
        keys.sort(key=dist)
    return keys


def building_height_by_area(area_m2: float) -> float:
    for limit, h in BUILDING_HEIGHT_BY_AREA:
        if area_m2 < limit:
            return h
    return BUILDING_HEIGHT_BY_AREA[-1][1]


# Перекрытия в OSM (17.12.2026). Одно здание часто нарисовано дважды: общим контуром и секциями внутри него -- оба
# объекта помечены зданием, Overture отдаёт оба. Наружные стены секций лежат в плоскости стен контура и смотрят туда же,
# а контур обычно ниже (высота условная или по меньшему числу этажей) -- до его высоты стены дерутся на экране: «нижние
# полдома» то кирпичные, то серые. Контур, покрытый своими секциями, не нужен (секции точнее: свои высоты); низкий дом
# внутри высокого не виден, а его стены дерутся с нижними этажами высокого. Чистится при записи файлов (квадрат Overture,
# плитки «Карты») -- камера и проверка удара читают уже чистые дома.
INNER_SHARE = 0.9             # дом «внутри» другого: не меньше 90% его площади -- в контуре другого
COVER_SHARE = 0.9             # контур «покрыт секциями»: не меньше 90% его площади -- в домах внутри него


def _pip(ry, rx, y, x):
    """Точки (y, x) внутри кольца (ry, rx) -- чёт-нечет, массивами."""
    import numpy as np
    y, x = np.asarray(y)[:, None], np.asarray(x)[:, None]
    y0, x0, y1, x1 = ry[None, :], rx[None, :], np.roll(ry, -1)[None, :], np.roll(rx, -1)[None, :]
    dy = np.where(y1 == y0, 1e-30, y1 - y0)
    cut = ((y0 > y) != (y1 > y)) & (x < (x1 - x0) * (y - y0) / dy + x0)
    return (cut.sum(1) % 2) == 1


def _inside_points(cell, k, n):
    """Сетка n x n точек по рамке дома k, оставлены лежащие в его контуре."""
    import numpy as np
    s_, w_, n_, e_ = cell.bbox[k]
    ys, xs = np.meshgrid(np.linspace(s_, n_, n + 2)[1:-1], np.linspace(w_, e_, n + 2)[1:-1])
    ys, xs = ys.ravel(), xs.ravel()
    a, b = int(cell.offsets[k]), int(cell.offsets[k + 1])
    m = _pip(cell.lat[a:b], cell.lon[a:b], ys, xs)
    return ys[m], xs[m]


def _keep_with_roofs(cell, keep):
    """Ячейка из домов keep (по возрастанию) с готовыми крышами плиток и проверенной высотой, если они есть."""
    import numpy as np
    out = cell.subset(keep)
    ro, rt, hs = cell.roof_off, cell.roof_tri, cell.hsane
    if ro is not None and rt is not None and len(ro) == len(cell) + 1:
        n_t = (ro[1:] - ro[:-1])[keep]
        out.roof_off = np.concatenate([[0], np.cumsum(n_t)]).astype(np.int64)
        out.roof_tri = (np.concatenate([rt[ro[k]:ro[k + 1]] for k in keep]) if len(keep) else rt[:0]).astype(np.int64)
    if hs is not None and len(hs) == len(cell):
        out.hsane = np.asarray(hs)[keep]
    return out


def overlap_clean(cell):
    """Без перекрытий OSM (см. INNER_SHARE) -> (ячейка, сколько убрано). Контур, покрытый домами внутри него (COVER_SHARE),
    если хоть один из них выше, -- убирается, дома внутри остаются все; иначе дома внутри не выше контура -- убираются."""
    import numpy as np
    n = len(cell) if cell is not None else 0
    if n < 2:
        return cell, 0
    bb = np.asarray(cell.bbox, float)
    S, W, N, E = bb[:, 0], bb[:, 1], bb[:, 2], bb[:, 3]
    h = np.asarray(cell.height, float)
    cy, cx = (S + N) / 2.0, (W + E) / 2.0
    G = 0.0005                                                          # сетка ~50 м по центрам домов
    gi, gj = np.floor(cy / G).astype(np.int64), np.floor(cx / G).astype(np.int64)
    grid = {}
    for k, key in enumerate(zip(gi.tolist(), gj.tolist())):
        grid.setdefault(key, []).append(k)
    tol = 2e-6                                                           # ~0.2 м
    gone = np.zeros(n, bool)
    for k in np.argsort(-(N - S) * (E - W), kind="stable").tolist():    # от больших к малым
        if gone[k]:
            continue
        cand = []
        for a_ in range(int(np.floor(S[k] / G)), int(np.floor(N[k] / G)) + 1):
            for b_ in range(int(np.floor(W[k] / G)), int(np.floor(E[k] / G)) + 1):
                for m in grid.get((a_, b_), ()):
                    if (m != k and not gone[m] and S[m] >= S[k] - tol and N[m] <= N[k] + tol
                            and W[m] >= W[k] - tol and E[m] <= E[k] + tol):
                        cand.append(m)
        if not cand:
            continue
        a, b = int(cell.offsets[k]), int(cell.offsets[k + 1])
        ry, rx = cell.lat[a:b], cell.lon[a:b]
        inner = []
        for m in cand:
            ys, xs = _inside_points(cell, m, 6)
            if not len(ys):
                ys, xs = np.array([cy[m]]), np.array([cx[m]])
            if _pip(ry, rx, ys, xs).mean() >= INNER_SHARE:
                inner.append(m)
        if not inner:
            continue
        if any(h[m] > h[k] for m in inner):
            ys, xs = _inside_points(cell, k, 16)
            if len(ys):
                cov = np.zeros(len(ys), bool)
                for m in inner:
                    a2, b2 = int(cell.offsets[m]), int(cell.offsets[m + 1])
                    cov |= _pip(cell.lat[a2:b2], cell.lon[a2:b2], ys, xs)
                if cov.mean() >= COVER_SHARE:
                    gone[k] = True                                       # контур поверх своих секций
                    continue
        for m in inner:
            if h[m] <= h[k]:
                gone[m] = True                                           # низкий внутри высокого -- не виден
    k_ = int(gone.sum())
    if not k_:
        return cell, 0
    return _keep_with_roofs(cell, np.nonzero(~gone)[0]), k_


class BuildingCell:
    """Здания одной ячейки в массивах: вершины подряд (lat, lon), границы колец, высоты, рамки контуров."""
    roof_off = None               # плитки модели земли (geodata.bld_tiles): готовые крыши -- границы по домам (n + 1) ...
    roof_tri = None               # ... и треугольники (T, 3), индексы вершин от начала кольца дома
    hsane = None                  # ... и проверенная высота дома (неправдоподобные заменены)

    def __init__(self, lat, lon, offsets, height, assumed, attrs=None):
        import numpy as np
        self.lat, self.lon = np.asarray(lat, dtype=np.float64), np.asarray(lon, dtype=np.float64)
        self.offsets = np.asarray(offsets, dtype=np.int64)
        self.height, self.assumed = np.asarray(height, dtype=np.float32), np.asarray(assumed, dtype=bool)
        n = len(self.height)
        self.attrs = attrs if attrs and all(len(attrs[k]) == n for k in attrs) else None   # признаки Overture или None
        if n:
            self.bbox = np.zeros((n, 4))
            self.bbox[:, 0] = np.minimum.reduceat(self.lat, self.offsets[:-1])
            self.bbox[:, 1] = np.minimum.reduceat(self.lon, self.offsets[:-1])
            self.bbox[:, 2] = np.maximum.reduceat(self.lat, self.offsets[:-1])
            self.bbox[:, 3] = np.maximum.reduceat(self.lon, self.offsets[:-1])
        else:
            self.bbox = np.zeros((0, 4))

    @classmethod
    def from_parsed(cls, items):
        """items: [(кольцо, высота, условная ли)] или с четвёртым -- признаки {btype, roof, fmat, fcol, rcol, ml, name}."""
        import numpy as np
        lat, lon, off, hh, aa = [], [], [0], [], []
        at = {k: [] for k in ATTR_KEYS}
        has = False
        for it in items:
            ring, h, assumed = it[0], it[1], it[2]
            a = it[3] if len(it) > 3 else None
            has = has or a is not None
            a = a or {}
            ring = ring[:-1]                               # без повтора первой точки
            lat += [p[0] for p in ring]
            lon += [p[1] for p in ring]
            off.append(off[-1] + len(ring))
            hh.append(h)
            aa.append(assumed)
            for k in ATTR_KEYS:
                at[k].append(a.get(k, "" if k == "name" else (False if k == "ml" else (-1 if k in ("fcol", "rcol") else 0))))
        attrs = None
        if has:
            attrs = {"btype": np.array(at["btype"], np.uint8), "roof": np.array(at["roof"], np.uint8),
                     "fmat": np.array(at["fmat"], np.uint8), "fcol": np.array(at["fcol"], np.int32),
                     "rcol": np.array(at["rcol"], np.int32), "ml": np.array(at["ml"], bool),
                     "name": np.array(at["name"], dtype=str)}
        return cls(np.array(lat), np.array(lon), np.array(off), np.array(hh), np.array(aa, dtype=bool), attrs)

    def attrs_of(self, sel):
        """Признаки домов sel (или None, если признаков нет)."""
        if self.attrs is None:
            return None
        return {k: v[sel] for k, v in self.attrs.items()}

    def subset(self, sel):
        """Новая ячейка из домов sel (с признаками)."""
        import numpy as np
        sel = np.asarray(sel, np.int64)
        counts = np.diff(self.offsets)[sel]
        starts = self.offsets[:-1][sel]
        vidx = np.repeat(starts - np.concatenate([[0], np.cumsum(counts)[:-1]]), counts) + np.arange(int(counts.sum()))
        return type(self)(self.lat[vidx], self.lon[vidx], np.concatenate([[0], np.cumsum(counts)]), self.height[sel],
                          self.assumed[sel], self.attrs_of(sel))

    def __len__(self):
        return len(self.height)

    def ring(self, k: int):
        a, b = self.offsets[k], self.offsets[k + 1]
        return self.lat[a:b], self.lon[a:b]

    @property
    def shed(self):
        """Хозпостройки (сараи, гаражи, летние кухни) -- не рисуются и не бьют: экономия расчёта и картинка без «лишних
        домов». Признак -- по контуру (источник в кэше не хранится): высота не известна (условная) и
          площадь меньше SHED_MAX_M2, или
          площадь меньше SHED_YARD_MAX_M2 и в SHED_YARD_R_M есть дом крупнее в SHED_YARD_RATIO раз (постройка во дворе).
        Белая Церковь (Overture): 30 тыс. контуров нейросети Microsoft из 47 тыс., половина -- меньше 40 м2, во дворах
        за домами из OSM. Считается один раз на ячейку."""
        import numpy as np
        m = self.__dict__.get("_shed")
        if m is not None:
            return m
        n = len(self)
        m = np.zeros(n, bool)
        if n:
            start = self.offsets[:-1]
            cnt = np.diff(self.offsets)
            bid = np.repeat(np.arange(n), cnt)
            ar = np.arange(len(self.lat))
            nxt = np.where(ar + 1 < self.offsets[1:][bid], ar + 1, start[bid])
            lat0 = float(self.lat.mean())
            kx = 111320.0 * math.cos(math.radians(lat0))
            x, y = (self.lon - self.lon.mean()) * kx, (self.lat - lat0) * 110540.0
            area = 0.5 * np.abs(np.add.reduceat(x * y[nxt] - x[nxt] * y, start))
            cx, cy = np.add.reduceat(x, start) / cnt, np.add.reduceat(y, start) / cnt
            m = self.assumed & (area < SHED_MAX_M2)
            cand = np.nonzero(self.assumed & ~m & (area < SHED_YARD_MAX_M2))[0]
            if len(cand):
                G = SHED_YARD_R_M
                gi, gj = np.floor(cx / G).astype(np.int64), np.floor(cy / G).astype(np.int64)
                grid = {}
                for k, key in enumerate(zip(gi.tolist(), gj.tolist())):
                    grid.setdefault(key, []).append(k)
                for k in cand.tolist():
                    for a in (gi[k] - 1, gi[k], gi[k] + 1):
                        hit = False
                        for b in (gj[k] - 1, gj[k], gj[k] + 1):
                            for o in grid.get((int(a), int(b)), ()):
                                if area[o] >= SHED_YARD_RATIO * area[k] and \
                                        (cx[o] - cx[k]) ** 2 + (cy[o] - cy[k]) ** 2 <= G * G:
                                    hit = True
                                    break
                            if hit:
                                break
                        if hit:
                            m[k] = True
                            break
        self._shed = m
        return m

    @property
    def touch(self):
        """Дом касается соседа (рамки с запасом 0.5 м пересекаются) -- такие не прореживаются (гаражи рядами, пристройки,
        как у osm2city). Считается один раз на ячейку."""
        import numpy as np
        m = self.__dict__.get("_touch")
        if m is not None:
            return m
        n = len(self)
        m = np.zeros(n, bool)
        if n > 1:
            b = self.bbox
            e_la = 0.5 / 110540.0
            e_lo = 0.5 / (111320.0 * math.cos(math.radians(float(b[:, 0].mean()))))
            order = np.argsort(b[:, 0])
            s0 = b[order, 0]
            for ii in range(n):
                i = order[ii]
                j_end = np.searchsorted(s0, b[i, 2] + 2 * e_la, "right")
                js = order[ii + 1:j_end]
                if not len(js):
                    continue
                ov = (b[js, 1] <= b[i, 3] + 2 * e_lo) & (b[i, 1] <= b[js, 3] + 2 * e_lo) & (b[js, 0] <= b[i, 2] + 2 * e_la)
                if ov.any():
                    m[i] = True
                    m[js[ov]] = True
        self._touch = m
        return m

    GRID_DEG = 0.001              # сетка для поиска дома под точкой: ячейка ~110 x 70 м

    def _grid(self):
        """Сетка: ключ ячейки -> дома, чья рамка её задевает (ключи отсортированы, дома -- подряд). Строится один раз."""
        import numpy as np
        g = self.__dict__.get("_grid_idx")
        if g is not None:
            return g
        b, G = self.bbox, self.GRID_DEG
        i0, i1 = np.floor(b[:, 0] / G).astype(np.int64), np.floor(b[:, 2] / G).astype(np.int64)
        j0, j1 = np.floor(b[:, 1] / G).astype(np.int64), np.floor(b[:, 3] / G).astype(np.int64)
        ni, nj = i1 - i0 + 1, j1 - j0 + 1
        cnt = ni * nj
        bid = np.repeat(np.arange(len(b)), cnt)
        loc = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        ii = i0[bid] + loc // nj[bid]
        jj = j0[bid] + loc % nj[bid]
        key = ii * 4000003 + jj
        order = np.argsort(key, kind="stable")
        g = self._grid_idx = (key[order], bid[order])
        return g

    def indices_at(self, lat: float, lon: float):
        """Номера зданий, в контуре которых лежит точка: кандидаты -- из ячейки сетки (_grid), затем рамка и
        точка-в-многоугольнике (раньше рамки перебирались у всех домов ячейки на каждом такте)."""
        import numpy as np
        if not len(self):
            return []
        b = self.bbox
        keys, ids = self._grid()
        k = int(math.floor(lat / self.GRID_DEG)) * 4000003 + int(math.floor(lon / self.GRID_DEG))
        a_, c_ = np.searchsorted(keys, k), np.searchsorted(keys, k, side="right")
        cand = ids[a_:c_]
        cand = cand[~self.shed[cand]]                                # сарай -- не рисуется, не бьёт
        cand = cand[(b[cand, 0] <= lat) & (lat <= b[cand, 2]) & (b[cand, 1] <= lon) & (lon <= b[cand, 3])]
        out = []
        for k in cand:
            la, lo = self.ring(int(k))
            j = np.roll(np.arange(len(la)), 1)
            crosses = ((la > lat) != (la[j] > lat)) & (lon < (lo[j] - lo) * (lat - la) / np.where(la[j] - la == 0, 1e-12, la[j] - la) + lo)
            if np.count_nonzero(crosses) % 2 == 1:
                out.append(int(k))
        return out

    def top_at(self, lat: float, lon: float) -> Tuple[float, bool]:
        """Высота здания (м) под точкой: 0 -- не над зданием."""
        best, best_assumed = 0.0, False
        for k in self.indices_at(lat, lon):
            if self.height[k] > best:
                best, best_assumed = float(self.height[k]), bool(self.assumed[k])
        return best, best_assumed


class BuildingLoader:
    """Фоновая загрузка зданий Overture по коридору маршрута: npz в папке buildings, иначе чтение квадрата из Overture."""

    def __init__(self, route_points: Sequence[Tuple[float, float]], folder: str, margin_km: float = DEFAULT_MARGIN_KM,
                 ttl_days: float = CACHE_TTL_DAYS, use_overture: Optional[bool] = None):
        self.cells = buildings_quadkeys_for_route(route_points, margin_km)   # квадраты quadkey (имя «cells» -- для строки состояния)
        self._route0 = tuple(route_points[0]) if len(route_points) else None
        self.dir = folder
        self.ttl_days = ttl_days
        self.data: Dict[str, BuildingCell] = {}
        self.bbox: Dict[str, Tuple[float, float, float, float]] = {k: quadkey_bbox(k) for k in self.cells}
        self.cells_done = self.from_cache = self.from_net = 0
        self.part = None
        self.last_error = None
        self.parts_ok = self.parts_failed = 0
        self.failed: List[Tuple[str, str]] = []
        self.finished, self._closed, self._thread = False, False, None
        self.paths: Dict[str, str] = {}                                  # квадрат -> файл кэша (Overture или Microsoft)
        self.use_overture = overture_available() if use_overture is None else use_overture
        self._ovt = OvertureBuildings(folder) if self.use_overture else None
        self.source_counts = {"overture": 0, "microsoft": 0}
        self.overture_error: Optional[str] = None
        self.overture_fails = 0                       # подряд; после OVERTURE_MAX_FAILS за этот запуск -- только Microsoft

    def ovt_path(self, qk: str) -> str:
        return os.path.join(self.dir, f"ovt_v{BUILDINGS_OVT_VERSION}_{qk}.npz")      # с признаками домов (11.12.2026)

    def ovt_old_path(self, qk: str) -> str:
        return os.path.join(self.dir, f"ovt_v{OVERTURE_CACHE_VERSION}_{qk}.npz")      # прежний кэш -- резерв без признаков

    def _fetch(url: str) -> bytes:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "MissionAnalyzer/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()

    def path(self, qk: str) -> str:
        return os.path.join(self.dir, f"ms_v{BUILDINGS_CACHE_VERSION}_{qk}.npz")

    def path_for(self, qk: str) -> str:
        return self.paths.get(qk) or self.path(qk)

    @staticmethod
    def load_file(path: str, ttl_days: Optional[float] = None) -> Optional[BuildingCell]:
        import numpy as np
        try:
            with np.load(path) as z:
                if ttl_days is not None and (time.time() - float(z["fetched"])) / 86400.0 > ttl_days:
                    return None
                attrs = {k: z["a_" + k] for k in ATTR_KEYS if "a_" + k in z.files}
                cell = BuildingCell(z["lat"], z["lon"], z["offsets"], z["height"], z["assumed"],
                                    attrs if len(attrs) == len(ATTR_KEYS) else None)
                if "roof_off" in z.files and "roof_tri" in z.files and "hsane" in z.files:   # крыши уже разрезаны
                    cell.roof_off = np.asarray(z["roof_off"], np.int64)
                    cell.roof_tri = np.asarray(z["roof_tri"], np.int64)
                    cell.hsane = np.asarray(z["hsane"], np.float32)
                return cell
        except (OSError, KeyError, ValueError):
            return None

    def _save(self, qk: str, cell: BuildingCell, path: Optional[str] = None) -> None:
        import numpy as np
        path = path or self.path(qk)
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = path + ".tmp.npz"
            extra = {"a_" + k: v for k, v in (cell.attrs or {}).items()}
            np.savez_compressed(tmp, lat=cell.lat, lon=cell.lon, offsets=cell.offsets, height=cell.height,
                                assumed=cell.assumed, fetched=np.array(time.time()), **extra)
            os.replace(tmp, path)
        except OSError:
            pass

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._closed = True

    def total(self) -> int:
        return sum(len(c) for c in list(self.data.values()))

    def loaded(self) -> List[Tuple[str, Tuple[float, float, float, float]]]:
        """Загруженные квадраты: [(файл npz, рамка)] -- видеокарта читает их сама."""
        return [(self.path_for(k), self.bbox[k]) for k in list(self.data) if os.path.isfile(self.path_for(k))]

    def top_at(self, lat: float, lon: float) -> Tuple[float, bool]:
        best = (0.0, False)
        for cell in self.cells_at(lat, lon):
            r = cell.top_at(lat, lon)
            if r[0] > best[0]:
                best = r
        return best

    def cell_at(self, lat: float, lon: float):
        """Ячейка зданий (BuildingCell), в которой лежит точка, или None (ещё не загружена). Плитка модели земли
        (geodata.bld_tiles) -- первой: дом лежит в плитке своего центра, поэтому смотрим и соседние плитки."""
        if self._tiles_mode:
            from .bld_tiles import TILE_DEG, tile_key
            ti, tj = int(math.floor(lat / TILE_DEG)), int(math.floor(lon / TILE_DEG))
            c = self.data.get(tile_key(ti, tj))
            if c is not None:
                return c
        return self.data.get(quadkey(lat, lon))

    def cells_at(self, lat: float, lon: float):
        """Все ячейки, где может лежать дом над точкой: квадрат и (плитки) плитка точки и соседние -- дом лежит в плитке
        своего центра."""
        out = [self.data.get(quadkey(lat, lon))]
        if self._tiles_mode:
            from .bld_tiles import TILE_DEG, tile_key
            ti, tj = int(math.floor(lat / TILE_DEG)), int(math.floor(lon / TILE_DEG))
            out += [self.data.get(tile_key(ti + a, tj + b)) for a in (0, -1, 1) for b in (0, -1, 1)]
        return [c for c in out if c is not None]

    _tiles_mode = False           # сейчас загружены плитки модели земли (а не квадраты)
    _tiles_ready: Dict[Tuple[int, int], Tuple[float, bool]] = {}

    def _cell_tiles_ready(self, i: int, j: int) -> bool:
        """Плитки домов клетки 0.25 градуса посчитаны на «Карте» (проверка -- не чаще раза в минуту на клетку)."""
        from .bld_tiles import cell_ready
        now = time.time()
        got = self._tiles_ready.get((i, j))
        if got is None or now - got[0] > 60.0:
            got = (now, cell_ready(self.dir, i, j, self.align))
            self._tiles_ready = dict(self._tiles_ready)
            self._tiles_ready[(i, j)] = got
        return got[1]

    def _without_ready(self, cell):
        """Квадрат без домов, чей центр -- в клетке с готовыми плитками (они придут плитками: не рисовать дважды)."""
        from .bld_tiles import without_ready
        return without_ready(cell, self._cell_tiles_ready)

    def _load_tile(self, key: str) -> None:
        from .bld_tiles import parse_key, tile_path, tile_bbox
        ti, tj = parse_key(key)
        path = tile_path(self.dir, ti, tj)
        self.bbox[key] = tile_bbox(ti, tj)
        cell = self.load_file(path) if os.path.isfile(path) else BuildingCell([], [], [0], [], [])
        if cell is None:
            cell = BuildingCell([], [], [0], [], [])
        cell.clean = True                                            # уже сдвинута под снимок и без ложных «домов»
        try:
            cell._grid()                                             # сетка поиска -- здесь, в фоне, а не в такте удара
        except Exception:
            pass
        self.data[key] = cell
        if os.path.isfile(path):
            self.paths[key] = path
            self.source_counts["tiles"] = self.source_counts.get("tiles", 0) + 1

    follow = False                # в полёте: квадраты вокруг борта догружаются и вне маршрута
    align = None                  # geodata.align.AlignMap: дома сдвигаются под снимок при загрузке (файл на диске -- как скачан)
    focus = None                  # (широта, долгота) борта -- ставит симуляция
    FOLLOW_RADIUS_KM = 6.0
    FOLLOW_RETRY_S = 60.0
    window_km = None              # в полёте: квадраты маршрута ближе window_km к борту (None -- все сразу, как раньше)
    UNLOAD_KM = 40.0              # ... а дальше этого -- выгружать из памяти (вернётся борт -- загрузятся снова)
    limit = None                  # (шир, долг, км): дальность полёта от дома -- квадраты и плитки дальше не грузятся (16.12.2026)

    def _qk_in(self, qk) -> bool:
        return self.limit is None or self._qk_km(qk, self.limit) <= self.limit[2]
    idle = False
    version = 0                   # меняется, когда меняется набор загруженных квадратов

    @staticmethod
    def own_only(qk: str, cell):
        """Только дома, чей центр -- в этом квадрате (17.12.2026). Overture отдаёт все дома, задевающие рамку: дом на
        границе двух квадратов попадал в оба и рисовался дважды. Центр дома -- ровно в одном квадрате, ни один не теряется."""
        if cell is None or not len(cell):
            return cell
        import numpy as np
        S, W, N, E = quadkey_bbox(qk)
        bb = cell.bbox
        la, lo = (bb[:, 0] + bb[:, 2]) / 2.0, (bb[:, 1] + bb[:, 3]) / 2.0
        ok = (la >= S) & (la < N) & (lo >= W) & (lo < E)
        return cell if ok.all() else cell.subset(np.nonzero(ok)[0])

    def _load_qk(self, n: int, qk: str) -> None:
        """Один квадрат: Overture (кэш, сеть), иначе прежние файлы на диске. Дома -- только свои (own_only).
        Сборка мусора Python на это время приостановлена (gc_paused): сотни тысяч домов квадрата -- миллионы временных
        объектов, полная сборка из-за них останавливала все потоки на секунды (окно и телеметрия в полёте, 18.12.2026)."""
        with gc_paused():
            self._load_qk_body(n, qk)

    def _load_qk_body(self, n: int, qk: str) -> None:
        cell = None
        if self.use_overture:                                    # Overture: свой кэш, затем сеть
            cell = self.load_file(self.ovt_path(qk), self.ttl_days)
            if cell is not None:
                self.paths[qk] = self.ovt_path(qk)
                self.source_counts["overture"] += 1
            elif self.overture_fails < OVERTURE_MAX_FAILS:
                try:
                    self.part = (n + 1, "Overture")
                    items = self._ovt.read(self.bbox[qk])
                    cell = BuildingCell.from_parsed(items)
                    cell = overlap_clean(self.own_only(qk, cell))[0]     # в файл -- уже свои дома без перекрытий OSM
                    self._save(qk, cell, self.ovt_path(qk))
                    self.paths[qk] = self.ovt_path(qk)
                    self.from_net += 1
                    self.parts_ok += 1
                    self.source_counts["overture"] += 1
                    self.overture_fails = 0
                except Exception as ex:                          # Overture не вышел -- этот квадрат из резервного кэша
                    self.overture_error = f"{type(ex).__name__}: {ex}"
                    self.overture_fails += 1
                    cell = None
            if cell is not None:
                cell = self.own_only(qk, cell)
                self.data[qk] = self.align.shift_cell(cell) if self.align is not None else cell
                self.cells_done = n + 1
                self.part = None
                return
        # Overture не дал квадрат (нет pyarrow, нет сети) -- резерв: прежние файлы Overture или Microsoft на диске
        for path in (self.ovt_path(qk), self.ovt_old_path(qk), self.path(qk)):
            old = self.own_only(qk, self.load_file(path))
            if old is not None:
                old = overlap_clean(old)[0]                          # прежние файлы -- без чистки (17.12.2026)
                self.data[qk] = self.align.shift_cell(old) if self.align is not None else old
                self.paths[qk] = path
                self.source_counts["microsoft" if path == self.path(qk) else "overture"] += 1
                self.from_cache += 1
                break
        else:
            self.last_error = self.overture_error or ("pyarrow не встановлено" if not self.use_overture else "немає даних")
            self.parts_failed += 1
            self.failed.append((qk, self.last_error))
        self.cells_done = n + 1
        self.part = None

    def _qk_km(self, qk, f) -> float:
        s_, w_, n_, e_ = self.bbox.get(qk) or quadkey_bbox(qk)
        dla = max(s_ - f[0], 0.0, f[0] - n_)
        dlo = max(w_ - f[1], 0.0, f[1] - e_)
        return math.hypot(dla * 110.54, dlo * 111.32 * max(math.cos(math.radians(f[0])), 0.05))

    def _run_window(self) -> None:
        """В полёте: держать загруженными квадраты маршрута ближе window_km к борту (и вокруг борта FOLLOW_RADIUS_KM вне
        маршрута), дальние UNLOAD_KM -- выгружать. Раньше грузился весь маршрут сразу: на длинном -- миллионы домов, гигабайты
        памяти и минуты процессора, а борт мог и не долететь."""
        route = [q for q in self.cells if self._qk_in(q)]
        tried: Dict[str, float] = {}
        n = 0
        from .bld_tiles import tiles_near, tile_key, parse_key, tile_km, cell_of_tile
        lim = self.limit
        while not self._closed:
            f = self.focus or getattr(self, "_route0", None)
            if f is None:
                time.sleep(0.5)
                continue
            near = [t for t in tiles_near(f, self.window_km) if lim is None or tile_km(t[0], t[1], lim) <= lim[2]]
            ready = [(ti, tj) for ti, tj in near if self._cell_tiles_ready(*cell_of_tile(ti, tj))]
            if ready:
                # где модель земли посчитана -- только плитки рядом (сдвинутые, без ложных), а не квадрат 45 км целиком
                self._tiles_mode = True
                for q in list(self.data):
                    k = parse_key(q)
                    if k is not None and tile_km(k[0], k[1], f) > self.window_km * 1.5:
                        self.data.pop(q, None)
                        self.version += 1
                todo_t = [tile_key(ti, tj) for ti, tj in ready if tile_key(ti, tj) not in self.data]
                if todo_t:
                    self.idle = False
                    for key in todo_t[:4]:                               # ближние первыми, порциями
                        try:
                            self._load_tile(key)
                        except Exception as exc:
                            self.failed.append((key, f"{type(exc).__name__}: {exc}"))
                        if key not in self.cells:
                            self.cells.append(key)
                    self.cells_done = len(self.data)
                    self.version += 1
                    continue
                if len(ready) == len(near):                              # всё вокруг -- плитками: квадраты не нужны
                    for q in [q for q in list(self.data) if parse_key(q) is None]:
                        self.data.pop(q, None)
                        self.version += 1
                    self.idle = True
                    self.finished = True
                    time.sleep(0.5)
                    continue
                # часть окна -- без модели земли: туда квадрат (из него вырезаются дома посчитанных клеток)
                need = {quadkey((ti + 0.5) * 0.05, (tj + 0.5) * 0.05) for ti, tj in near if (ti, tj) not in set(ready)}
                for q in [q for q in list(self.data) if parse_key(q) is None and q not in need]:
                    self.data.pop(q, None)
                    self.version += 1
                todo_q = [q for q in need if q not in self.data and time.time() - tried.get(q, -1e9) > self.FOLLOW_RETRY_S]
                if not todo_q:
                    self.idle = True
                    self.finished = True
                    time.sleep(0.5)
                    continue
                self.idle = False
                qk = todo_q[0]
                tried[qk] = time.time()
                self.bbox.setdefault(qk, quadkey_bbox(qk))
                if qk not in self.cells:
                    self.cells.append(qk)
                try:
                    self._load_qk(n, qk)
                    if qk in self.data:
                        self.data[qk] = self._without_ready(self.data[qk])
                except Exception as exc:
                    self.failed.append((qk, f"{type(exc).__name__}: {exc}"))
                n += 1
                self.version += 1
                continue
            if self._tiles_mode:                                         # вокруг борта модели земли нет -- только квадраты
                self._tiles_mode = False
                for q in [q for q in list(self.data) if parse_key(q) is not None]:
                    self.data.pop(q, None)
                self.version += 1
            want = [q for q in route if self._qk_km(q, f) <= self.window_km]
            if self.follow:
                want += [q for q in buildings_quadkeys_for_route([f], self.FOLLOW_RADIUS_KM) if q not in want and self._qk_in(q)]
            for q in [q for q in list(self.data) if parse_key(q) is None and self._qk_km(q, f) > self.UNLOAD_KM]:
                self.data.pop(q, None)                                   # далеко позади (или впереди после перемотки)
                self.version += 1
            todo = [q for q in want if q not in self.data and time.time() - tried.get(q, -1e9) > self.FOLLOW_RETRY_S]
            if not todo:
                self.idle = True
                if not self.finished and all(q in self.data or q in tried for q in route):
                    self.finished = True
                time.sleep(1.0)
                continue
            self.idle = False
            todo.sort(key=lambda q: self._qk_km(q, f))
            qk = todo[0]
            tried[qk] = time.time()
            if qk not in self.bbox:
                self.bbox[qk] = quadkey_bbox(qk)
            if qk not in self.cells:
                self.cells.append(qk)
            try:
                self._load_qk(n, qk)
            except Exception as exc:
                self.failed.append((qk, f"{type(exc).__name__}: {exc}"))
            n += 1
            self.version += 1
        self.part = None

    def _run(self) -> None:
        if self.window_km:
            return self._run_window()
        try:
            for n, qk in enumerate([q for q in self.cells if self._qk_in(q)]):
                if self._closed:
                    return
                self._load_qk(n, qk)
        finally:
            self.finished = True
            self.part = None
        tried: Dict[str, float] = {}
        while self.follow and not self._closed:                      # полёт вне коридора: квадраты вокруг борта
            f = self.focus
            todo = [q for q in (buildings_quadkeys_for_route([f], self.FOLLOW_RADIUS_KM) if f else [])
                    if q not in self.data and self._qk_in(q) and time.time() - tried.get(q, -1e9) > self.FOLLOW_RETRY_S]
            if not todo:
                time.sleep(1.0)
                continue
            fi, fo = f
            todo.sort(key=lambda q: (sum(quadkey_bbox(q)[0::2]) / 2 - fi) ** 2 + (sum(quadkey_bbox(q)[1::2]) / 2 - fo) ** 2)
            qk = todo[0]
            tried[qk] = time.time()
            if qk not in self.bbox:
                self.bbox[qk] = quadkey_bbox(qk)
                self.cells.append(qk)
            try:
                self._load_qk(len(self.cells) - 1, qk)
            except Exception as exc:
                self.failed.append((qk, f"{type(exc).__name__}: {exc}"))


class OvertureBuildings(OvertureReader):
    """Здания Overture: общий читатель (каталог STAC, только нужные файлы) + высота из height или этажности."""

    def __init__(self, folder: str):
        super().__init__(folder, "buildings", "building")

    COLS = ["height", "num_floors", "geometry", "class", "roof_shape", "facade_color", "roof_color", "facade_material",
            "sources", "names", "is_underground"]

    def read(self, bbox) -> List[tuple]:
        """Здания рамки (юг, запад, север, восток): [(кольцо (lat, lon), высота, условная ли, признаки)]. Подземные -- нет."""
        out = []
        for r in self.table(bbox, self.COLS):
            if r.get("is_underground"):
                continue
            ring = _wkb_outer_ring(r.get("geometry"))
            if ring is None:
                continue
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            src = r.get("sources") or []
            try:
                ml = "microsoft" in str((src[0] or {}).get("dataset", "")).lower() if src else False
            except (AttributeError, IndexError, TypeError):
                ml = False
            nm = r.get("names") or {}
            a = {"btype": _code(_BT, r.get("class")), "roof": _code(_RF, r.get("roof_shape")),
                 "fmat": _code(_FM, r.get("facade_material")), "fcol": _rgb(r.get("facade_color")),
                 "rcol": _rgb(r.get("roof_color")), "ml": ml,
                 "name": str((nm.get("primary") if isinstance(nm, dict) else "") or "")[:80]}
            h, fl = r.get("height"), r.get("num_floors")
            if h is not None and 1.5 <= float(h) <= 900.0:
                out.append((ring, float(h), False, a))
            elif fl is not None and 0 < int(fl) < 250:
                out.append((ring, int(fl) * FLOOR_HEIGHT_M + ROOF_ALLOWANCE_M, False, a))
            else:
                out.append((ring, building_height_by_area(_ring_area_m2(ring)), True, a))
        return out
