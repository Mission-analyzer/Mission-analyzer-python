"""Мосты: подробное описание для камеры, проверки удара и модели земли (как «стол» у аэродромов).

Мост в данных (Overture / OSM) -- это кусок линии дороги или пути с шириной и уровнем. Из него строится описание:
  * НАСТИЛ -- профиль высоты по готовой земле (obstacles.bridge_deck: берега на профиле дороги, просвет над руслом);
  * ОПОРЫ -- по месту: для известных мостов -- по настоящим пролётам из справочника, для остальных -- с шагом по длине
    моста (эстакада ~33 м, длинный мост ~55 м, очень длинный ~63 м);
  * КОНСТРУКЦИЯ -- для мостов из справочника: вантовый (пилон и ванты «арфой» или «веером»), арочный (арка над главным
    пролётом с подвесками), ферма. Без справочника -- балочный мост на опорах.
Справочник один (05.12.2026): geodata/bridges.json (открытые данные, у каждой записи источник; там же имена мостов с
кнопки «Перейменувати»). Прежний bridges.json рядом с программой переносится в него при первом старте (migrate_personal)
и становится bridges.json.merged.bak.

Описание считается на вкладке «Карта» вместе с моделью земли (ground_model) и читается камерой и проверкой удара; без
модели -- тем же кодом на лету. Конструкции отдаются одинаково для обоих: список «балок» (отрезок, радиус, часть) --
камера строит из них призмы, проверка удара меряет расстояние до них. Удар -- только о нарисованное."""
from __future__ import annotations

import json
import math
import os
import time
from typing import List, Optional, Sequence

# справочник: известные мосты (geodata/bridges_<страна>.json). spans -- пролёты по порядку от конца spans_from (м); pylon_at --
# номер опоры (0 -- первый берег, 1 -- между 1-м и 2-м пролётом, ...); height_m -- высота пилона над землёй; clearance_m --
# просвет над водой в главном пролёте; rise_m -- подъём арки над настилом. Все куски моста в radius_m от точки -- одна
# конструкция (арка/ферма -- над каждым куском своя; together: true -- одна на все куски, по ширине width_m).
# Записи только с name и bridge_id -- имена мостов.
# 09.12.2026: справочник -- по странам, bridges_<код ISO 3166>.json (ua, by, pl, ru...); читаются все, сводятся в один.
# 10.12.2026: формат -- GeoJSON (bridges_<код>.geojson): FeatureCollection, точка [долгота, широта], свойства с именами
# OSM там, где смысл совпадает (name, bridge:structure, width, source), остальные -- наши, с префиксом ma: (как у
# аэродромов). Внутри программы записи -- прежние словари (_from_feature / _to_feature). Старый bridges_<код>.json
# переводится один раз сам, файл -> bridges_<код>.json.bak.
CATALOG_PREFIX = "bridges_"
CATALOG_EXT = ".geojson"
CATALOG_FILE = "bridges_ua.geojson"   # страна по умолчанию: сюда -- новые записи (имена мостов с «Перейменувати»)
_OSM_STRUCT = {"cable_stayed": "cable-stayed", "arch": "arch", "suspension": "suspension", "truss": "truss",
               "beam": "beam"}
_PROPS = (("name", "name"), ("type", "bridge:structure"), ("width_m", "width"), ("source", "source"),
          ("spans", "ma:spans"), ("spans_from", "ma:spans_from"), ("pylon_at", "ma:pylon_at"),
          ("height_m", "ma:pylon_height"), ("pylon_form", "ma:pylon_form"), ("cables", "ma:cables"),
          ("cable_n", "ma:cable_n"), ("main_span_m", "ma:main_span"), ("clearance_m", "ma:clearance"),
          ("rise_m", "ma:rise"), ("radius_m", "ma:radius"), ("min_piece_m", "ma:min_piece"), ("together", "ma:together"),
          ("bridge_id", "ma:bridge_id"))


def _to_feature(e: dict) -> dict:
    """Запись справочника (внутренний словарь) -> Feature GeoJSON."""
    props, known = {}, {k for k, _p in _PROPS} | {"lat", "lon"}
    for k, p in _PROPS:
        if k in e:
            v = e[k]
            if k == "type":
                v = _OSM_STRUCT.get(v, v)
            props[p] = v
    for k, v in e.items():                                           # незнакомые поля -- не терять
        if k not in known:
            props[k if k.startswith("ma:") else "ma:" + k] = v
    geom = {"type": "Point", "coordinates": [e["lon"], e["lat"]]} if "lat" in e and "lon" in e else None
    return {"type": "Feature", "geometry": geom, "properties": props}


def _from_feature(f: dict) -> Optional[dict]:
    """Feature GeoJSON -> внутренний словарь (прежние имена полей)."""
    if not isinstance(f, dict):
        return None
    props = dict(f.get("properties") or {})
    back = {p: k for k, p in _PROPS}
    rev = {v: k for k, v in _OSM_STRUCT.items()}
    e = {}
    for p, v in props.items():
        k = back.get(p) or (p[3:] if p.startswith("ma:") else p)
        if k == "type":
            v = rev.get(v, v)
        e[k] = v
    g = f.get("geometry")
    if isinstance(g, dict) and g.get("type") == "Point" and len(g.get("coordinates") or []) >= 2:
        e["lon"], e["lat"] = float(g["coordinates"][0]), float(g["coordinates"][1])
    return e


CATALOG_AUTHOR = "(c) Serhii Horbachevskyi, s.gorbi@gmail.com"


def _geojson_text(desc: str, rows: List[dict], author: str = CATALOG_AUTHOR) -> str:
    """Файл справочника: по Feature на строку (правки видно в сравнении версий)."""
    import json
    return ('{\n "type": "FeatureCollection",\n "author": ' + json.dumps(author or CATALOG_AUTHOR, ensure_ascii=False)
            + ',\n "description": ' + json.dumps(desc, ensure_ascii=False)
            + ',\n "features": [\n' + ",\n".join("  " + json.dumps(_to_feature(e), ensure_ascii=False) for e in rows)
            + "\n ]\n}\n")


def _convert_legacy(d: str) -> List[str]:
    """bridges_<код>.json без bridges_<код>.geojson -> перевести, старый -> .json.bak. -> строки для журнала."""
    import json
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in sorted(names):
        if not (n.startswith(CATALOG_PREFIX) and n.endswith(".json")):
            continue
        src, dst = os.path.join(d, n), os.path.join(d, n[:-5] + CATALOG_EXT)
        if os.path.isfile(dst):
            continue
        try:
            with open(src, encoding="utf-8") as fh:
                data = json.load(fh)
            rows = data.get("bridges", []) if isinstance(data, dict) else data
            rows = [e for e in rows if isinstance(e, dict) and e.get("name")]
            desc = data.get("description", "") if isinstance(data, dict) else ""
            with open(dst + ".part", "w", encoding="utf-8") as fh:
                fh.write(_geojson_text(desc, rows))
            os.replace(dst + ".part", dst)
            os.replace(src, src + ".bak")
            out.append(f"[мости] {n} -> {os.path.basename(dst)} (GeoJSON, записів {len(rows)}); старий -> {n}.bak")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            out.append(f"[мости] {n} не переведено в GeoJSON ({type(exc).__name__}: {exc}) -- читаю як є")
    return out
CATALOG_OLD = "bridges.json"       # прежнее имя в geodata (до 09.12.2026) -- переименовывается один раз
CATALOG_WARN: List[str] = []       # предупреждения последней загрузки (дубли имён между файлами) -- в журнал
_FILE_OF: dict = {}                # имя записи -> файл, откуда она (правка пишется туда же)


def catalog_path() -> str:
    """Файл страны по умолчанию (новые записи)."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), CATALOG_FILE)


def _catalog_files() -> List[str]:
    """Все файлы справочника, страна по умолчанию -- первой. Старый geodata/bridges.json -> bridges_ua.json (один раз)."""
    d = os.path.dirname(os.path.abspath(__file__))
    old, new = os.path.join(d, CATALOG_OLD), os.path.join(d, "bridges_ua.json")   # дальше -- в GeoJSON (ниже)
    if os.path.isfile(old) and not os.path.isfile(new) and not os.path.isfile(catalog_path()):
        try:
            os.replace(old, new)
            print(f"[мости] {CATALOG_OLD} -> {CATALOG_FILE}")
        except OSError as exc:
            print(f"[мости] {CATALOG_OLD} не перейменовано ({exc}) -- читаю як є")
            return [old]
    for msg in _convert_legacy(d):
        print(msg)
    try:
        ls = os.listdir(d)
    except OSError:
        ls = []
    gj = {n[:-len(CATALOG_EXT)] for n in ls if n.startswith(CATALOG_PREFIX) and n.endswith(CATALOG_EXT)}
    names = sorted(n for n in ls if n.startswith(CATALOG_PREFIX)
                   and (n.endswith(CATALOG_EXT) or (n.endswith(".json") and n[:-5] not in gj)))   # не переведённый -- как есть
    names.sort(key=lambda n: n != CATALOG_FILE)
    return [os.path.join(d, n) for n in names]


def _read_catalog(path: Optional[str] = None) -> List[dict]:
    try:
        with open(path or catalog_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return []
    if isinstance(d, dict) and d.get("type") == "FeatureCollection":
        rows = [e for e in (_from_feature(f) for f in d.get("features") or []) if e]
    else:
        rows = d.get("bridges", []) if isinstance(d, dict) else d
    rows = [e for e in rows if isinstance(e, dict) and e.get("name")]
    for e in rows:
        _FILE_OF[e["name"]] = os.path.abspath(path or catalog_path())
    return rows


def _read_all(files=None) -> List[dict]:
    """Все файлы стран -> один список. Имя уже было в другом файле -- дубль: не берётся, строка в CATALOG_WARN."""
    out, seen, warn = [], {}, []
    for p in (_catalog_files() if files is None else files):
        for e in _read_catalog(p):
            if e["name"] in seen and seen[e["name"]] != p:
                warn.append(f"[мости] дубль: «{e['name']}» ({os.path.basename(p)}) -- узято з {os.path.basename(seen[e['name']])}")
                _FILE_OF[e["name"]] = os.path.abspath(seen[e["name"]])
                continue
            seen[e["name"]] = p
            out.append(e)
    CATALOG_WARN[:] = warn
    for w in warn:
        print(w)
    return out


def _write_catalog(rows: List[dict]) -> str:
    """Записи -> их файлы (по _FILE_OF; новые -- в файл страны по умолчанию). -> путь последнего записанного файла
    (для новой записи -- файла по умолчанию)."""
    groups = {}
    for e in rows:
        groups.setdefault(_FILE_OF.get(e.get("name"), os.path.abspath(catalog_path())), []).append(e)
    order = list(dict.fromkeys(_FILE_OF.get(e.get("name"), os.path.abspath(catalog_path())) for e in CATALOG))
    order += [p for p in groups if p not in order]
    last = None
    for path, part in groups.items():
        old = [e for e in CATALOG if _FILE_OF.get(e.get("name")) == path]
        if part == old and os.path.isfile(path):                    # файл не изменился -- не трогать
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                hd = json.load(fh)
            desc, author = hd.get("description", ""), hd.get("author", CATALOG_AUTHOR)
        except (OSError, ValueError, AttributeError):
            desc, author = "", CATALOG_AUTHOR
        txt = _geojson_text(desc, part, author)                            # всегда GeoJSON (старые файлы переведены при чтении)
        tmp = path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(txt)
        os.replace(tmp, path)
        last = path
    CATALOG[:] = _read_all([p for p in order if os.path.isfile(p)])
    return last or os.path.abspath(catalog_path())


CATALOG: List[dict] = _read_all()


PIER_MIN_UNDER_M = 4.0             # под настилом меньше -- опор не рисуем (путепровод над дорогой -- на устоях)
DECK_LAYER_M = 5.0                 # мост над мостом (layer) -- выше на столько за уровень
CABLE_R_M = 0.25                   # радиусы «балок» конструкции (для призм камеры и для удара)
HANGER_R_M = 0.15
ARCH_R_M = 1.4
PYLON_R_M = 3.0
PIER_R_M = 1.6
FOOT_PIER_R_M = 0.7               # пешеходный переход: тонкие стойки и тонкий настил
FOOT_DECK_TH_M = 1.0


def load_catalog(folder: Optional[str] = None) -> List[dict]:
    """Справочник мостов (geodata/bridges_*.json); folder -- прочитать файлы bridges_*.json из этой папки (проверки)."""
    if folder:
        names = sorted((n for n in os.listdir(folder) if n.startswith(CATALOG_PREFIX)
                        and (n.endswith(CATALOG_EXT) or n.endswith(".json"))),
                       key=lambda n: (n != CATALOG_FILE, n)) if os.path.isdir(folder) else []
        rows = [e for n in names for e in _read_catalog(os.path.join(folder, n))]
    else:
        rows = CATALOG
    return [dict(e) for e in rows if "lat" in e and "lon" in e]


def _personal_dirs():
    import sys
    return [d for d in dict.fromkeys([os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else None,
                                      os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.getcwd()]) if d]


def migrate_personal() -> Optional[str]:
    """Один раз: bridges.json рядом с программой -> справочник. Запись с тем же name получает поля из файла (как раньше
    при чтении: файл главнее), источник дописывается; совпадает целиком -- не трогается; новая (в т.ч. имя моста по
    bridge_id) -- добавляется. Потом файл -> bridges.json.merged.bak. -> строка для журнала или None."""
    src = next((os.path.join(d, "bridges.json") for d in _personal_dirs()
                if os.path.isfile(os.path.join(d, "bridges.json"))
                and os.path.abspath(os.path.join(d, "bridges.json")) != os.path.abspath(catalog_path())), None)
    if src is None:
        return None
    try:
        with open(src, encoding="utf-8") as fh:
            data = [e for e in json.load(fh) if isinstance(e, dict) and e.get("name")]
    except (OSError, ValueError, TypeError) as exc:
        return f"[мости] bridges.json не прочитано ({type(exc).__name__}: {exc}) -- не перенесено"
    rows = [dict(e) for e in CATALOG]
    by = {e["name"]: e for e in rows}
    day = time.strftime("%Y-%m-%d")
    same = upd = add = 0
    for e in data:
        h = by.get(e["name"])
        if h is not None and all(h.get(k) == v for k, v in e.items() if k != "source"):
            same += 1
            continue
        if h is not None:
            src_old = h.get("source", "")
            h.update(e)
            h["source"] = (src_old + "; " if src_old else "") + f"правка з bridges.json ({day})" + (f": {e['source']}" if e.get("source") else "")
            upd += 1
        else:
            e = dict(e)
            e["source"] = (e.get("source", "") + "; " if e.get("source") else "") + f"перенесено з bridges.json ({day})"
            rows.append(e)
            by[e["name"]] = e
            add += 1
    if upd or add:
        _write_catalog(rows)
    os.replace(src, src + ".merged.bak")
    return f"[мости] bridges.json перенесено в довідник: оновлено {upd}, нових {add}, вже були {same}; файл -> bridges.json.merged.bak"


def _pier_step(L: float) -> float:
    if L <= 40.0:
        return 0.0
    if L <= 300.0:
        return 33.0
    if L <= 1500.0:
        return 55.0
    return 63.0


def _cum(np, lat, lon):
    kx = 111320.0 * math.cos(math.radians(float(np.mean(lat))))
    return np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(lon) * kx, np.diff(lat) * 110540.0))]), kx


def _project(np, lat, lon, alat, alon, as_):
    """s по оси (alat, alon, as_) для точек (lat, lon): ближайшая точка оси (ось сэмплирована часто -- 10 м)."""
    kx = 111320.0 * math.cos(math.radians(float(np.mean(alat))))
    d = np.hypot((lat[:, None] - alat[None, :]) * 110540.0, (lon[:, None] - alon[None, :]) * kx)
    k = np.argmin(d, axis=1)
    if len(as_) < 2:
        return as_[k], d.min(axis=1)
    ax_, ay_ = alon * kx, alat * 110540.0                            # уточнение: проекция на соседние отрезки оси
    px_, py_ = lon * kx, lat * 110540.0
    best_s, best_d = as_[k].astype(float), d[np.arange(len(k)), k]
    for k0 in (np.clip(k - 1, 0, len(as_) - 2), np.clip(k, 0, len(as_) - 2)):
        x0, y0, x1, y1 = ax_[k0], ay_[k0], ax_[k0 + 1], ay_[k0 + 1]
        dx, dy = x1 - x0, y1 - y0
        L2 = np.maximum(dx * dx + dy * dy, 1e-9)
        t = np.clip(((px_ - x0) * dx + (py_ - y0) * dy) / L2, 0.0, 1.0)
        dd = np.hypot(px_ - (x0 + t * dx), py_ - (y0 + t * dy))
        sv = as_[k0] + t * (as_[k0 + 1] - as_[k0])
        better = dd < best_d
        best_s, best_d = np.where(better, sv, best_s), np.where(better, dd, best_d)
    return best_s, best_d


def build_models(np, bridges: Sequence[tuple], ground_fn, catalog: Optional[List[dict]] = None, named=(), hints=()):
    """Мосты [(вид, ширина, точки, уровень, id)] -> (куски, конструкции). Кусок: dict(id, kind, width, lat, lon, s, deck, g,
    piers [s]); конструкция: dict(name, type, lat, lon, s, deck, g, width, supports [s], main (s0, s1), параметры)."""
    from obstacles import bridge_deck
    catalog = load_catalog() if catalog is None else catalog
    pieces = []
    for kind, width, pts, layer, bid in bridges:
        if len(pts) < 2:
            continue
        lat, lon, deck, g = bridge_deck(pts, ground_fn)
        s, _kx = _cum(np, lat, lon)
        if kind == "foot" and float(s[-1]) <= FOOT_OVERPASS_MAX_M:   # переход над трассой: настил ровный, над дорогой
            deck = np.full_like(np.asarray(g, float), float(np.median(g)) + FOOT_DECK_M)
        pieces.append({"id": str(bid), "kind": str(kind), "width": float(width), "lat": lat, "lon": lon, "s": s,
                       "deck": np.asarray(deck, float), "g": np.asarray(g, float), "piers": None, "layer": int(layer)})
    groups = group_pieces(np, pieces)                                # куски одного моста -> одна сущность «мост»
    for grp in groups:                                               # настил -- ровной линией по всему мосту, не по рельефу
        smooth_deck(np, [pieces[k] for k in grp])
    ground_free_ends(np, pieces, groups)                             # съезды развязок: свободный конец -- на землю
    for p in pieces:
        if p["layer"] > 1:
            p["deck"] = p["deck"] + DECK_LAYER_M * (p["layer"] - 1)
    for grp in groups:
        bid = "b" + min((pieces[k]["id"] for k in grp), key=lambda x: (len(x), x))
        for k in grp:
            pieces[k]["bridge"] = bid
            pieces[k]["bname"] = ""
    if named:                                                        # имена из данных (мостовые части дорог и путей)
        assign_names(np, pieces, groups, named)
    if hints:                                                        # тип конструкции (и имя) из OSM
        assign_types(np, pieces, groups, hints)
    structures = []
    for e in catalog:
        if e.get("bridge_id"):                                       # запись к мосту по его id (из списка мостов на «Карте»)
            mine = [p for p in pieces if p.get("bridge") == str(e["bridge_id"])]
        else:
            clat, clon = float(e["lat"]), float(e["lon"])
            kx = 111320.0 * math.cos(math.radians(clat))
            R = float(e.get("radius_m", 600.0))
            mine = [p for p in pieces if p["s"][-1] >= float(e.get("min_piece_m", 100.0))
                    and float(np.min(np.hypot((p["lat"] - clat) * 110540.0, (p["lon"] - clon) * kx))) <= R]
        if not mine:
            continue
        for p in mine:
            for q in pieces:                                         # имя -- всему мосту
                if q.get("bridge") == p.get("bridge"):
                    q["bname"] = str(e.get("name", ""))
        if not e.get("type"):                                        # запись без конструкции -- только имя
            continue
        grps = ([[p] for p in mine] if e.get("type") in ("arch", "truss") and not e.get("together")   # арка/ферма -- над
                else [mine])                                         # каждым мостом своя; together -- одна на всю ширину
        #                                                              (Подольский: две арки по краям, полотна -- между ними)
        for grp in grps:
            st = _structure(np, e, grp, ground_fn)
            ax = max(grp, key=lambda p: p["s"][-1])
            st["bridge"], st["pieces"] = ax.get("bridge", ""), [p["id"] for p in grp]
            structures.append(st)
    done = {st.get("bridge") for st in structures}
    for grp in groups:                                               # тип из OSM, справочника нет -- конструкция по геометрии
        ps = [pieces[k] for k in grp]
        t = ps[0].get("btype", "beam")
        if ps[0].get("bridge") in done or t in ("beam", "deck_arch"):
            continue
        if t == "floating":                                          # наплавной: настил на воде, без опор
            for p in ps:
                p["deck"] = p["g"] + 1.0
                p["piers"] = []
            continue
        ax = max(ps, key=lambda p: p["s"][-1])
        if ax["s"][-1] < AUTO_MIN_M:
            continue
        e = auto_entry(np, ax, t, ps[0].get("bname", ""))
        mine = [p for p in ps if p["s"][-1] >= 0.3 * ax["s"][-1]]
        grps = [[p] for p in mine] if t in ("arch", "truss") else [mine]
        for g_ in grps:
            st = _structure(np, e, g_, ground_fn)
            st["bridge"], st["pieces"], st["auto"] = ax.get("bridge", ""), [p["id"] for p in g_], True
            structures.append(st)
    for grp in groups:                                               # остальные -- опоры с шагом, у параллельных -- общими рядами
        _shared_piers(np, [pieces[k] for k in grp])
    return pieces, structures


# ------------------------------------------------------------------------------------------------- тип моста из OSM
AUTO_MIN_M = 60.0                 # короче -- конструкцию не рисуем (балка): ферма/арка на 20 м -- шум данных
HINT_NEAR_M = 25.0                # линия OSM -- к куску, если четверти куска не дальше (OSM не сдвинут под снимок)
OSM_STRUCTURE = {"beam": "beam", "girder": "beam", "humpback": "beam", "box_girder": "beam",
                 "truss": "truss", "cantilever": "truss",
                 # «arch» в OSM -- просто арочный мост, чаще всего арка ПОД настилом (бетонный путепровод): сверху её не
                 # видно, рисуется обычным мостом на опорах. Арка НАД дорогой -- «tied_arch» (и записи справочника)
                 "arch": "deck_arch", "tied_arch": "arch",
                 "cable-stayed": "cable_stayed", "cable_stayed": "cable_stayed",
                 "suspension": "suspension", "simple-suspension": "suspension", "floating": "floating"}


def osm_structure_query(s, w, n, e) -> str:
    """Запрос Overpass: пути с типом моста и контуры мостов (man_made=bridge -- у них часто имя и тип)."""
    bb = f"({s:.5f},{w:.5f},{n:.5f},{e:.5f})"
    return (f'[out:json][timeout:60];(way["bridge:structure"]{bb};way["man_made"="bridge"]{bb};'
            f'way["bridge"="floating"]{bb};);out tags geom;')


def structure_hints(elements) -> List[dict]:
    """Элементы Overpass -> подсказки: {"type", "name", "lat", "lon", "area"}. Без типа и без имени -- пропуск."""
    out = []
    for el in elements:
        if el.get("type") != "way":
            continue
        tags = el.get("tags") or {}
        geo = [(g["lat"], g["lon"]) for g in el.get("geometry") or [] if "lat" in g]
        if len(geo) < 2:
            continue
        t = OSM_STRUCTURE.get(str(tags.get("bridge:structure", "")).lower())
        if tags.get("bridge") == "floating":
            t = "floating"
        name = tags.get("bridge:name") or (tags.get("name") if tags.get("man_made") == "bridge" else "") or ""
        if not t and not name:
            continue
        out.append({"type": t or "", "name": name, "lat": [q[0] for q in geo], "lon": [q[1] for q in geo],
                    "area": tags.get("man_made") == "bridge" and geo[0] == geo[-1]})
    return out


def _in_poly(x, y, poly_x, poly_y) -> bool:
    inside = False
    n = len(poly_x)
    for i in range(n):
        x0, y0, x1, y1 = poly_x[i - 1], poly_y[i - 1], poly_x[i], poly_y[i]
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / ((y1 - y0) or 1e-12):
            inside = not inside
    return inside


def assign_types(np, pieces, groups, hints):
    """Тип (и имя, если его ещё нет) мосту из подсказок OSM: линия рядом с куском или контур, в котором середина куска.
    Тип моста -- самый частый по длине среди его кусков; «балочный» -- если подсказок нет."""
    hs = []
    for h in hints:
        la, lo = np.asarray(h["lat"], float), np.asarray(h["lon"], float)
        s_, _kx = _cum(np, la, lo)
        hs.append((h, la, lo, s_, (la.min() - 0.0004, lo.min() - 0.0006, la.max() + 0.0004, lo.max() + 0.0006)))
    for grp in groups:
        tscore, nscore = {}, {}
        for k in grp:
            p = pieces[k]
            n_ = len(p["lat"])
            idx = sorted({n_ // 4, n_ // 2, (3 * n_) // 4})
            qla, qlo = p["lat"][idx], p["lon"][idx]
            for h, la, lo, s_, bb in hs:
                if qla.max() < bb[0] or qla.min() > bb[2] or qlo.max() < bb[1] or qlo.min() > bb[3]:
                    continue
                if h["area"]:
                    hit = _in_poly(float(p["lon"][n_ // 2]), float(p["lat"][n_ // 2]), h["lon"], h["lat"])
                else:
                    hit = float(_project(np, qla, qlo, la, lo, s_)[1].max()) <= HINT_NEAR_M
                if not hit:
                    continue
                w = float(p["s"][-1])
                if h["type"]:
                    tscore[h["type"]] = tscore.get(h["type"], 0.0) + w
                if h["name"]:
                    nscore[h["name"]] = nscore.get(h["name"], 0.0) + w
        t = max(tscore.items(), key=lambda kv: kv[1])[0] if tscore else "beam"
        nm = max(nscore.items(), key=lambda kv: kv[1])[0] if nscore else ""
        for k in grp:
            pieces[k]["btype"] = t
            if nm and not pieces[k].get("bname"):
                pieces[k]["bname"] = nm


def auto_entry(np, ax, t, name) -> dict:
    """Запись «как в справочнике» для моста с типом из OSM, без справочника: главный пролёт -- над самым глубоким местом
    (наибольший просвет настила над землёй/водой), размеры -- по типовым пропорциям (ОЦЕНКА, не обмер)."""
    L = float(ax["s"][-1])
    clr = ax["deck"] - ax["g"]
    deep = clr >= 0.7 * float(clr.max())                             # самое глубокое место -- середина его самого длинного куска
    best, cur, k0 = (0, 0), None, 0
    for k, v in enumerate(list(deep) + [False]):
        if v and cur is None:
            cur = k
        elif not v and cur is not None:
            if k - cur > best[1] - best[0]:
                best = (cur, k)
            cur = None
    sm = 0.5 * (float(ax["s"][best[0]]) + float(ax["s"][max(best[1] - 1, best[0])])) if best[1] > best[0] else L / 2
    k0 = int(np.argmin(np.abs(ax["s"] - sm)))
    e = {"name": name or "", "type": t, "lat": float(ax["lat"][k0]), "lon": float(ax["lon"][k0]), "auto": True}
    if t == "arch":
        e["main_span_m"] = min(0.7 * L, 260.0)
        e["rise_m"] = 0.18 * e["main_span_m"]
    elif t == "truss":                                               # ферма -- над руслом (самое глубокое место), на своих опорах
        run = float(ax["s"][max(best[1] - 1, best[0])] - ax["s"][best[0]]) if best[1] > best[0] else L
        e["main_span_m"] = float(np.clip(1.15 * run, min(60.0, 0.96 * L), 0.96 * L))
        e["rise_m"] = float(np.clip(0.12 * (_pier_step(L) or 60.0), 8.0, 16.0))
    elif t == "cable_stayed":
        e["main_span_m"] = min(0.45 * L, 320.0)
        e["cables"], e["cable_n"] = "fan", 9
    elif t == "suspension":
        e["main_span_m"] = min(0.6 * L, 600.0)
    return e


NAME_NEAR_M = 15.0                # имя линии данных -- куску, если середина и четверти куска не дальше этого от неё
BRIDGE_WORDS = ("міст", "мост", "bridge", "шляхопровід", "путепровод", "естакада", "эстакада")


def assign_names(np, pieces, groups, named):
    """Имена мостов из данных: named = [(имя, [(lat, lon)])]. Куску -- имя ближайшей линии (по середине и четвертям),
    мосту -- самое частое по длине; имя со словом «міст»/«мост»/«bridge» -- важнее имени улицы."""
    lines = []
    for name, pts in named:
        if len(pts) < 2:
            continue
        la, lo = np.array([q[0] for q in pts], float), np.array([q[1] for q in pts], float)
        s_, _kx = _cum(np, la, lo)
        lines.append((name, la, lo, s_, (la.min() - 0.0005, lo.min() - 0.0008, la.max() + 0.0005, lo.max() + 0.0008)))
    if not lines:
        return
    for grp in groups:
        score = {}
        for k in grp:
            p = pieces[k]
            n_ = len(p["lat"])
            idx = sorted({n_ // 4, n_ // 2, (3 * n_) // 4})
            qla, qlo = p["lat"][idx], p["lon"][idx]
            best = None
            for name, la, lo, s_, bb in lines:
                if qla.max() < bb[0] or qla.min() > bb[2] or qlo.max() < bb[1] or qlo.min() > bb[3]:
                    continue
                _sv, d = _project(np, qla, qlo, la, lo, s_)
                dm = float(d.max())
                if dm <= NAME_NEAR_M and (best is None or dm < best[1]):
                    best = (name, dm)
            if best:
                w = float(p["s"][-1]) * (3.0 if any(x in best[0].lower() for x in BRIDGE_WORDS) else 1.0)
                score[best[0]] = score.get(best[0], 0.0) + w
        if score:
            nm = max(score.items(), key=lambda kv: kv[1])[0]
            for k in grp:
                pieces[k]["bname"] = nm


FREE_END_M = 4.0         # конец куска ближе этого к точке другого моста -- он к нему примыкает (не свободный);
                         # к куску того же моста -- ближе CHAIN_GAP_M (в данных мост бывает кусками с разрывом)
FREE_END_LIFT_M = 1.0    # свободный конец выше земли больше этого -- съезд «висел бы»: опускаем к земле


JOIN_DZ_M = 2.5                   # стык кусков -- настилы на одной высоте (иначе это пересечение уровней)


def ground_free_ends(np, pieces, groups=None):
    """Свободный конец куска (к нему не примыкает ни один другой мост) -- на земле. Настил всего моста -- одна дуга вдоль
    его главной оси (smooth_deck), а у развязки съезды уходят в стороны: их концы ложатся на середину дуги и висели на
    высоте путепровода (Шулявка, Нивки). Теперь такой съезд плавно сходит к земле у своего свободного конца; конец,
    которым он примыкает к путепроводу, остаётся на его высоте. У прямых мостов концы и так на земле -- без изменений."""
    if len(pieces) < 2:
        return
    gid = {}
    for n_, grp in enumerate(groups or []):
        for k_ in grp:
            gid[k_] = n_
    pts = []
    for k, p in enumerate(pieces):
        if is_overpass(p):
            continue
        pts.append((k, np.asarray(p["lat"], float), np.asarray(p["lon"], float), np.asarray(p["deck"], float).copy()))

    def end_dir(qla, qlo, n, kx):
        """Куда идёт кусок ОТ своего конца n (внутрь куска): единичный вектор (восток, север) или None."""
        m = len(qla)
        if m < 2 or n not in (0, m - 1):
            return None
        a, b = (0, 1) if n == 0 else (m - 1, m - 2)
        for b_ in ([b] + list(range(b + 1, m)) if n == 0 else [b] + list(range(b - 1, -1, -1))):
            vx, vy = (float(qlo[b_]) - float(qlo[a])) * kx, (float(qla[b_]) - float(qla[a])) * 110540.0
            vl = math.hypot(vx, vy)
            if vl > 0.5:
                return vx / vl, vy / vl
        return None

    # 1) какие концы свободны -- по ИСХОДНЫМ настилам всех кусков (раньше решение принималось по ходу, когда соседи
    #    уже были опущены, и итог зависел от порядка кусков)
    frees = {}
    for k, p in enumerate(pieces):
        if is_overpass(p) or len(p["lat"]) < 2:
            continue
        kx = 111320.0 * math.cos(math.radians(float(p["lat"][0])))
        free = []
        for e in (0, -1):
            la, lo = float(p["lat"][e]), float(p["lon"][e])
            own = end_dir(p["lat"], p["lon"], 0 if e == 0 else len(p["lat"]) - 1, kx)
            ux, uy = (-own[0], -own[1]) if own else (0.0, 0.0)       # наружу от куска
            near = False
            z_end = float(np.asarray(p["deck"], float)[e])
            for j, qla, qlo, qdk in pts:
                if j == k:
                    continue
                d = np.hypot((qla - la) * 110540.0, (qlo - lo) * kx)
                n = int(np.argmin(d))
                if float(d[n]) > CHAIN_GAP_M:
                    continue
                vx, vy = (float(qlo[n]) - lo) * kx, (float(qla[n]) - la) * 110540.0
                along = vx * ux + vy * uy
                lateral = abs(vx * uy - vy * ux)
                qd = end_dir(qla, qlo, n, kx)
                if own and qd is not None and abs(qd[0] * ux + qd[1] * uy) > 0.85 and lateral > 1.5 and abs(along) < lateral:
                    continue                                         # соседний ПАРАЛЛЕЛЬНЫЙ кусок рядом (путь многопутного
                    #                                                  моста, второе полотно): не стык и не продолжение
                if float(d[n]) <= FREE_END_M and abs(float(qdk[n]) - z_end) <= JOIN_DZ_M:
                    near = True                                      # другой кусок вплотную и на той же высоте -- примыкает
                    break                                            # (кусок ниже или выше -- пересечение, а не стык)
                if own and k in gid and gid.get(j) == gid[k] and qd is not None:
                    # тот же мост с разрывом -- продолжение, только если он ЗА концом по оси и УХОДИТ дальше:
                    # соседнее полотно сбоку (Южный, Подольский мост, Кольцевая, съезд у Нивок) -- не продолжение
                    dz = abs(float(qdk[n]) - z_end)
                    if (along > 0.0 and lateral <= max(6.0, 0.35 * along) and qd[0] * ux + qd[1] * uy > 0.8
                            and dz <= JOIN_DZ_M + 0.08 * float(d[n])):
                        near = True
                        break
            free.append(not near)
        frees[k] = free
    # 2) свободные поднятые концы -- на землю
    for k, free in frees.items():
        p = pieces[k]
        deck, g, s = np.asarray(p["deck"], float), np.asarray(p["g"], float), np.asarray(p["s"], float)
        L = float(s[-1]) or 1.0
        lift0, lift1 = (float(deck[0] - g[0]) if free[0] else 0.0), (float(deck[-1] - g[-1]) if free[1] else 0.0)
        if lift0 <= FREE_END_LIFT_M:
            lift0 = 0.0
        if lift1 <= FREE_END_LIFT_M:
            lift1 = 0.0
        if not (lift0 or lift1):
            continue
        t = s / L
        if lift0 and lift1:                                          # оба конца свободны и подняты: дуга над землёй
            w0, w1 = 1.0 - t, t                                      # (концы -- на землю, середина -- как была)
            p["deck"] = deck - lift0 * w0 ** 2 - lift1 * w1 ** 2
        elif lift0:
            p["deck"] = deck - lift0 * (1.0 - t) ** 2                # плавно: у свободного конца круче, к стыку -- полого
        else:
            p["deck"] = deck - lift1 * t ** 2
        p["deck"] = np.maximum(p["deck"], g + 0.3)                   # не под землю


LONG_END_WIN_M = 30.0              # окно «земля у конца моста»
LONG_RAMP_MIN_M = 150.0            # длинный мост (длиннее двух подъёмов): подъём у берега -- не короче этого
LONG_RAMP_PER_M = 25.0             # и ~4 % (25 м пути на метр просвета)
LONG_CLEAR_M = 12.0                # просвет длинного моста вне главного пролёта (главный -- из справочника: clearance_m)


def smooth_deck(np, grp):
    """Настил моста -- как стол аэродрома: никаких волн по рельефу. Раньше у каждого куска был свой профиль, и он шёл
    за землёй под ним (кочки SRTM, острова, насыпи), а стык кусков посреди реки садился на воду. Теперь на весь мост
    (все его полотна и продолжения) -- одна гладкая линия: прямая между настоящими концами моста и, если нужен просвет
    над рекой/дорогой, одна плавная дуга (парабола) поверх неё. Пешеходные переходы -- ровные (свой расчёт)."""
    ps = [p for p in grp if not is_overpass(p)]
    if not ps:
        return False
    from geodata.osm_obstacles import BRIDGE_MAX_ABOVE_M, BRIDGE_OVERPASS_CLEAR_M, BRIDGE_VALLEY_M
    la = np.concatenate([p["lat"] for p in ps])
    lo = np.concatenate([p["lon"] for p in ps])
    g = np.concatenate([p["g"] for p in ps])
    kx = 111320.0 * math.cos(math.radians(float(la.mean())))
    ex, ny = (lo - lo.mean()) * kx, (la - la.mean()) * 110540.0
    if len(la) > 2:
        w_, v_ = np.linalg.eigh(np.cov(np.stack([ex, ny])))
        u = v_[:, int(np.argmax(w_))]
    else:
        u = np.array([1.0, 0.0])
    along = ex * u[0] + ny * u[1]
    a0, a1 = float(along.min()), float(along.max())
    L = a1 - a0
    if L < 5.0:
        return False
    # берег -- земля у самого конца. Окно было 2 % длины: у моста 18 км (Крымский) это 360 м, в окно попадала вода, и
    # настил начинался «на воде» (0.1 м при насыпи 8.5 м). Не больше LONG_END_WIN_M.
    end = lambda a: float(np.median(g[np.abs(along - a) <= max(8.0, min(0.02 * L, LONG_END_WIN_M))]))
    h0, h1 = end(a0), end(a1)
    t = (along - a0) / L
    lin = h0 + (h1 - h0) * t
    dep = float(np.max(lin - g))
    clear = BRIDGE_OVERPASS_CLEAR_M if dep < BRIDGE_VALLEY_M else min(40.0, 5.0 + 0.02 * L, dep + 15.0)
    R = max(LONG_RAMP_MIN_M, LONG_RAMP_PER_M * clear)                # длинный мост: набор высоты у берегов -- не дугой на
    if L > 2.0 * R:                                                  # километры (концы лежали на воде), а подъёмом ~4 %
        ramp = lambda x: np.clip(x, 0.0, 1.0) ** 2 * (3.0 - 2.0 * np.clip(x, 0.0, 1.0))
        shape = ramp(t * L / R) * ramp((1.0 - t) * L / R)            # 0 у концов, 1 на всей средней части
        mid = shape > 0.99
        need = g + min(clear, LONG_CLEAR_M)                          # эстакада над водой: ровный просвет, не горб на 20-40 м
    else:
        shape = 4.0 * t * (1.0 - t)                                  # дуга: 0 на концах, 1 посередине
        mid = (t > 0.1) & (t < 0.9)
        need = g + clear * np.sin(np.pi * t)                         # к берегам просвет сходит на нет
    A = float(np.max((need - lin)[mid] / shape[mid])) if mid.any() else 0.0
    A = min(max(A, 0.0), BRIDGE_MAX_ABOVE_M)
    k0 = 0
    for p in ps:                                                     # каждому полотну -- его точки той же линии
        n = len(p["lat"])
        p["deck"] = lin[k0:k0 + n] + A * shape[k0:k0 + n]
        k0 += n
    return L > 2.0 * R


def _own_piers(p):
    L = float(p["s"][-1])
    st = _pier_step(L)
    n = int(round(L / st)) if st else 0
    inner = [L * k / n for k in range(1, n)] if n >= 2 else []
    if is_overpass(p):                                               # переход: башни лестниц/лифтов по концам
        e = min(1.5, L / 4.0)
        return [e] + inner + [L - e]
    return inner


FOOT_DECK_M = 6.5                 # пешеходный переход: верх настила над дорогой (просвет ~5.5 м + настил)
FOOT_OVERPASS_MAX_M = 80.0        # длиннее -- не переход над трассой, а пешеходный мост (через реку, овраг, пути с подходами)


def is_overpass(p) -> bool:
    """Пешеходный переход над дорогой: ровный настил на FOOT_DECK_M над землёй, башни лестниц по концам. Длинный
    пешеходный мост так строить нельзя: ровный настил над медианой земли на сотнях метров висел в воздухе над низиной
    (Белая Церковь, у пр. Князя Володимира) -- он строится как обычный мост: концы на земле, дуга над пролётом."""
    if p.get("kind") != "foot":
        return False
    s_ = p.get("s")
    if s_ is not None and len(s_):
        L = float(s_[-1])
    else:
        la, lo = p["lat"], p["lon"]
        kx = 111320.0 * math.cos(math.radians(float(la[0])))
        L = float(sum(math.hypot((float(lo[k + 1]) - float(lo[k])) * kx, (float(la[k + 1]) - float(la[k])) * 110540.0)
                      for k in range(len(la) - 1)))
    return L <= FOOT_OVERPASS_MAX_M


def crosses_traffic(np, pts, lines, grid=None):
    """Пересекает ли ломаная pts [(lat, lon)] какую-нибудь из линий lines [[(lat, lon)]] (дороги, пути)? grid -- индекс
    из traffic_grid(lines) (быстрее на сотнях переходов)."""
    G = 0.005
    grid = traffic_grid(lines) if grid is None else grid
    segs = list(zip(pts, pts[1:]))
    cand = set()
    for a, b in segs:
        for i in range(int(min(a[0], b[0]) // G), int(max(a[0], b[0]) // G) + 1):
            for j in range(int(min(a[1], b[1]) // G), int(max(a[1], b[1]) // G) + 1):
                cand |= grid.get((i, j), set())

    def ccw(A, B, C):
        return (C[0] - A[0]) * (B[1] - A[1]) - (B[0] - A[0]) * (C[1] - A[1])
    for k in cand:
        ln = lines[k]
        for c, d in zip(ln, ln[1:]):
            for a, b in segs:
                if ccw(a, b, c) * ccw(a, b, d) < 0 and ccw(c, d, a) * ccw(c, d, b) < 0:
                    return True
    return False


def traffic_grid(lines):
    G = 0.005
    grid = {}
    for k, ln in enumerate(lines):
        for a, b in zip(ln, ln[1:]):
            for i in range(int(min(a[0], b[0]) // G), int(max(a[0], b[0]) // G) + 1):
                for j in range(int(min(a[1], b[1]) // G), int(max(a[1], b[1]) // G) + 1):
                    grid.setdefault((i, j), set()).add(k)
    return grid


def _shared_piers(np, grp):
    """Опоры кусков одного моста без справочника: у полотен, идущих рядом (дорога туда и обратно, метро), -- по рядам
    самого длинного полотна (как у настоящего моста: общий ростверк поперёк), у остальных (съезды, продолжения) -- свои."""
    free = [p for p in grp if p["piers"] is None]
    if not free:
        return
    ax = max(free, key=lambda p: p["s"][-1])
    ax["piers"] = _own_piers(ax)
    for p in free:
        if p is ax:
            continue
        ps, dist = _project(np, p["lat"], p["lon"], ax["lat"], ax["lon"], ax["s"])
        if float(np.median(dist)) > GROUP_ACROSS_M or len(ax["piers"]) == 0:
            p["piers"] = _own_piers(p)
            continue
        order = np.argsort(ps)
        lo_, hi_ = float(ps.min()), float(ps.max())
        p["piers"] = [float(np.interp(sv, ps[order], p["s"][order])) for sv in ax["piers"] if lo_ + 5.0 < sv < hi_ - 5.0]


GROUP_ACROSS_M = 45.0             # полотна одного моста: рядом поперёк (дорога в обе стороны, метро, колея)
CHAIN_GAP_M = 25.0                # и продолжения: конец к концу (длинный мост в данных -- несколькими кусками)


def _end_dir(np, p, end):
    k = (0, min(3, len(p["s"]) - 1)) if end == 0 else (max(len(p["s"]) - 4, 0), len(p["s"]) - 1)
    kx = 111320.0 * math.cos(math.radians(float(p["lat"][0])))
    ex, ny = (p["lon"][k[1]] - p["lon"][k[0]]) * kx, (p["lat"][k[1]] - p["lat"][k[0]]) * 110540.0
    n = math.hypot(ex, ny) or 1.0
    return ex / n, ny / n


def group_pieces(np, pieces) -> List[List[int]]:
    """Куски -> мосты (списки индексов). Один мост: параллельные полотна рядом (поперёк <= GROUP_ACROSS_M на большей
    части короткого) и продолжения (конец к концу <= CHAIN_GAP_M, по одной линии). Поиск соседей -- по сетке ~300 м."""
    n = len(pieces)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    G = 0.003
    grid = {}
    for i, p in enumerate(pieces):
        cells = {(int(a // G), int(b // G)) for a, b in zip(p["lat"][::5].tolist() + [float(p["lat"][-1])],
                                                            p["lon"][::5].tolist() + [float(p["lon"][-1])])}
        for c in cells:
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    grid.setdefault((c[0] + di, c[1] + dj), set()).add(i)
    pairs = set()
    for ids in grid.values():
        ids = sorted(ids)
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                pairs.add((ids[a], ids[b]))
    for i, j in pairs:
        if find(i) == find(j):
            continue
        a, b = (pieces[i], pieces[j]) if pieces[i]["s"][-1] >= pieces[j]["s"][-1] else (pieces[j], pieces[i])
        _ps, dist = _project(np, b["lat"], b["lon"], a["lat"], a["lon"], a["s"])
        same = float(np.mean(dist <= GROUP_ACROSS_M)) >= 0.5 and float(b["s"][-1]) >= 10.0
        if same:                                                     # рядом -- ещё и параллельно (не путепровод поперёк)
            ua, ub = _end_dir(np, a, 0), _end_dir(np, b, 0)
            kx = 111320.0 * math.cos(math.radians(float(a["lat"][0])))
            va = ((a["lon"][-1] - a["lon"][0]) * kx, (a["lat"][-1] - a["lat"][0]) * 110540.0)
            vb = ((b["lon"][-1] - b["lon"][0]) * kx, (b["lat"][-1] - b["lat"][0]) * 110540.0)
            na, nb_ = math.hypot(*va) or 1.0, math.hypot(*vb) or 1.0
            same = abs((va[0] * vb[0] + va[1] * vb[1]) / (na * nb_)) >= 0.9 or abs(ua[0] * ub[0] + ua[1] * ub[1]) >= 0.9
        if not same:                                                 # продолжение: конец к концу, по одной линии
            kx = 111320.0 * math.cos(math.radians(float(a["lat"][0])))
            for ea in (0, -1):
                for eb in (0, -1):
                    d = math.hypot((a["lat"][ea] - b["lat"][eb]) * 110540.0, (a["lon"][ea] - b["lon"][eb]) * kx)
                    if d <= CHAIN_GAP_M:
                        da, db = _end_dir(np, a, ea), _end_dir(np, b, eb)
                        if abs(da[0] * db[0] + da[1] * db[1]) >= 0.9:
                            same = True
        if same:
            parent[find(i)] = find(j)
    out = {}
    for i in range(n):
        out.setdefault(find(i), []).append(i)
    return list(out.values())


KIND_NAMES = {"rail": "колії", "road": "дорога", "foot": "пішохідний"}


def objects(np, pieces, structures) -> List[dict]:
    """Сущности «мост» из кусков с пометкой bridge (build_models): id, имя, тип, длина, ширина, полотна, центр, рамка."""
    by = {}
    for p in pieces:
        by.setdefault(p.get("bridge") or ("b" + p["id"]), []).append(p)
    sts = {}
    for st in structures:
        sts.setdefault(st.get("bridge", ""), []).append(st)
    out = []
    for bid, grp in by.items():
        la = np.concatenate([p["lat"] for p in grp])
        lo = np.concatenate([p["lon"] for p in grp])
        kx = 111320.0 * math.cos(math.radians(float(la.mean())))
        ex, ny = (lo - lo.mean()) * kx, (la - la.mean()) * 110540.0
        cov = np.cov(np.stack([ex, ny])) if len(la) > 2 else np.eye(2)
        w_, v_ = np.linalg.eigh(cov)
        u = v_[:, int(np.argmax(w_))]                                # главное направление моста
        along, across = ex * u[0] + ny * u[1], -ex * u[1] + ny * u[0]
        mine = sts.get(bid, [])
        wd = max(float(p["width"]) for p in grp)
        width = max([wd, float(across.max() - across.min()) + wd] + [float(s_.get("width", 0.0)) for s_ in mine])
        kinds = {}
        for p in grp:
            kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
        out.append({"id": bid, "name": grp[0].get("bname", "") or (mine[0].get("name", "") if mine else ""),
                    "type": mine[0].get("type", "beam") if mine else grp[0].get("btype", "beam"),
                    "length": round(float(along.max() - along.min()), 1), "width": round(width, 1),
                    "kinds": kinds, "pieces": [p["id"] for p in grp],
                    "deck_max": round(float(max(np.max(p["deck"]) for p in grp)), 1),
                    "lat": round(float(la.mean()), 7), "lon": round(float(lo.mean()), 7),
                    "bbox": [round(float(la.min()), 7), round(float(lo.min()), 7), round(float(la.max()), 7), round(float(lo.max()), 7)]})
    return out


def _raise_main(np, p, ps, main, clr):
    """Главный пролёт справочника: настил куска p (ps -- его точки на оси конструкции) поднят до воды + clearance_m."""
    water = float(np.min(p["g"]))
    span = main[1] - main[0]
    t = np.clip(1.0 - np.maximum(np.maximum(main[0] - ps, ps - main[1]), 0.0) / (1.5 * span), 0.0, 1.0)
    w = 0.5 - 0.5 * np.cos(np.pi * t)                             # 1 в главном пролёте, к краям перехода -- 0
    p["deck"] = np.maximum(p["deck"], p["deck"] * (1 - w) + (water + float(clr)) * w)


def _old_decks(np, pcs, sts):
    """Файл, посчитанный до DECK_RULE 2: настил ДЛИННЫХ мостов -- заново по новому правилу (из сохранённой земли под
    настилом), уровень (layer) и главный пролёт справочника -- поверх, как при расчёте. Короткие мосты не меняются."""
    grp = {}
    for p in pcs:
        if p.get("bridge"):
            grp.setdefault(p["bridge"], []).append(p)
    for bid, ps in grp.items():
        old = [p["deck"].copy() for p in ps]
        if not smooth_deck(np, ps):
            for p, d in zip(ps, old):                                 # не длинный -- как было (с развязками и уровнями)
                p["deck"] = d
            continue
        for p in ps:
            if int(p.get("layer", 1)) > 1:
                p["deck"] = p["deck"] + DECK_LAYER_M * (int(p["layer"]) - 1)
        byid = {p["id"]: p for p in ps}
        for st in sts:
            if st.get("bridge") != bid:
                continue
            mine = [byid[i] for i in st.get("pieces", []) if i in byid]
            decks = []
            for p in mine:
                pr, _d = _project(np, p["lat"], p["lon"], st["lat"], st["lon"], st["s"])
                if st.get("clearance_m"):
                    _raise_main(np, p, pr, st["main"], st["clearance_m"])
                decks.append((pr, p["deck"]))
            if decks:
                st["deck"] = np.max([np.interp(st["s"], *((d[0], d[1]) if d[0][0] <= d[0][-1] else (d[0][::-1], d[1][::-1])))
                                     for d in decks], axis=0)
    return pcs, sts


def _structure(np, e, mine, ground_fn):
    """Конструкция по записи справочника e над кусками mine: ось, опоры, главный пролёт, настил; куски получают опоры."""
    clat, clon = float(e["lat"]), float(e["lon"])
    ax = max(mine, key=lambda p: p["s"][-1])                     # ось конструкции -- самый длинный кусок
    alat, alon = ax["lat"].copy(), ax["lon"].copy()
    frm = e.get("spans_from", "west")
    flip = {"west": alon[0] > alon[-1], "east": alon[0] < alon[-1],
            "south": alat[0] > alat[-1], "north": alat[0] < alat[-1]}.get(frm, False)
    if flip:
        alat, alon = alat[::-1], alon[::-1]
    as_, _ = _cum(np, alat, alon)
    L = float(as_[-1])
    if e.get("spans"):
        sp = [float(x) for x in e["spans"]]
        sup = np.concatenate([[0.0], np.cumsum(sp)])
        sup *= L / sup[-1]                                       # данные и линия чуть расходятся по длине
        mi = int(np.argmax(sp))
        main = (float(sup[mi]), float(sup[mi + 1]))
    else:
        sc, _d = _project(np, np.array([clat]), np.array([clon]), alat, alon, as_)
        ms = float(e.get("main_span_m", min(200.0, 0.3 * L)))
        c = min(max(float(sc[0]), ms / 2.0), L - ms / 2.0)
        main = (c - ms / 2.0, c + ms / 2.0)
        st = _pier_step(L) or ms
        left = list(np.arange(main[0], 0.0, -st))[::-1]
        right = list(np.arange(main[1], L, st))
        if e.get("type") == "truss":                                 # ферма: опоры под ней -- с обычным шагом
            nn = max(1, int(round((main[1] - main[0]) / st)))
            left += [main[0] + (main[1] - main[0]) * q / nn for q in range(1, nn)]
        sup = np.array(sorted(set([0.0] + [float(x) for x in left + right] + [L])))
        if e.get("type") == "cable_stayed" and "pylon_at" not in e:   # пилон -- у ближнего к центру края главного пролёта
            edge = main[0] if abs(main[0] - L / 2) <= abs(main[1] - L / 2) else main[1]
            e = dict(e, pylon_at=int(np.argmin(np.abs(sup - edge))))
    # настил кусков: просвет главного пролёта (clearance_m) -- плавно, на соседних пролётах -- переход
    clr = e.get("clearance_m")
    decks = []
    for p in mine:
        ps, dist = _project(np, p["lat"], p["lon"], alat, alon, as_)
        if clr:
            _raise_main(np, p, ps, main, clr)
        p["piers"] = [float(np.interp(sv, ps if ps[0] <= ps[-1] else ps[::-1],
                                      p["s"] if ps[0] <= ps[-1] else p["s"][::-1]))
                      for sv in sup[1:-1] if min(ps) + 5.0 < sv < max(ps) - 5.0
                      and (e.get("type") == "truss" or not (main[0] + 1.0 < sv < main[1] - 1.0))]
        if e.get("type") == "cable_stayed":                      # опора пилона -- это сам пилон
            spy = float(sup[int(e.get("pylon_at", 1))])
            p["piers"] = [x for x in p["piers"] if abs(float(np.interp(x, p["s"], ps)) - spy) > 5.0]
        decks.append((ps, p["deck"]))
    adeck = np.max([np.interp(as_, *((d[0], d[1]) if d[0][0] <= d[0][-1] else (d[0][::-1], d[1][::-1])))
                    for d in decks], axis=0)
    ag = np.asarray(ground_fn(alat, alon), float)
    if e.get("type") == "cable_stayed" and "height_m" not in e:      # высота пилона: над настилом ~0.3 главного пролёта
        k = int(np.argmin(np.abs(as_ - sup[int(e.get("pylon_at", 1))])))
        e = dict(e, height_m=float(adeck[k] - ag[k]) + 0.3 * (main[1] - main[0]))
    width = float(e.get("width_m", 0.0)) if len(mine) > 1 or e.get("type") == "cable_stayed" else 0.0
    return ({k: v for k, v in e.items() if k not in ("lat", "lon")} |
            {"lat": alat, "lon": alon, "s": as_, "deck": adeck, "g": ag,
             "width": width or float(sum(p["width"] for p in mine)), "supports": sup.tolist(), "main": main})


# ------------------------------------------------------------------------------------------------- «балки»: камера и удар
def _at(np, m, sv):
    """(широта, долгота, настил, земля) в точке s оси куска или конструкции."""
    return (float(np.interp(sv, m["s"], m["lat"])), float(np.interp(sv, m["s"], m["lon"])),
            float(np.interp(sv, m["s"], m["deck"])), float(np.interp(sv, m["s"], m["g"])))


def _dir(np, m, sv):
    """Единичное направление оси в точке s (east, north)."""
    k = int(np.clip(np.searchsorted(m["s"], sv), 1, len(m["s"]) - 1))
    kx = 111320.0 * math.cos(math.radians(float(m["lat"][k])))
    ex, ny = (m["lon"][k] - m["lon"][k - 1]) * kx, (m["lat"][k] - m["lat"][k - 1]) * 110540.0
    n = math.hypot(ex, ny) or 1.0
    return ex / n, ny / n


def _off(lat, lon, east, north):
    return lat + north / 110540.0, lon + east / (111320.0 * math.cos(math.radians(lat)))


STAIRS_MIN_RISE_M = 1.5           # конец перехода ниже над землёй -- лестницы не нужно
STAIRS_SLOPE = math.tan(math.radians(33.0))   # стандартная лестница: 33 градуса (ступень ~16 x 25 см)
STAIRS_LANDING_M = 1.5            # площадка наверху стандартной лестницы
STAIRS_MAX_R_M = 1.5              # полуширина лестницы (не шире 3 м)
STEPS_NEAR_M = 12.0               # лестница из данных: её конец не дальше этого от конца перехода
STEPS_CHAIN_M = 3.0               # куски лестницы из данных -- одна лестница, если концы ближе этого
STEPS_MAX_M = 80.0                # длиннее -- не лестница перехода


def attach_steps(np, pieces, steps):
    """Лестницы из данных (Overture steps: [(точки (lat, lon), ширина)]) -> к концам пешеходных переходов: p["stairs"] =
    {0 или -1: [(lat, lon), ...] от конца перехода вниз}. Куски одной лестницы (марш, площадка, марш) -- сцепляются."""
    if not steps:
        return
    kx = lambda la: 111320.0 * math.cos(math.radians(la))
    d = lambda a, b: math.hypot((a[1] - b[1]) * kx(a[0]), (a[0] - b[0]) * 110540.0)
    boxes = [(min(q[0] for q in pts), max(q[0] for q in pts), min(q[1] for q in pts), max(q[1] for q in pts)) for pts, _w in steps]
    for p in pieces:
        if p.get("kind") != "foot":
            continue
        la0, la1 = float(np.min(p["lat"])) - 0.002, float(np.max(p["lat"])) + 0.002
        lo0, lo1 = float(np.min(p["lon"])) - 0.003, float(np.max(p["lon"])) + 0.003
        near = [st for st, b in zip(steps, boxes) if b[1] >= la0 and b[0] <= la1 and b[3] >= lo0 and b[2] <= lo1]
        if not near:
            continue
        got = {}
        for end in (0, -1):
            e = (float(p["lat"][end]), float(p["lon"][end]))
            best = None
            for pts, _w in near:
                for flip in (False, True):
                    q = list(pts[::-1]) if flip else list(pts)
                    dd = d(e, q[0])
                    if dd <= STEPS_NEAR_M and (best is None or dd < best[0]):
                        best = (dd, q)
            if best is None:
                continue
            chain, used = list(best[1]), {id(best[1])}
            for _ in range(6):                                       # продолжение: следующий кусок от нижнего конца
                tail, nxt = chain[-1], None
                for pts, _w in near:
                    for q in (list(pts), list(pts[::-1])):
                        if d(tail, q[0]) <= STEPS_CHAIN_M and d(chain[-2], q[1]) > 1.0 and q[0] != chain[0]:
                            nxt = q
                            break
                    if nxt:
                        break
                if nxt is None or sum(d(a, b) for a, b in zip(chain, chain[1:])) > STEPS_MAX_M:
                    break
                chain += nxt[1:]
            got[end] = [e] + chain[1:] if d(e, chain[0]) <= 1.5 else [e] + chain   # короткий кусок у стыка -- без огрызка ступеней
        if got:
            p["stairs"] = got


def stairs_for(np, p):
    """Лестницы концов пешеходного перехода как балки «stairs» (lat0, lon0, z0, lat1, lon1, z1, полуширина, "stairs"):
    по данным (p["stairs"]) или стандартные -- продолжением оси наружу, 33 градуса, площадка наверху."""
    out = []
    r = min(STAIRS_MAX_R_M, float(p["width"]) / 2.0)
    for end in (0, -1):
        top = float(p["deck"][end]) - FOOT_DECK_TH_M
        bot = float(p["g"][end])
        rise = top - bot
        if not (rise >= STAIRS_MIN_RISE_M):
            continue
        line = (p.get("stairs") or {}).get(end)
        if line and len(line) >= 2:
            line = list(line)
            kx = 111320.0 * math.cos(math.radians(line[0][0]))
            seg = [math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 110540.0) for a, b in zip(line, line[1:])]
            need = rise / STAIRS_SLOPE
            if sum(seg) < 0.8 * need and seg[-1] > 0.3:                # в данных -- только часть лестницы (марш 4-6 м на
                (a_, b_) = line[-2], line[-1]                        # подъём 5.5 м -- круче 45°): дальше тем же направлением
                ex, ny = (b_[1] - a_[1]) * kx / seg[-1], (b_[0] - a_[0]) * 110540.0 / seg[-1]
                ext = need - sum(seg)
                line.append(_off(b_[0], b_[1], ex * ext, ny * ext))
                seg.append(ext)
            L = sum(seg) or 1.0
            s = 0.0
            for (a, b), ln in zip(zip(line, line[1:]), seg):
                z0, z1 = top - rise * s / L, top - rise * (s + ln) / L
                out.append((a[0], a[1], z0, b[0], b[1], z1, r, "stairs"))
                s += ln
            continue
        la, lo = float(p["lat"][end]), float(p["lon"][end])
        ux, uy = _dir(np, p, float(p["s"][end]))
        sg = -1.0 if end == 0 else 1.0                               # наружу от перехода
        l1, o1 = _off(la, lo, ux * sg * STAIRS_LANDING_M, uy * sg * STAIRS_LANDING_M)
        run = rise / STAIRS_SLOPE
        l2, o2 = _off(l1, o1, ux * sg * run, uy * sg * run)
        out.append((la, lo, top, l1, o1, top, r, "landing"))
        out.append((l1, o1, top, l2, o2, bot, r, "stairs"))
    return out


def beams(np, pieces, structures) -> List[tuple]:
    """Конструкции мостов как «балки»: (lat0, lon0, z0, lat1, lon1, z1, радиус м, часть). Опоры, пилоны, ванты, арки,
    подвески, лестницы переходов. Настил -- отдельно (лента по профилю куска)."""
    out = []
    for p in pieces:                                                 # лестницы пешеходных переходов
        if p.get("kind") == "foot":
            try:
                out += stairs_for(np, p)
            except Exception:
                pass
    for p in pieces:                                                 # опоры: столб (узкий мост) или два столба
        foot = p.get("kind") == "foot"
        th = FOOT_DECK_TH_M if foot else 1.8
        for sv in p["piers"]:
            la, lo, d, g = _at(np, p, sv)
            if d - th - g < PIER_MIN_UNDER_M:
                continue
            ux, uy = _dir(np, p, sv)
            offs = (0.0,) if p["width"] < 16.0 else (-p["width"] * 0.3, p["width"] * 0.3)
            for o in offs:
                a, b = _off(la, lo, -uy * o, ux * o)
                out.append((a, b, g - 2.0, a, b, d - th, FOOT_PIER_R_M if foot else PIER_R_M, "pier"))
    for st in structures:
        t = st.get("type")
        hw = st["width"] / 2.0
        if t == "cable_stayed":
            sp = float(st["supports"][int(st.get("pylon_at", 1))])
            la, lo, d, g = _at(np, st, sp)
            ux, uy = _dir(np, st, sp)
            top = g + float(st.get("height_m", 100.0))
            legs = []
            for side in (-1, 1):
                bl, bo = _off(la, lo, -uy * side * (hw + 3.0), ux * side * (hw + 3.0))
                if st.get("pylon_form") == "A":
                    tl, to = la, lo
                else:
                    tl, to = _off(la, lo, -uy * side * (hw + 1.5), ux * side * (hw + 1.5))
                out.append((bl, bo, g - 2.0, tl, to, top, PYLON_R_M, "pylon"))
                legs.append((bl, bo, tl, to))
            (a0, b0, _x, _y), (a1, b1, _x2, _y2) = legs
            out.append((a0, b0, d - 3.0, a1, b1, d - 3.0, 2.0, "pylon"))  # ригель под настилом
            # ванты: две плоскости по краям настила, в обе стороны от пилона; «арфа» -- параллельные (выше на пилоне --
            # дальше на настиле), «веер» -- все из-под верха пилона
            n = int(st.get("cable_n", 10))
            harp = st.get("cables", "harp") == "harp"
            main_len = st["main"][1] - st["main"][0]
            dirm = 1.0 if abs(st["main"][0] - sp) <= abs(st["main"][1] - sp) else -1.0   # главный пролёт: вперёд или назад
            room_back = (sp if dirm > 0 else st["s"][-1] - sp) * 0.95
            sides = ((dirm, 0.92 * main_len), (-dirm, min(0.92 * main_len, room_back)))
            h0, h1 = d + 0.35 * (top - d), top - 4.0
            for k in range(n):
                f = (k + 1) / n
                hz = h0 + (h1 - h0) * f if harp else h1 - 1.5 * (n - 1 - k) / max(n - 1, 1)
                reach = (hz - d) / (h1 - d) if harp else f
                for sgn, Ls in sides:
                    if Ls <= 5.0:
                        continue
                    s_a = min(max(sp + sgn * Ls * reach, 0.0), float(st["s"][-1]))
                    ala, alo, ad, _ag = _at(np, st, s_a)
                    aux, auy = _dir(np, st, s_a)
                    for side in (-1, 1):
                        pla, plo = _off(la, lo, -uy * side * (hw + 1.5), ux * side * (hw + 1.5))
                        dla, dlo = _off(ala, alo, -auy * side * hw, aux * side * hw)
                        out.append((pla, plo, hz, dla, dlo, ad, CABLE_R_M, "cable"))
        elif t == "suspension":                                      # висячий: две башни, главный трос дугой, подвески
            s0, s1 = st["main"]
            span = s1 - s0
            sag = float(st.get("sag_m", span / 10.0))
            Ltot = float(st["s"][-1])
            tops = []
            for sv in (s0, s1):
                la, lo, d, g = _at(np, st, sv)
                ux, uy = _dir(np, st, sv)
                top = d + sag + 6.0
                legs = []
                for side in (-1, 1):
                    a, b = _off(la, lo, -uy * side * (hw + 2.0), ux * side * (hw + 2.0))
                    out.append((a, b, g - 2.0, a, b, top, PYLON_R_M * 0.8, "pylon"))
                    legs.append((a, b))
                for zz in (d - 3.0, top - 2.0):                       # ригели башни: под настилом и наверху
                    out.append((legs[0][0], legs[0][1], zz, legs[1][0], legs[1][1], zz, 1.5, "pylon"))
                tops.append(top)
            n = 24
            ss = np.linspace(s0, s1, n + 1)
            for side in (-1, 1):
                P = []
                for sv in ss:
                    la, lo, d, _g = _at(np, st, sv)
                    ux, uy = _dir(np, st, sv)
                    tt = (sv - s0) / span
                    z = (tops[0] * (1 - tt) + tops[1] * tt) - 4.0 * sag * tt * (1.0 - tt)
                    a, b = _off(la, lo, -uy * side * (hw + 1.0), ux * side * (hw + 1.0))
                    P.append((a, b, z, d))
                for (a0, b0, z0, _d0), (a1, b1, z1, _d1) in zip(P, P[1:]):
                    out.append((a0, b0, z0, a1, b1, z1, 0.6, "cable"))
                for a, b, z, d in P[1:-1]:
                    out.append((a, b, d, a, b, z, HANGER_R_M, "hanger"))
                for sv, top, sgn in ((s0, tops[0], -1.0), (s1, tops[1], 1.0)):   # оттяжки к анкерам на берегах
                    anc = min(max(sv + sgn * 0.35 * span, 0.0), Ltot)
                    la, lo, d, _g = _at(np, st, sv)
                    ala, alo, ad, _ag = _at(np, st, anc)
                    ux, uy = _dir(np, st, sv)
                    a0, b0 = _off(la, lo, -uy * side * (hw + 1.0), ux * side * (hw + 1.0))
                    a1, b1 = _off(ala, alo, -uy * side * (hw + 1.0), ux * side * (hw + 1.0))
                    out.append((a0, b0, top, a1, b1, ad, 0.6, "cable"))
        elif t in ("arch", "truss"):
            s0, s1 = st["main"]
            rise = float(st.get("rise_m", 0.2 * (s1 - s0))) if t == "arch" else float(st.get("rise_m", 10.0))
            nseg = 24
            ss = np.linspace(s0, s1, nseg + 1)
            pts = {-1: [], 1: []}
            for sv in ss:
                la, lo, d, _g = _at(np, st, sv)
                ux, uy = _dir(np, st, sv)
                tt = (sv - s0) / (s1 - s0)
                z = d + (4.0 * rise * tt * (1.0 - tt) if t == "arch" else rise)
                for side in (-1, 1):
                    a, b = _off(la, lo, -uy * side * (hw + 0.5), ux * side * (hw + 0.5))
                    pts[side].append((a, b, z, d))
            for side in (-1, 1):
                P = pts[side]
                for (a0, b0, z0, d0), (a1, b1, z1, _d1) in zip(P, P[1:]):
                    out.append((a0, b0, z0, a1, b1, z1, ARCH_R_M if t == "arch" else 0.8, "arch" if t == "arch" else "truss"))
                for k, (a, b, z, d) in enumerate(P):              # подвески (арка) или стойки (ферма)
                    if 0 < k < len(P) - 1:
                        out.append((a, b, d, a, b, z, HANGER_R_M if t == "arch" else 0.5, "hanger"))
                if t == "truss":
                    for (a0, b0, z0, d0), (a1, b1, _z1, d1) in zip(P, P[1:]):
                        out.append((a0, b0, d0, a1, b1, _z1, 0.4, "truss"))
            for k in range(2, nseg - 1, 3):                          # связи между арками сверху
                (a0, b0, z0, _), (a1, b1, z1, _) = pts[-1][k], pts[1][k]
                out.append((a0, b0, z0, a1, b1, z1, 0.5, "arch" if t == "arch" else "truss"))
    return out


def beam_hit(bs, lat: float, lon: float, alt: float, margin: float = 1.0):
    """Борт ближе radius+margin к какой-нибудь «балке»? -> (часть, высота верха) или None."""
    kx = 111320.0 * math.cos(math.radians(lat))
    for la0, lo0, z0, la1, lo1, z1, r, part in bs:
        if min(la0, la1) - 0.003 > lat or lat > max(la0, la1) + 0.003 or min(lo0, lo1) - 0.004 > lon or lon > max(lo0, lo1) + 0.004:
            continue
        ax, ay, az = (lo0 - lon) * kx, (la0 - lat) * 110540.0, z0 - alt
        bx, by, bz = (lo1 - lon) * kx, (la1 - lat) * 110540.0, z1 - alt
        dx, dy, dz = bx - ax, by - ay, bz - az
        L2 = dx * dx + dy * dy + dz * dz
        t = 0.0 if L2 <= 0 else max(0.0, min(1.0, -(ax * dx + ay * dy + az * dz) / L2))
        cx, cy, cz = ax + t * dx, ay + t * dy, az + t * dz
        if cx * cx + cy * cy + cz * cz <= (r + margin) ** 2:
            return part, max(z0, z1)
    return None


def _seg_seg_d2(p0, p1, q0, q1):
    """Квадрат наименьшего расстояния между отрезками p0-p1 и q0-q1 (3D, кортежи)."""
    ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    vx, vy, vz = q1[0] - q0[0], q1[1] - q0[1], q1[2] - q0[2]
    wx, wy, wz = p0[0] - q0[0], p0[1] - q0[1], p0[2] - q0[2]
    a, b, c = ux * ux + uy * uy + uz * uz, ux * vx + uy * vy + uz * vz, vx * vx + vy * vy + vz * vz
    d, e = ux * wx + uy * wy + uz * wz, vx * wx + vy * wy + vz * wz
    D = a * c - b * b
    sN, sD, tN, tD = 0.0, D, 0.0, D
    if D < 1e-12:                                                # почти параллельны
        sN, sD, tN, tD = 0.0, 1.0, e, c
    else:
        sN, tN = b * e - c * d, a * e - b * d
        if sN < 0.0:
            sN, tN, tD = 0.0, e, c
        elif sN > sD:
            sN, tN, tD = sD, e + b, c
    if tN < 0.0:
        tN = 0.0
        sN, sD = (0.0, sD) if -d < 0.0 else ((sD, sD) if -d > a else (-d, a))
    elif tN > tD:
        tN = tD
        sN, sD = (0.0, sD) if (-d + b) < 0.0 else ((sD, sD) if (-d + b) > a else (-d + b, a))
    sc = 0.0 if abs(sN) < 1e-12 or sD == 0 else sN / sD
    tc = 0.0 if abs(tN) < 1e-12 or tD == 0 else tN / tD
    dx, dy, dz = wx + sc * ux - tc * vx, wy + sc * uy - tc * vy, wz + sc * uz - tc * vz
    return dx * dx + dy * dy + dz * dz


def beam_hit_path(bs, a, b, margin: float = 1.0):
    """Как beam_hit, но по ОТРЕЗКУ пути борта с прошлого такта (a -> b: (lat, lon, alt)). Точка на такт проскакивала
    тонкие балки (подвески 0.3 м, арка 2.8 м при шаге борта 2-4 м за такт) -- через арку Крымского моста пролетали (04.12)."""
    la_, lo_ = b[0], b[1]
    kx = 111320.0 * math.cos(math.radians(la_))
    A = ((a[1] - lo_) * kx, (a[0] - la_) * 110540.0, a[2])
    B = (0.0, 0.0, b[2])
    pad_la, pad_lo = 0.003 + abs(a[0] - b[0]), 0.004 + abs(a[1] - b[1])
    for la0, lo0, z0, la1, lo1, z1, r, part in bs:
        if min(la0, la1) - pad_la > la_ or la_ > max(la0, la1) + pad_la or min(lo0, lo1) - pad_lo > lo_ or lo_ > max(lo0, lo1) + pad_lo:
            continue
        P = ((lo0 - lo_) * kx, (la0 - la_) * 110540.0, z0)
        Q = ((lo1 - lo_) * kx, (la1 - la_) * 110540.0, z1)
        if _seg_seg_d2(A, B, P, Q) <= (r + margin) ** 2:
            return part, max(z0, z1)
    return None


# ------------------------------------------------------------------------------------------------- готовые мосты для полёта
INDEX_CELL_DEG = 0.01              # ячейка поиска (~1.1 x 0.7 км): борт смотрит свою и соседние


class BridgeIndex:
    """Мосты модели земли, готовые для полёта: «балки» (опоры, пилоны, ванты, арки) посчитаны ОДИН раз при чтении модели
    (в фоне), куски и балки разложены по ячейкам. Камера берёт балки своих мостов, проверка удара -- куски и балки у борта,
    ничего не пересчитывая. Раньше балки считались заново при каждой пересборке мостов камеры и при каждой смене мостов
    рядом с бортом (журналы: _sim_check_bridge, beam_hit -- подвисания окна по 0.1 с)."""

    def __init__(self, np, pieces, structures):
        self.by_piece, self.by_struct = {}, {}
        for p in pieces:
            try:
                self.by_piece[p["id"]] = beams(np, [p], [])
            except Exception:
                self.by_piece[p["id"]] = []
        for st in structures:
            try:
                self.by_struct.setdefault(st.get("bridge", ""), []).extend(beams(np, [], [st]))
            except Exception:
                pass
        self.n_beams = sum(len(v) for v in self.by_piece.values()) + sum(len(v) for v in self.by_struct.values())
        self._pcell, self._bcell = {}, {}
        for p in pieces:
            for c in self._cells(float(np.min(p["lat"])), float(np.min(p["lon"])), float(np.max(p["lat"])), float(np.max(p["lon"]))):
                self._pcell.setdefault(c, []).append(p)
        for b in [b for v in self.by_piece.values() for b in v] + [b for v in self.by_struct.values() for b in v]:
            for c in self._cells(min(b[0], b[3]), min(b[1], b[4]), max(b[0], b[3]), max(b[1], b[4])):
                self._bcell.setdefault(c, []).append(b)

    @staticmethod
    def _cells(la0, lo0, la1, lo1):
        k = INDEX_CELL_DEG
        return [(i, j) for i in range(int(math.floor(la0 / k)), int(math.floor(la1 / k)) + 1)
                for j in range(int(math.floor(lo0 / k)), int(math.floor(lo1 / k)) + 1)]

    def _near(self, grid, lat, lon):
        i, j = int(math.floor(lat / INDEX_CELL_DEG)), int(math.floor(lon / INDEX_CELL_DEG))
        seen, out = set(), []
        for a in (i - 1, i, i + 1):
            for b in (j - 1, j, j + 1):
                for x in grid.get((a, b), ()):
                    if id(x) not in seen:
                        seen.add(id(x))
                        out.append(x)
        return out

    def pieces_near(self, lat, lon):
        return self._near(self._pcell, lat, lon)

    def beams_near(self, lat, lon):
        return self._near(self._bcell, lat, lon)

    def beams_for(self, pieces, structures):
        """Готовые балки этих кусков и конструкций; второе -- куски и конструкции, которых в индексе нет (досчитать)."""
        out, miss_p, miss_s = [], [], []
        for p in pieces:
            got = None if p.get("_adj") else self.by_piece.get(p["id"])   # настил сдвинут под землю камеры -- опоры заново
            if got is None:
                miss_p.append(p)
            else:
                out.extend(got)
        for st in structures:
            got = self.by_struct.get(st.get("bridge", ""))
            if got is None:
                miss_s.append(st)
            else:
                out.extend(got)
        return out, (miss_p, miss_s)


def piece_mid(br):
    """Середина куска моста из данных полёта (kind, width, pts, layer, id) -> (lat, lon)."""
    pts = br[2]
    la, lo = pts[len(pts) // 2]
    return float(la), float(lo)


# ------------------------------------------------------------------------------------------------- хранение: мосты -- отдельно
STORE_VERSION = 2
DECK_RULE = 2      # 2: настил длинных мостов -- подъёмом у берегов, концы на берегу (Крымский мост, 04.12); файлы без
                   # отметки -- поправляются при чтении (версию файлов не поднимаем: мосты в плитках «Карты» пропали бы)


def store_path(folder: str, i: int, j: int) -> str:
    """Файл мостов клетки карты (те же клетки, что у модели земли): мост целиком -- в клетке своего центра."""
    return os.path.join(folder, f"bridges_v{STORE_VERSION}_{i}_{j}.json")


def save_cells(np, folder, cells, pieces, structures, cell_deg) -> int:
    """Записать мосты по клеткам (мост не режется: куски и конструкции -- в клетку центра моста). Пустой файл -- тоже
    (значит: мостов в клетке нет, а не «не считали»)."""
    obs = objects(np, pieces, structures)
    home = {o["id"]: (int(o["lat"] // cell_deg), int(o["lon"] // cell_deg)) for o in obs}
    os.makedirs(folder, exist_ok=True)
    n = 0
    for i, j in cells:
        ids = {b for b, c in home.items() if c == (i, j)}
        doc = json.loads(to_json(np, [p for p in pieces if p.get("bridge") in ids],
                                 [s_ for s_ in structures if s_.get("bridge") in ids]))
        doc.update(version=STORE_VERSION, built=time.time(), bridges=[o for o in obs if o["id"] in ids], arch_rule=ARCH_RULE,
                   deck_rule=DECK_RULE)
        tmp = store_path(folder, i, j) + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.replace(tmp, store_path(folder, i, j))
        n += len(ids)
    return n


ARCH_RULE = 2      # 2: OSM «arch» -- без арки над настилом (deck_arch); файлы без отметки -- поправляются при чтении


def _old_arches(np, pcs, sts, objs):
    """Файл, посчитанный до ARCH_RULE 2: арки «по тегу OSM» (auto) над настилом убрать, такие мосты -- обычными, на своих
    опорах (как мост без справочника). Арки из справочника (не auto) не трогаются."""
    drop = {st.get("bridge") for st in sts if st.get("auto") and st.get("type") == "arch"}
    if not drop:
        return pcs, sts, objs
    sts = [st for st in sts if st.get("bridge") not in drop]
    grp = {}
    for p in pcs:
        if p.get("bridge") in drop:
            p["piers"] = None
            p["btype"] = "deck_arch"
            grp.setdefault(p["bridge"], []).append(p)
    for ps in grp.values():
        smooth_deck(np, ps)
        _shared_piers(np, ps)
    for o in objs:
        if o.get("id") in drop:
            o["type"] = "deck_arch"
    return pcs, sts, objs


def load_cell(np, folder, i, j):
    """(куски, конструкции, мосты) клетки или None -- файла нет или он другой версии."""
    try:
        with open(store_path(folder, i, j), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    if int(d.get("version", 0)) != STORE_VERSION:
        return None
    pcs, sts = from_json(np, json.dumps({"pieces": d.get("pieces", []), "structures": d.get("structures", [])}))
    objs = list(d.get("bridges", []))
    if int(d.get("arch_rule", 1)) < ARCH_RULE:
        pcs, sts, objs = _old_arches(np, pcs, sts, objs)
    if int(d.get("deck_rule", 1)) < DECK_RULE:
        try:
            pcs, sts = _old_decks(np, pcs, sts)
        except Exception:
            pass
    return pcs, sts, objs


def bridges_json_path() -> str:
    """Куда пишутся имена мостов: сам справочник (bridges.json рядом с программой больше не ведётся)."""
    return catalog_path()


def rename(bridge_id: str, name: str, lat: float, lon: float) -> str:
    """Имя моста -- в справочник: запись с этим bridge_id получает имя (с конструкцией -- остаётся с ней), иначе новая
    запись только с именем. Координаты и форма не меняются."""
    rows = [dict(e) for e in CATALOG]
    for e in rows:
        if e.get("bridge_id") == bridge_id:
            if e["name"] in _FILE_OF:                               # новое имя -- в тот же файл страны
                _FILE_OF[name] = _FILE_OF[e["name"]]
            e["name"] = name
            break
    else:
        rows.append({"name": name, "bridge_id": bridge_id, "lat": lat, "lon": lon,
                     "source": f"ім'я -- користувач на «Карті» ({time.strftime('%Y-%m-%d')})"})
    return _write_catalog(rows)


NAME_NEAR_M = 150.0     # имя моста из справочника -- к мосту, чей центр ближе этого (если id не совпал)


def apply_names(objs):
    """Имена из справочника (по bridge_id) -- поверх записей при чтении: переименование видно сразу."""
    ents = [e for e in CATALOG if e.get("bridge_id") and e.get("name")]
    names = {e["bridge_id"]: e["name"] for e in ents}
    for o in objs:
        if o.get("id") in names:
            o["name"] = names[o["id"]]
        elif ents and "lat" in o:                                     # id сменился после докачки -- имя держится за место
            kx = 111320.0 * math.cos(math.radians(float(o["lat"])))
            best = min(((math.hypot((float(e.get("lat", 0)) - o["lat"]) * 110540.0,
                                    (float(e.get("lon", 0)) - o["lon"]) * kx), e) for e in ents if "lat" in e),
                       key=lambda t: t[0], default=None)
            if best and best[0] <= NAME_NEAR_M:
                o["name"] = best[1]["name"]
    return objs


def list_all(folder) -> List[dict]:
    """Все мосты из файлов мостов папки (для списка на вкладке «Карта»)."""
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith(f"bridges_v{STORE_VERSION}_") and name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    out += list(json.load(fh).get("bridges", []))
            except (OSError, ValueError):
                continue
    return apply_names(out)


# ------------------------------------------------------------------------------------------------- хранение (модель земли)
def to_json(np, pieces, structures) -> str:
    def enc(m):
        out = {}
        for k, v in m.items():
            if hasattr(v, "tolist"):
                v = [round(float(x), 7 if k in ("lat", "lon") else 2) for x in v.tolist()]
            elif isinstance(v, tuple):
                v = list(v)
            out[k] = v
        return out
    return json.dumps({"pieces": [enc(p) for p in pieces], "structures": [enc(s) for s in structures]}, ensure_ascii=False)


def from_json(np, text: str):
    d = json.loads(text) if text else {"pieces": [], "structures": []}

    def dec(m):
        for k in ("lat", "lon", "s", "deck", "g"):
            if k in m:
                m[k] = np.asarray(m[k], float)
        if "main" in m:
            m["main"] = tuple(m["main"])
        return m
    return [dec(p) for p in d.get("pieces", [])], [dec(s) for s in d.get("structures", [])]


try:                                                                 # bridges.json -> справочник (один раз)
    _MIGRATED = migrate_personal()
    if _MIGRATED:
        print(_MIGRATED)
except Exception as _exc:                                            # noqa: BLE001
    print(f"[мости] перенесення bridges.json: {type(_exc).__name__}: {_exc}")


# ---- машины на мостах (16.12.2026) ----
VEH_ON_DECK_PAD_M = 1.0      # машина на настиле: от оси не дальше половины ширины + этот запас
VEH_ON_DECK_DEG = 35.0       # и её курс вдоль моста (в любую сторону) с таким допуском; поперёк -- она под мостом


RAIL_DECK_PAD_M = 2.0      # опора контактной сети стоит у края настила пути (CATENARY_MAST_OFFSET_M от оси) -- тоже «на мосту»


def rail_deck_fn(np, pieces, pad_m: float = RAIL_DECK_PAD_M):
    """Функция (широты, долготы) -> верх настила моста с путями (AMSL) у этих точек, NaN -- не на таком мосту (18.12.2026).
    По ней ставится контактная сеть пути по мосту -- на настил, как его рисует камера. Ближайший к оси кусок «rail»."""
    rails = []
    for p in pieces or ():
        if p.get("kind") != "rail" or len(p.get("lat", ())) < 2:
            continue
        la, lo = np.asarray(p["lat"], float), np.asarray(p["lon"], float)
        rails.append((la, lo, np.asarray(p["deck"], float), 0.5 * float(p.get("width") or 0.0) + pad_m,
                      float(la.min()), float(la.max()), float(lo.min()), float(lo.max())))

    def fn(lat, lon):
        lat, lon = np.atleast_1d(np.asarray(lat, float)), np.atleast_1d(np.asarray(lon, float))
        out = np.full(lat.shape, np.nan)
        best = np.full(lat.shape, np.inf)
        if not rails or not len(lat):
            return out
        kx = 111320.0 * math.cos(math.radians(float(np.mean(lat))))
        for la, lo, deck, half, s_, n_, w_, e_ in rails:
            dla, dlo = half / 110540.0, half / kx
            m = (lat >= s_ - dla) & (lat <= n_ + dla) & (lon >= w_ - dlo) & (lon <= e_ + dlo)
            if not m.any():
                continue
            x = (lo[None, :] - lon[m][:, None]) * kx                 # точки -- в начале координат
            y = (la[None, :] - lat[m][:, None]) * 110540.0
            dx, dy = np.diff(x, axis=1), np.diff(y, axis=1)
            L2 = dx * dx + dy * dy
            t = np.clip(-(x[:, :-1] * dx + y[:, :-1] * dy) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
            d = np.hypot(x[:, :-1] + t * dx, y[:, :-1] + t * dy)
            k = np.argmin(d, axis=1)
            r = np.arange(len(k))
            dist, tk = d[r, k], t[r, k]
            z = deck[k] + tk * (deck[k + 1] - deck[k])
            idx = np.nonzero(m)[0]
            ok = (dist <= half) & (dist < best[idx])
            out[idx[ok]], best[idx[ok]] = z[ok], dist[ok]
        return out
    return fn


def vehicle_deck_at(np, pieces, lat: float, lon: float, heading_deg: float, rail: bool = False):
    """Высота настила (AMSL, верх) под машиной в (lat, lon) с курсом heading_deg -- или None (машина не на мосту).
    Дорожный кусок (не путь, не переход), машина у его оси (половина ширины + VEH_ON_DECK_PAD_M) и едет вдоль него.
    rail -- вагон электрички: наоборот, только мосты с путями (18.12.2026).
    Нескольким подходящим (развязка, парные настилы) -- ближайший к оси."""
    best = None
    kx = 111320.0 * math.cos(math.radians(lat))
    for p in pieces or ():
        if (p.get("kind") != "rail") if rail else (p.get("kind") in ("rail", "foot")):
            continue
        try:
            la, lo, deck = p["lat"], p["lon"], p["deck"]
            if len(la) < 2:
                continue
            bb = p.get("_veh_bb")                                    # границы -- для этих точек (копия куска с другими
            if bb is None or bb[4] is not la or bb[5] is not lo:     # точками свои границы не унаследует)
                bb = p["_veh_bb"] = (float(np.min(la)), float(np.max(la)), float(np.min(lo)), float(np.max(lo)), la, lo)
            half = 0.5 * float(p.get("width") or 0.0) + VEH_ON_DECK_PAD_M
            dla, dlo = half / 110540.0, half / kx
            if lat < bb[0] - dla or lat > bb[1] + dla or lon < bb[2] - dlo or lon > bb[3] + dlo:
                continue
            x = (np.asarray(lo, float) - lon) * kx                   # машина -- в начале координат
            y = (np.asarray(la, float) - lat) * 110540.0
            dx, dy = np.diff(x), np.diff(y)
            L2 = dx * dx + dy * dy
            t = np.clip(-(x[:-1] * dx + y[:-1] * dy) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
            d = np.hypot(x[:-1] + t * dx, y[:-1] + t * dy)
            k = int(np.argmin(d))
            dist = float(d[k])
            if dist > half or L2[k] <= 0:
                continue
            seg = math.degrees(math.atan2(float(dx[k]), float(dy[k])))
            off = abs((heading_deg - seg + 90.0) % 180.0 - 90.0)     # вдоль куска в любую сторону
            if off > VEH_ON_DECK_DEG:
                continue
            z = float(deck[k] + t[k] * (deck[k + 1] - deck[k]))
            if best is None or dist < best[0]:
                best = (dist, z)
        except Exception:
            continue
    return None if best is None else best[1]
