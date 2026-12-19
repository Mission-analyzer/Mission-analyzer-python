"""geodata/car_motion.py -- движение «Машини» по маршруту (окно «3D», вкладка «Машина», шаг 2, 10.12.2026).

Машина: А -> Б, стоянка STOP_S с разворотом, Б -> А своим путём по своей полосе, стоянка с разворотом, и по кругу.
Профиль скорости считается заранее по всему маршруту:
  - не быстрее V_MAX (80 км/ч);
  - в повороте -- не быстрее sqrt(A_LAT / кривизна): боковое ускорение не больше A_LAT;
  - разгон: ускорение падает с ростом скорости (как у легковушки, 0 -> 80 км/ч ~ 12 с);
  - торможение -- не сильнее A_BRAKE, остановка ровно в конце.
Часы -- секунды с запуска SITL («Старт симуляції»); до запуска вагончик стоит в А.
"""
from __future__ import annotations

import bisect
import math
from typing import List, Optional, Tuple

V_MAX = 80.0 / 3.6        # м/с
A_LAT = 2.5               # м/с^2, боковое в повороте
A_BRAKE = 3.0             # м/с^2
A0 = 2.6                  # м/с^2, разгон с места; к V_MAX падает вдвое (0 -> 80 км/ч ~ 12 с)
STOP_S = 60.0             # стоянка на концах
STEP_M = 5.0              # шаг расчёта вдоль маршрута
CURVE_WIN_M = 20.0        # кривизна -- по изменению курса на таком отрезке (сглаживает излом ломаной)
V_CURVE_MIN = 3.0         # не медленнее этого даже в «изломе» данных

# параметры на вкладке «Машина» (10.12.2026): (ключ в car_route, по умолчанию, мин, макс)
PARAMS = (("v_max_kmh", 80.0, 5.0, 150.0),      # максимальная скорость, км/ч (потолок на прямых; в повороте -- по A_LAT)
          ("stop_s", STOP_S, 0.0, 600.0),       # стоянка на концах, с (разворот -- внутри неё)
          ("accel", A_BRAKE, 1.0, 6.0))         # разгон и торможение, м/с^2 (разгон с места; к макс. скорости -- вдвое слабее)


def params_from(route) -> dict:
    """Параметры движения из настройки car_route: нет или вне пределов -- по умолчанию / по краю."""
    out = {}
    for k, dflt, lo, hi in PARAMS:
        try:
            v = float((route or {}).get(k, dflt))
            out[k] = min(hi, max(lo, v)) if math.isfinite(v) else dflt
        except (TypeError, ValueError):
            out[k] = dflt
    return out


def motion_from_route(route, key: str = "car"):
    """CarMotion по настройке car_route: маршрут туда и обратно и параметры движения. Электричка -- TrainMotion."""
    p = params_from(route)
    from geodata import vehicles as V
    if V.is_train(key):
        return TrainMotion([tuple(q) for q in route["pts"]], V.TRAINS[key], v_max=p["v_max_kmh"] / 3.6,
                           stop_s=p["stop_s"], accel=p["accel"])
    return CarMotion([tuple(q) for q in route["pts"]], [tuple(q) for q in route.get("pts_back") or []],
                     v_max=p["v_max_kmh"] / 3.6, stop_s=p["stop_s"], accel=p["accel"])


def _accel(v: float, v_max: float = V_MAX, a0: float = A0) -> float:
    return a0 * (1.0 - 0.5 * min(v, v_max) / v_max)


def _xy(pts):
    """Точки (шир, долг) -> метры (восток, север) от первой (на маршрут в десятки км -- точности хватает)."""
    la0, lo0 = pts[0]
    kx = 111320.0 * math.cos(math.radians(la0))
    return [((lo - lo0) * kx, (la - la0) * 110540.0) for la, lo in pts], (la0, lo0, kx)


def _resample(xy, step):
    """Ломаная -> точки через step метров (последняя -- конец) и их расстояния от начала."""
    cum = [0.0]
    for (x0, y0), (x1, y1) in zip(xy, xy[1:]):
        cum.append(cum[-1] + math.hypot(x1 - x0, y1 - y0))
    total = cum[-1]
    n = max(1, int(math.ceil(total / step)))
    s_out, p_out = [], []
    j = 0
    for i in range(n + 1):
        s = min(total, i * total / n)
        while j < len(cum) - 2 and cum[j + 1] < s:
            j += 1
        seg = cum[j + 1] - cum[j]
        f = 0.0 if seg <= 0 else (s - cum[j]) / seg
        p_out.append((xy[j][0] + f * (xy[j + 1][0] - xy[j][0]), xy[j][1] + f * (xy[j + 1][1] - xy[j][1])))
        s_out.append(s)
    return s_out, p_out


def _profile(s, vcap, v_max=V_MAX, a0=A0, a_brake=A_BRAKE):
    """Скорости в точках s: разгон с 0, торможение до 0, не выше vcap. -> (скорости, времена прихода)."""
    n = len(s)
    v = [0.0] * n
    for i in range(1, n):                                            # вперёд: разгон
        ds = s[i] - s[i - 1]
        v[i] = min(vcap[i], math.sqrt(v[i - 1] ** 2 + 2.0 * _accel(v[i - 1], v_max, a0) * ds))
    v[-1] = 0.0
    for i in range(n - 2, -1, -1):                                   # назад: торможение
        ds = s[i + 1] - s[i]
        v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2.0 * a_brake * ds))
    v[0] = 0.0
    t = [0.0] * n
    for i in range(1, n):
        ds = s[i] - s[i - 1]
        vm = 0.5 * (v[i] + v[i - 1])
        t[i] = t[i - 1] + (ds / vm if vm > 1e-6 else 0.0)
    return v, t


LANE_M = 1.75             # своя полоса: правее оси дороги по ходу движения
TURN_S = 8.0              # разворот на стоянке (на месте, плавно), посередине стоянки


class _Path:
    """Один путь (туда или обратно) в метрах от общей точки: точки через STEP_M, курс, профиль скорости."""

    def __init__(self, xy, v_max=V_MAX, accel=A_BRAKE, lane=LANE_M):
        self.lane = lane
        self.s, self.p = _resample(xy, STEP_M)
        self.length = self.s[-1]
        n = len(self.s)
        hd = []
        for i in range(n):
            a, b = self.p[max(0, i - 1)], self.p[min(n - 1, i + 1)]
            hd.append(math.atan2(b[0] - a[0], b[1] - a[1]))
        self.hd = hd
        w = max(1, int(round(CURVE_WIN_M / STEP_M / 2)))
        vcap = []
        for i in range(n):
            i0, i1 = max(0, i - w), min(n - 1, i + w)
            d = (hd[i1] - hd[i0] + math.pi) % (2 * math.pi) - math.pi
            L = self.s[i1] - self.s[i0]
            k = abs(d) / L if L > 0 else 0.0
            vcap.append(v_max if k < 1e-6 else max(min(V_CURVE_MIN, v_max), min(v_max, math.sqrt(A_LAT / k))))
        self.v, self.t = _profile(self.s, vcap, v_max, accel * A0 / A_BRAKE, accel)   # разгон с места -- в той же доле
        self.trip = self.t[-1]

    def at_s(self, s_val):
        """-> (восток, север) на своей полосе, курс (рад)."""
        i = min(max(bisect.bisect_left(self.s, s_val), 1), len(self.s) - 1)
        s0, s1 = self.s[i - 1], self.s[i]
        f = 0.0 if s1 <= s0 else (s_val - s0) / (s1 - s0)
        x = self.p[i - 1][0] + f * (self.p[i][0] - self.p[i - 1][0])
        y = self.p[i - 1][1] + f * (self.p[i][1] - self.p[i - 1][1])
        h = self.hd[i - 1] if f < 0.5 else self.hd[i]
        return (x + self.lane * math.cos(h), y - self.lane * math.sin(h)), h

    def s_at_t(self, t):
        i = min(max(bisect.bisect_left(self.t, t), 1), len(self.t) - 1)
        t0, t1 = self.t[i - 1], self.t[i]
        f = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
        return self.s[i - 1] + f * (self.s[i] - self.s[i - 1]), self.v[i - 1] + f * (self.v[i] - self.v[i - 1])

    def at_t(self, t):
        s, v = self.s_at_t(t)
        return self.at_s(s), v

    def trailer_heading(self, s, wb):
        """Курс прицепа (рад), когда сцепка в s: от точки пути на wb позади к сцепке (прицеп идёт по следу тягача).
        В начале пути (s < wb) -- курс пути: прицеп ещё «на развороте» стоянки."""
        (x1, y1), h = self.at_s(s)
        if s < wb:
            return h
        (x0, y0), _h = self.at_s(s - wb)
        return math.atan2(x1 - x0, y1 - y0)


def _turn(h0, h1):
    """Поворот курса h0 -> h1 (рад): разворот -- влево (против часовой, как на дороге с правосторонним движением);
    небольшой -- кратчайшим путём."""
    d = (h1 - h0) % (2 * math.pi)
    if math.pi / 2 < d < 3 * math.pi / 2:
        return d - 2 * math.pi
    return d if d <= math.pi else d - 2 * math.pi


class CarMotion:
    """Маршрут -> положение машины во времени: pose(t) -> (шир, долг, курс носа, скорость км/ч, этап).
    10.12.2026: машина с передом и задом -- едет носом вперёд по своей полосе, обратно -- своим путём (pts_back; нет --
    тот же наоборот), на стоянке разворачивается."""

    def __init__(self, pts: List[Tuple[float, float]], pts_back: Optional[List[Tuple[float, float]]] = None,
                 v_max: float = V_MAX, stop_s: float = STOP_S, accel: float = A_BRAKE):
        if len(pts) < 2:
            raise ValueError("маршрут из одной точки")
        self.pts = [tuple(p) for p in pts]                           # исходные точки (линии на карте)
        back = [tuple(p) for p in pts_back] if pts_back and len(pts_back) >= 2 else self.pts[::-1]
        self.pts_back = back
        self.la0, self.lo0 = self.pts[0]
        self.kx = 111320.0 * math.cos(math.radians(self.la0))
        to_xy = lambda P: [((lo - self.lo0) * self.kx, (la - self.la0) * 110540.0) for la, lo in P]
        self.stop_s = max(0.0, float(stop_s))
        self.turn_s = min(TURN_S, self.stop_s)                       # стоянка короче разворота -- разворот быстрее
        self.ab, self.ba = _Path(to_xy(self.pts), v_max, accel), _Path(to_xy(back), v_max, accel)
        self.length, self.length_back = self.ab.length, self.ba.length
        self.trip_ab, self.trip_ba = self.ab.trip, self.ba.trip
        self.cycle = self.trip_ab + self.stop_s + self.trip_ba + self.stop_s

    def _ll(self, xy):
        return self.la0 + xy[1] / 110540.0, self.lo0 + xy[0] / self.kx

    def _stop(self, t, arrive, leave):
        """Стоянка: стоит, посередине -- разворот за TURN_S (место плавно переходит на полосу отъезда)."""
        (p0, h0), (p1, h1) = arrive, leave
        t_a = (self.stop_s - self.turn_s) / 2.0
        f = min(1.0, max(0.0, (t - t_a) / self.turn_s)) if self.turn_s > 0 else 1.0
        f = f * f * (3 - 2 * f)                                      # плавно трогается и останавливается
        x, y = p0[0] + f * (p1[0] - p0[0]), p0[1] + f * (p1[1] - p0[1])
        return (x, y), h0 + f * _turn(h0, h1)

    def pose_ex(self, t: Optional[float], wb: float = 0.0):
        """Как pose, плюс курс прицепа (°): тягач с полуприцепом (wb -- сцепка -> задние оси прицепа). На стоянке и при
        wb = 0 -- курс машины."""
        la, lo, hd, v, phase = self.pose(t)
        thd = hd
        if wb > 0 and t is not None and t >= 0:
            tt = t % self.cycle
            if tt < self.trip_ab:
                thd = math.degrees(self.ab.trailer_heading(self.ab.s_at_t(tt)[0], wb)) % 360.0
            elif self.trip_ab + self.stop_s <= tt < self.trip_ab + self.stop_s + self.trip_ba:
                thd = math.degrees(self.ba.trailer_heading(self.ba.s_at_t(tt - self.trip_ab - self.stop_s)[0], wb)) % 360.0
        return la, lo, hd, v, phase, thd

    def pose(self, t: Optional[float]):
        """t -- секунды с запуска SITL (None -- SITL не запущен: стоит в А носом к Б)."""
        if t is None or t < 0:
            xy, h = self.ab.at_s(0.0)
            phase, v = "A", 0.0
        else:
            t = t % self.cycle
            if t < self.trip_ab:
                (xy, h), v = self.ab.at_t(t)
                phase = "AB"
            elif t < self.trip_ab + self.stop_s:
                xy, h = self._stop(t - self.trip_ab, self.ab.at_s(self.ab.length), self.ba.at_s(0.0))
                phase, v = "B", 0.0
            elif t < self.trip_ab + self.stop_s + self.trip_ba:
                (xy, h), v = self.ba.at_t(t - self.trip_ab - self.stop_s)
                phase = "BA"
            else:
                xy, h = self._stop(t - self.trip_ab - self.stop_s - self.trip_ba, self.ba.at_s(self.ba.length), self.ab.at_s(0.0))
                phase, v = "A", 0.0
        la, lo = self._ll(xy)
        return la, lo, math.degrees(h) % 360.0, v * 3.6, phase


class TrainMotion:
    """«Електричка» (18.12.2026): состав по путям. Голова идёт от A (весь состав уже на пути: голова -- в длине состава от
    начала) до Б, стоянка, обратно по той же колее -- впереди другой головной вагон (поезд не разворачивается). Вагоны
    одной длины с зазором; вагон стоит на двух тележках по оси пути: его центр -- середина между ними, курс -- по ним.
    pose(t) -- первого (физически) вагона, как у машины; cars(t) -- все вагоны [(шир, долг, курс°)]: курс -- «вперёд»
    вагона (к Б), на пути назад он едет задом."""

    def __init__(self, pts, spec, v_max: float = V_MAX, stop_s: float = STOP_S, accel: float = A_BRAKE):
        if len(pts) < 2:
            raise ValueError("маршрут из одной точки")
        self.pts = [tuple(p) for p in pts]
        self.pts_back = self.pts[::-1]
        self.n, self.car, self.gap, self.bog = int(spec["cars"]), float(spec["car_m"]), float(spec["gap_m"]), float(spec["bogie_m"])
        self.train_m = self.n * self.car + (self.n - 1) * self.gap
        self.la0, self.lo0 = self.pts[0]
        self.kx = 111320.0 * math.cos(math.radians(self.la0))
        xy = [((lo - self.lo0) * self.kx, (la - self.la0) * 110540.0) for la, lo in self.pts]
        self.path = _Path(xy, v_max, accel, lane=0.0)                # геометрия: по оси пути (своей полосы нет)
        self.length = self.length_back = self.path.length
        run = max(self.length - self.train_m, STEP_M)                # путь головы: от длины состава до конца
        k = max(1, int(math.ceil(run / STEP_M)))
        self.s_run = [self.train_m + run * i / k for i in range(k + 1)]
        vcap = [self._vcap(x, v_max) for x in self.s_run]
        rel = [x - self.s_run[0] for x in self.s_run]
        self.v_run, self.t_run = _profile(rel, vcap, v_max, accel * A0 / A_BRAKE, accel)
        self.trip_ab = self.trip_ba = self.t_run[-1]
        self.stop_s = max(0.0, float(stop_s))
        self.cycle = 2.0 * (self.trip_ab + self.stop_s)

    def _vcap(self, s_val, v_max):
        """Предел скорости в точке пути (повороты) -- по кривизне, как у машины."""
        p = self.path
        i = min(max(bisect.bisect_left(p.s, s_val), 0), len(p.s) - 1)
        w = max(1, int(round(CURVE_WIN_M / STEP_M / 2)))
        i0, i1 = max(0, i - w), min(len(p.s) - 1, i + w)
        d = (p.hd[i1] - p.hd[i0] + math.pi) % (2 * math.pi) - math.pi
        L = p.s[i1] - p.s[i0]
        kk = abs(d) / L if L > 0 else 0.0
        return v_max if kk < 1e-6 else max(min(V_CURVE_MIN, v_max), min(v_max, math.sqrt(A_LAT / kk)))

    def _head_s(self, t):
        """(s головы по ходу текущего рейса, скорость м/с, рейс "AB"/"BA"/"A"/"B")."""
        if t is None or t < 0:
            return self.s_run[0], 0.0, "A"
        t = t % self.cycle
        if t < self.trip_ab:
            leg, tt = "AB", t
        elif t < self.trip_ab + self.stop_s:
            return self.s_run[-1], 0.0, "B"
        elif t < 2 * self.trip_ab + self.stop_s:
            leg, tt = "BA", t - self.trip_ab - self.stop_s
        else:
            return self.s_run[0], 0.0, "A"
        i = min(max(bisect.bisect_left(self.t_run, tt), 1), len(self.t_run) - 1)
        t0, t1 = self.t_run[i - 1], self.t_run[i]
        f = 0.0 if t1 <= t0 else (tt - t0) / (t1 - t0)
        s = self.s_run[i - 1] + f * (self.s_run[i] - self.s_run[i - 1])
        v = self.v_run[i - 1] + f * (self.v_run[i] - self.v_run[i - 1])
        return s, v, leg

    def cars(self, t):
        """[(шир, долг, курс°)] вагонов от первого (головной у А) до последнего; курс -- «вперёд» вагона, к Б."""
        s, _v, leg = self._head_s(t)
        if leg == "BA":                                          # к А впереди последний вагон: s -- его нос от Б,
            s = self.length - s + self.train_m                      # нос первого вагона (у Б) -- на длину состава дальше
        # s -- нос первого вагона (сторона Б) в координатах пути А -> Б
        out = []
        for k in range(self.n):
            c = s - self.car / 2.0 - k * (self.car + self.gap)
            (x1, y1), _h1 = self.path.at_s(min(max(c + self.bog, 0.0), self.length))
            (x0, y0), _h0 = self.path.at_s(min(max(c - self.bog, 0.0), self.length))
            la, lo = self.la0 + (y0 + y1) / 2 / 110540.0, self.lo0 + (x0 + x1) / 2 / self.kx
            out.append((la, lo, math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360.0))
        return out

    def pose(self, t):
        """Как у машины: (шир, долг, курс, скорость км/ч, этап) -- первого вагона."""
        _s, v, leg = self._head_s(t)
        la, lo, hd = self.cars(t)[0]
        return la, lo, hd, v * 3.6, leg

    def pose_ex(self, t, wb: float = 0.0):
        la, lo, hd, v, phase = self.pose(t)
        return la, lo, hd, v, phase, hd

    def train_pose(self, t):
        """Поза для камеры: (шир, долг, курс, курс) первого вагона, затем (шир, долг, курс) остальных -- плоский кортеж."""
        cars = self.cars(t)
        out = [cars[0][0], cars[0][1], cars[0][2], cars[0][2]]
        for c in cars[1:]:
            out.extend(c)
        return tuple(out)
