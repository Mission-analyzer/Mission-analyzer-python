"""geodata/car_route.py -- маршрут «Машини» (окно «3D», вкладка «Машина», 10.12.2026): из точки А в точку Б по дорогам.

Дороги -- Overture Maps transportation/segment (тот же источник и кэш, что у ориентиров «Карти»): только машинные классы
(DRIVE_CLASSES), без тротуаров, тропинок и велодорожек. Связи дорог у Overture заданы явно (connectors: точки сегмента,
где он соединён с другими), поэтому граф строится по ним, без угадывания по совпадению координат. А и Б притягиваются
к ближайшему узлу графа, путь -- кратчайший по длине (Дейкстра).
10.12.2026: учитываются запреты Overture (access_restrictions): односторонние участки -- только по ходу, закрытые для
машин -- не берутся. Обратный путь Б -> А строится отдельно: у трассы с разделёнными полотнами (М-06) он идёт по своему.
"""
from __future__ import annotations

import bisect
import heapq
import json
import math
import os
from typing import List, Optional, Tuple

DRIVE_CLASSES = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
                 "living_street", "service", "unknown"}
MARGIN_DEG = 0.02          # запас вокруг А и Б при выборке дорог (~2 км): объезд может выйти за прямоугольник А-Б
SNAP_MAX_M = 500.0         # точка дальше этого от любой дороги -- «дороги поруч немає»


def dist_m(a, b) -> float:
    return math.hypot((a[0] - b[0]) * 110540.0, (a[1] - b[1]) * 111320.0 * math.cos(math.radians(a[0])))


def path_length_m(pts) -> float:
    return sum(dist_m(a, b) for a, b in zip(pts, pts[1:]))


def parse_point(text: str) -> Tuple[float, float]:
    """«50.3960, 30.4300» (как копирует Google Maps) -> (широта, долгота). ValueError -- если не разобрать."""
    parts = [p for p in text.replace(";", ",").replace("\t", " ").replace(",", " ").split() if p]
    if len(parts) != 2:
        raise ValueError(text)
    la, lo = float(parts[0]), float(parts[1])
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        raise ValueError(text)
    return la, lo


ROADS_TILE_DEG = 0.1        # дороги для маршрутов -- плитками 0.1° (~11 x 7 км) в кэше: прочитано из сети раз -- дальше с диска
ROADS_VERSION = 1
ROAD_COLS = ["id", "subtype", "class", "connectors", "access_restrictions", "geometry"]


def roads_tile_path(cache_dir: str, ti: int, tj: int) -> str:
    return os.path.join(cache_dir, f"car_roads_v{ROADS_VERSION}_{ti}_{tj}.json")


def fetch_roads(cache_dir: str, a, b) -> list:
    """Сегменты дорог Overture вокруг А и Б. 12.12.2026: плитками с диска (car_roads_v1_*.json в кэше карт); из сети --
    только плитки, которых ещё нет (раньше -- каждый раз весь район из сети)."""
    S, W = min(a[0], b[0]) - MARGIN_DEG, min(a[1], b[1]) - MARGIN_DEG * 1.5
    N, E = max(a[0], b[0]) + MARGIN_DEG, max(a[1], b[1]) + MARGIN_DEG * 1.5
    tiles = [(ti, tj) for ti in range(math.floor(S / ROADS_TILE_DEG), math.floor(N / ROADS_TILE_DEG) + 1)
             for tj in range(math.floor(W / ROADS_TILE_DEG), math.floor(E / ROADS_TILE_DEG) + 1)]
    rows, seen = [], set()
    rd = None
    for ti, tj in tiles:
        path = roads_tile_path(cache_dir, ti, tj)
        got = None
        try:
            with open(path, encoding="utf-8") as fh:
                got = json.load(fh)
            for r in got:
                g = r.get("geometry")
                r["geometry"] = bytes.fromhex(g) if isinstance(g, str) else g
        except (OSError, ValueError):
            got = None
        if got is None:
            import pyarrow.dataset as ds
            from geodata.overture import OvertureReader
            if rd is None:
                rd = OvertureReader(cache_dir, "transportation", "segment")
            box = (ti * ROADS_TILE_DEG, tj * ROADS_TILE_DEG, (ti + 1) * ROADS_TILE_DEG, (tj + 1) * ROADS_TILE_DEG)
            got = [r for r in rd.table(box, ROAD_COLS, ds.field("subtype") == "road") if r.get("class") in DRIVE_CLASSES]
            try:
                os.makedirs(cache_dir, exist_ok=True)
                out = [dict(r, geometry=(bytes(r["geometry"]).hex() if r.get("geometry") is not None else None)) for r in got]
                with open(path + ".part", "w", encoding="utf-8") as fh:
                    json.dump(out, fh, default=str)
                os.replace(path + ".part", path)
            except OSError:
                pass
        for r in got:                                            # сегмент через край плиток -- в обеих: один раз
            k = r.get("id")
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    return rows


def _car_mode(when) -> bool:
    """Запрет касается легковой машины: режим не указан или среди режимов есть машинный."""
    mode = (when or {}).get("mode")
    return not mode or any(m in ("motor_vehicle", "car", "vehicle") for m in mode)


def directions(r) -> tuple:
    """(можно по ходу геометрии, можно против) -- по access_restrictions сегмента. Запреты по габаритам, времени и
    «разрешено только ...» не учитываются (машина -- обычная легковая)."""
    fwd = back = True
    for a in r.get("access_restrictions") or []:
        if a.get("access_type") != "denied":
            continue
        w = a.get("when") or {}
        if w.get("during") or w.get("vehicle") or w.get("using") or w.get("recognized") or not _car_mode(w):
            continue
        h = w.get("heading")
        if h == "backward":
            back = False
        elif h == "forward":
            fwd = False
        else:
            fwd = back = False
    return fwd, back


def build_graph(rows):
    """Сегменты -> граф: {узел: [(сосед, длина м, точки [(шир, долг)])]}, {узел: (шир, долг)}. Рёбра -- направленные
    (односторонние участки -- только по ходу)."""
    from geodata.overture import _wkb_line
    graph, pos = {}, {}
    for r in rows:
        if r.get("class") not in DRIVE_CLASSES:
            continue
        fwd, back = directions(r)
        if not fwd and not back:
            continue
        g = r.get("geometry")
        line = _wkb_line(bytes(g)) if g is not None else None
        if not line or len(line) < 2:
            continue
        pts = [(la, lo) for lo, la in line]
        cum = [0.0]
        for p, q in zip(pts, pts[1:]):
            cum.append(cum[-1] + dist_m(p, q))
        total = cum[-1]
        if total <= 0:
            continue
        cons = sorted((c for c in (r.get("connectors") or []) if c.get("connector_id")), key=lambda c: float(c.get("at") or 0))
        for c1, c2 in zip(cons, cons[1:]):
            d1, d2 = float(c1["at"]) * total, float(c2["at"]) * total
            i = min(range(len(cum)), key=lambda k: abs(cum[k] - d1))
            j = min(range(len(cum)), key=lambda k: abs(cum[k] - d2))
            if j <= i:
                continue
            part = pts[i:j + 1]
            u, v = c1["connector_id"], c2["connector_id"]
            pos[u], pos[v] = part[0], part[-1]
            length = cum[j] - cum[i]
            if fwd:
                graph.setdefault(u, []).append((v, length, part))
            if back:
                graph.setdefault(v, []).append((u, length, part[::-1]))
    return graph, pos


def _nearest(pos, p):
    best = min(pos, key=lambda k: dist_m(pos[k], p)) if pos else None
    return best, (dist_m(pos[best], p) if best is not None else float("inf"))


SNAP_NEAR_M = 80.0         # узлы ближе этого к точке -- все кандидаты в начало/конец пути (у трассы с двумя полотнами
                           # точка рядом с обоими: путь сам выберет полотно, по которому можно ехать в нужную сторону)


def _near_nodes(pos, p):
    """[(узел, расстояние)] -- все ближе SNAP_NEAR_M, а если таких нет -- один ближайший."""
    best, d = _nearest(pos, p)
    if best is None:
        return []
    near = [(k, dist_m(q, p)) for k, q in pos.items() if abs(q[0] - p[0]) < 0.002 and abs(q[1] - p[1]) < 0.003]
    near = [(k, dd) for k, dd in near if dd <= SNAP_NEAR_M]
    return near or [(best, d)]


def shortest(graph, pos, a, b) -> Tuple[Optional[List[Tuple[float, float]]], str]:
    """Кратчайший путь А -> Б (по направленным рёбрам). -> (точки, "") или (None, причина). Начало и конец -- любой узел
    рядом с точкой (штраф -- расстояние до него): так на разделённой трассе путь выбирает нужное полотно."""
    starts, ends = _near_nodes(pos, a), _near_nodes(pos, b)
    if not starts:
        return None, "nodata"
    if min(d for _k, d in starts) > SNAP_MAX_M:
        return None, "far_a"
    if min(d for _k, d in ends) > SNAP_MAX_M:
        return None, "far_b"
    end_cost = dict(ends)
    if set(k for k, _d in starts) & set(end_cost):
        return None, "same"
    best = {}
    prev = {}
    q = []
    for k, d in starts:
        best[k] = d
        heapq.heappush(q, (d, k))
    done_t, done_cost = None, float("inf")
    while q:
        d, u = heapq.heappop(q)
        if d >= done_cost:
            break
        if d > best.get(u, float("inf")):
            continue
        if u in end_cost and d + end_cost[u] < done_cost:
            done_t, done_cost = u, d + end_cost[u]
        for v, length, part in graph.get(u, ()):
            nd = d + length
            if nd < best.get(v, float("inf")):
                best[v] = nd
                prev[v] = (u, part)
                heapq.heappush(q, (nd, v))
    if done_t is None:
        return None, "nopath"
    parts, u = [], done_t
    while u in prev:
        u, part = prev[u][0], prev[u][1]
        parts.append(part)
    if not parts:
        return None, "same"
    out: List[Tuple[float, float]] = []
    for part in reversed(parts):
        out.extend(part if not out else part[1:])
    return out, ""


def build_route(cache_dir: str, a, b):
    """Всё сразу: дороги -> граф -> пути А -> Б и Б -> А. -> (туда, обратно, причина, число сегментов дорог); при ошибке
    туда/обратно -- None."""
    rows = fetch_roads(cache_dir, a, b)
    graph, pos = build_graph(rows)
    pts, why = shortest(graph, pos, a, b)
    if not pts:
        return None, None, why, len(rows)
    back, why_b = shortest(graph, pos, b, a)
    if not back:
        return None, None, "noback" if why_b == "nopath" else why_b, len(rows)
    return pts, back, "", len(rows)


# ---- «Електричка» (18.12.2026): маршрут по путям -- тот же источник (Overture transportation/segment, subtype rail) ----
# Пути -- плитками в кэше (car_rails_v1_*.json), как дороги. Граф -- по connectors, но поезд, в отличие от машины, не
# разворачивается на стрелке: со стрелки можно уйти только на путь, продолжающий направление (угол меньше RAIL_TURN_MAX_DEG),
# поэтому кратчайший путь ищется по рёбрам с направлением, а не по узлам. Обратно -- тот же путь наоборот (поезд идёт
# назад по своей колее, головной вагон с другой стороны).
RAIL_CLASSES = {"standard_gauge"}            # электричка -- по магистральным путям (не трамвай, не метро, не узкоколейка)
RAIL_SKIP_FLAGS = {"is_disused", "is_abandoned", "is_under_construction"}
RAIL_SLOW_FLAGS = {"is_yard", "is_siding", "is_spur", "is_service"}   # станционные и подъездные -- в 3 раза «длиннее»
RAIL_SLOW_K = 3.0
RAIL_TURN_MAX_DEG = 35.0                     # стрелка: с пути на путь -- только почти прямо
RAIL_COLS = ["id", "subtype", "class", "connectors", "rail_flags", "geometry"]
RAILS_VERSION = 1
RAIL_SNAP_MAX_M = 300.0


def rails_tile_path(cache_dir: str, ti: int, tj: int) -> str:
    return os.path.join(cache_dir, f"car_rails_v{RAILS_VERSION}_{ti}_{tj}.json")


def fetch_rails(cache_dir: str, a, b) -> list:
    """Сегменты путей Overture вокруг А и Б -- плитками ROADS_TILE_DEG с диска; из сети -- только недостающие."""
    S, W = min(a[0], b[0]) - MARGIN_DEG, min(a[1], b[1]) - MARGIN_DEG * 1.5
    N, E = max(a[0], b[0]) + MARGIN_DEG, max(a[1], b[1]) + MARGIN_DEG * 1.5
    tiles = [(ti, tj) for ti in range(math.floor(S / ROADS_TILE_DEG), math.floor(N / ROADS_TILE_DEG) + 1)
             for tj in range(math.floor(W / ROADS_TILE_DEG), math.floor(E / ROADS_TILE_DEG) + 1)]
    rows, seen = [], set()
    rd = None
    for ti, tj in tiles:
        path = rails_tile_path(cache_dir, ti, tj)
        got = None
        try:
            with open(path, encoding="utf-8") as fh:
                got = json.load(fh)
            for r in got:
                g = r.get("geometry")
                r["geometry"] = bytes.fromhex(g) if isinstance(g, str) else g
        except (OSError, ValueError):
            got = None
        if got is None:
            import pyarrow.dataset as ds
            from geodata.overture import OvertureReader
            if rd is None:
                rd = OvertureReader(cache_dir, "transportation", "segment")
            box = (ti * ROADS_TILE_DEG, tj * ROADS_TILE_DEG, (ti + 1) * ROADS_TILE_DEG, (tj + 1) * ROADS_TILE_DEG)
            got = [r for r in rd.table(box, RAIL_COLS, ds.field("subtype") == "rail") if r.get("class") in RAIL_CLASSES]
            try:
                os.makedirs(cache_dir, exist_ok=True)
                out = [dict(r, geometry=(bytes(r["geometry"]).hex() if r.get("geometry") is not None else None)) for r in got]
                with open(path + ".part", "w", encoding="utf-8") as fh:
                    json.dump(out, fh, default=str)
                os.replace(path + ".part", path)
            except OSError:
                pass
        for r in got:
            k = r.get("id")
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    return rows


def _rail_flags(r, a0: float, a1: float) -> set:
    """Флаги участка [a0, a1] сегмента (доли длины): флаги с between, задевающим участок, и флаги без between."""
    out = set()
    for f in r.get("rail_flags") or []:
        bt = f.get("between")
        if bt and (bt[1] <= a0 or bt[0] >= a1):
            continue
        out.update(f.get("values") or ())
    return out


def build_rail_graph(rows):
    """Пути -> рёбра в обе стороны: [(из узла, в узел, длина (с поправкой), точки, курс в начале, курс в конце)] и узлы."""
    from geodata.overture import _wkb_line
    edges, pos = [], {}
    for r in rows:
        if r.get("class") not in RAIL_CLASSES:
            continue
        g = r.get("geometry")
        line = _wkb_line(bytes(g)) if g is not None else None
        if not line or len(line) < 2:
            continue
        pts = [(la, lo) for lo, la in line]
        cum = [0.0]
        for p, q in zip(pts, pts[1:]):
            cum.append(cum[-1] + dist_m(p, q))
        total = cum[-1]
        if total <= 0:
            continue
        cons = sorted((c for c in (r.get("connectors") or []) if c.get("connector_id")), key=lambda c: float(c.get("at") or 0))
        for c1, c2 in zip(cons, cons[1:]):
            a0, a1 = float(c1["at"]), float(c2["at"])
            fl = _rail_flags(r, a0, a1)
            if fl & RAIL_SKIP_FLAGS:
                continue
            d1, d2 = a0 * total, a1 * total
            if d2 - d1 < 0.01:
                continue
            part = _cut(pts, cum, d1, d2)                            # точно между соединениями: у длинных путей точек
            u, v = c1["connector_id"], c2["connector_id"]            # мало, и два соединения попадали на одну точку --
            pos[u], pos[v] = part[0], part[-1]                       # ребро выпадало, путь обрывался
            cost = (d2 - d1) * (RAIL_SLOW_K if fl & RAIL_SLOW_FLAGS else 1.0)
            for p_ in (part, part[::-1]):
                edges.append((u if p_ is part else v, v if p_ is part else u, cost, p_, _bearing(p_, 0), _bearing(p_, -1)))
    return edges, pos


def _cut(pts, cum, d1: float, d2: float):
    """Кусок ломаной от d1 до d2 метров вдоль неё (концы -- интерполяцией)."""
    def at(d):
        k = max(1, min(len(cum) - 1, bisect.bisect_left(cum, d)))
        seg = cum[k] - cum[k - 1]
        f = 0.0 if seg <= 0 else (d - cum[k - 1]) / seg
        (a0, o0), (a1, o1) = pts[k - 1], pts[k]
        return k, (a0 + f * (a1 - a0), o0 + f * (o1 - o0))
    i, p1 = at(d1)
    j, p2 = at(d2)
    return [p1] + [pts[k] for k in range(i, j) if d1 < cum[k] < d2] + [p2]


def _bearing(pts, end: int) -> float:
    """Курс (°) у начала (end = 0) или конца (end = -1) ломаной -- по отрезку ~10 м, чтобы излом последней точки не мешал."""
    if end == 0:
        a = pts[0]
        b = next((q for q in pts[1:] if dist_m(a, q) >= 10.0), pts[-1])
    else:
        b = pts[-1]
        a = next((q for q in reversed(pts[:-1]) if dist_m(q, b) >= 10.0), pts[0])
    return math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0])) % 360.0


def shortest_rail(edges, pos, a, b) -> Tuple[Optional[List[Tuple[float, float]]], str]:
    """Кратчайший путь по путям А -> Б: Дейкстра по рёбрам, переход на следующее ребро -- если курс меняется меньше
    RAIL_TURN_MAX_DEG (поезд не уходит со стрелки назад, на соседнюю ветку)."""
    if not pos:
        return None, "nodata"
    starts, ends = _near_nodes(pos, a), _near_nodes(pos, b)
    if min(d for _k, d in starts) > RAIL_SNAP_MAX_M:
        return None, "far_a"
    if min(d for _k, d in ends) > RAIL_SNAP_MAX_M:
        return None, "far_b"
    end_cost = dict(ends)
    out_of = {}
    for k, e in enumerate(edges):
        out_of.setdefault(e[0], []).append(k)
    best, prev, q = {}, {}, []
    start_cost = dict(starts)
    for node, d in starts:
        for k in out_of.get(node, ()):
            c = d + edges[k][2]
            if c < best.get(k, float("inf")):
                best[k] = c
                heapq.heappush(q, (c, k))
    done_k, done_cost = None, float("inf")
    while q:
        c, k = heapq.heappop(q)
        if c >= done_cost:
            break
        if c > best.get(k, float("inf")):
            continue
        e = edges[k]
        if e[1] in end_cost and c + end_cost[e[1]] < done_cost:
            done_k, done_cost = k, c + end_cost[e[1]]
        for k2 in out_of.get(e[1], ()):
            e2 = edges[k2]
            if e2[1] == e[0] and e2[3][-1] == e[3][0]:
                continue                                         # то же ребро назад
            turn = abs((e2[4] - e[5] + 180.0) % 360.0 - 180.0)
            if turn > RAIL_TURN_MAX_DEG:
                continue
            c2 = c + e2[2]
            if c2 < best.get(k2, float("inf")):
                best[k2] = c2
                prev[k2] = k
                heapq.heappush(q, (c2, k2))
    if done_k is None:
        return None, "nopath" if start_cost else "nodata"
    chain, k = [], done_k
    while True:
        chain.append(edges[k][3])
        if k not in prev:
            break
        k = prev[k]
    out: List[Tuple[float, float]] = []
    for part in reversed(chain):
        out.extend(part if not out else part[1:])
    return out, ""


def build_rail_route(cache_dir: str, a, b):
    """Электричка: пути -> граф -> путь А -> Б; обратно -- он же наоборот. -> (туда, обратно, причина, число сегментов)."""
    rows = fetch_rails(cache_dir, a, b)
    edges, pos = build_rail_graph(rows)
    pts, why = shortest_rail(edges, pos, a, b)
    if not pts:
        return None, None, why, len(rows)
    return pts, pts[::-1], "", len(rows)


def build_route_for(key: str, cache_dir: str, a, b):
    """Маршрут машины key: по дорогам или (электричка) по путям."""
    from geodata import vehicles as V
    if V.is_train(key):
        return build_rail_route(cache_dir, a, b)
    return build_route(cache_dir, a, b)
