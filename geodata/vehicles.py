"""geodata/vehicles.py -- машины на вкладке «Машини» (окно «3D», 11.12.2026): оранжевая легковушка, бензовоз, фура, электричка (18.12.2026, по путям).

У каждой -- свой маршрут А <-> Б (настройка <ключ>_route в scene_prefs.json, у оранжевой -- прежняя car_route), свои
параметры движения, «У симуляції», «Червона точка» и своя 3D-модель (<ключ>_model; у оранжевой -- прежняя car_model).
Бензовоз и фура -- тягач с полуприцепом: точка машины -- сцепка (седло), прицеп идёт за ней по следу (TRAILER_WB_M).
"""
from __future__ import annotations

KEYS = ("car", "tanker", "truck", "emu")

NAME_KEYS = {"car": "txt_car_mark_name", "tanker": "txt_tanker_name", "truck": "txt_truck_name", "emu": "txt_emu_name"}

# цвет линии маршрута и значка на правой карте симуляции и на вкладке
MAP_RGB = {"car": "#ff8c00", "tanker": "#e02020", "truck": "#f2f2f2", "emu": "#2f6bff"}

# сцепка -> середина задних осей прицепа, м (по нему прицеп идёт за тягачом); 0 -- машина цельная
TRAILER_WB_M = {"car": 0.0, "tanker": 9.2, "truck": 10.0, "emu": 0.0}

# высота машины над землёй, м: красная точка -- на крыше, удар -- коробки ниже
HEIGHT_M = {"car": 1.5, "tanker": 4.0, "truck": 4.0, "emu": 4.35}

# коробки для проверки удара: (часть, от, до вдоль -- вперёд от точки машины, полуширина, высота), м.
# «body» поворачивается курсом машины, «trailer» -- курсом прицепа (вокруг сцепки)
BOXES = {
    "car": (("body", -2.2, 2.2, 0.9, 1.5),),
    "tanker": (("body", -1.4, 5.05, 1.25, 3.95), ("trailer", -10.15, 1.65, 1.27, 3.75)),
    "truck": (("body", -1.4, 5.05, 1.25, 3.95), ("trailer", -12.25, 1.85, 1.27, 4.0)),
    "emu": (("body", -10.75, 10.75, 1.74, 4.35),),       # каждый вагон электрички -- своя коробка (его центр и курс)
}

# «Електричка» (18.12.2026): состав по путям. Вагоны одинаковой длины, между ними -- зазор; первый и последний -- головные
# (кабина), последний -- тот же головной, развёрнутый на 180°. Вагон стоит на двух тележках: центр и курс -- по ним.
TRAINS = {"emu": {"cars": 6, "car_m": 21.5, "gap_m": 1.0, "bogie_m": 7.55}}   # bogie_m -- от центра вагона до тележки


def is_train(key: str) -> bool:
    return key in TRAINS


def train_length_m(key: str) -> float:
    t = TRAINS[key]
    return t["cars"] * t["car_m"] + (t["cars"] - 1) * t["gap_m"]


def train_cars(pose):
    """Поза состава (как её отдаёт камера: шир, долг, курс, курс, затем шир, долг, курс каждого следующего вагона) ->
    [(шир, долг, курс)] всех вагонов; у обычной машины -- один «вагон»."""
    if pose is None:
        return []
    out = [(pose[0], pose[1], pose[2])]
    for k in range(4, len(pose) - 2, 3):
        out.append((pose[k], pose[k + 1], pose[k + 2]))
    return out


# точки А и Б по умолчанию (подставляются в поля, пока своего маршрута нет): та же трасса М-06, что у оранжевой, только
# ближе к Киеву -- проспект Берестейський; три маршрута друг друга не касаются (по долготе, туда и обратно вместе):
# оранжевая 30.226-30.365 (своя, на вкладке), бензовоз 30.372-30.401, фура 30.411-30.440. Проверено по дорогам Overture:
# туда и обратно -- по проспекту (бензовоз 2.00 / 2.06 км, фура 2.07 / 1.92 км)
DEFAULT_AB = {
    "tanker": ((50.458323, 30.401595), (50.456296, 30.371844)),   # Нивки -> Святошин
    "truck": ((50.455642, 30.439593), (50.458993, 30.411974)),    # Шулявка -> Берестейська
    "emu": ((50.431, 30.643), (50.41213, 30.43247)),              # станція Дарниця (колії станції) -> Пост-Волинський
                                                                  # (станція Київ-Волинський): 20.3 км через Дарницький міст
}


# Модели из файлов (18.12.2026): models3d\Transport\<папка машины>\<часть>.glb (латиница: архивы, git) -- ноль файла = точка машины (сцепка),
# Y вверх, нос к +Z (как у остальных моделей). Встроенной модели у этих машин нет: файла части нет -- машины в симуляции
# нет, в журнале и на вкладке «Транспорт» сказано, какого файла не хватает.
TRANSPORT_DIR = "Transport"
FILE_PARTS = {"truck": ("Truck", (("body", "tractor.glb"), ("trailer", "trailer.glb"))),
              "tanker": ("Tanker", (("body", "tractor.glb"), ("trailer", "trailer.glb"))),
              "emu": ("Train", (("body", "head.glb"), ("mid", "mid.glb"), ("midp", "mid_pantograph.glb")))}


def part_files(key: str, folder: str = ""):
    """[(часть, путь)] файлов модели машины (folder -- своя папка с частями; пусто -- models3d/Transport/<папка машины>)
    или [] -- у машины одна модель (оранжевая)."""
    if key not in FILE_PARTS:
        return []
    import os
    import scene_library
    sub, parts = FILE_PARTS[key]
    root = folder or os.path.join(scene_library.models_dir(), TRANSPORT_DIR, sub)
    return [(role, os.path.join(root, fn)) for role, fn in parts]


def parts_folder(key: str, own_ref: str = ""):
    """Откуда брать части машины: папка с частями -> её путь; "" -- папка по умолчанию (models3d/Transport/<папка>);
    None -- на вкладке выбрана своя модель одним файлом (или папка без всех частей): она и рисуется, части не нужны.
    Выбранная на вкладке папка с файлами частей (как Transport/Truck: tractor.glb, trailer.glb) -- это модель из частей,
    а не один её главный файл (18.12.2026: выбрали Transport/Truck -- рисовался один тягач)."""
    if key not in FILE_PARTS:
        return None
    if not own_ref:
        return ""
    import os
    import scene_library
    raw = scene_library._raw_path(own_ref)
    if raw and os.path.isdir(raw) and all(os.path.isfile(p) for _r, p in part_files(key, raw)):
        return raw
    return None


def missing_files(key: str, own_ref: str = ""):
    """Каких файлов частей не хватает: [путь] (пусто -- все на месте, у машины одна модель или на вкладке выбрана своя
    модель одним файлом -- тогда части не нужны)."""
    import os
    folder = parts_folder(key, own_ref)
    if folder is None:
        return []
    return [p for _r, p in part_files(key, folder) if not os.path.isfile(p)]


def own_model_ref(prefs_get, key: str) -> str:
    """Своя модель машины с вкладки «Транспорт» (поле «Модель машини») или "" -- не выбрана."""
    try:
        st = prefs_get(model_pref(key), {})
        return str((st or {}).get("uav_ref") or "") if isinstance(st, dict) else ""
    except Exception:
        return ""


def route_pref(key: str) -> str:
    return "car_route" if key == "car" else f"{key}_route"


def model_pref(key: str) -> str:
    return "car_model" if key == "car" else f"{key}_model"


def name(key: str) -> str:
    try:
        import i18n
        return i18n.t(NAME_KEYS[key])
    except Exception:
        return {"car": "Машина", "tanker": "Бензовоз", "truck": "Фура", "emu": "Електричка"}.get(key, key)


def key_of_name(text: str):
    """Имя в записи облёта -> ключ машины (или None)."""
    for k in KEYS:
        if text == name(k):
            return k
    return None
