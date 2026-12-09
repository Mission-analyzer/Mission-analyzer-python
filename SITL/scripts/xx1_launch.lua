--[[
  xx1_launch.lua -- старт XX-1 "после выстрела пиропатрона" в ArduPlane SITL.

  Реальный XX-1 стартует пиропатроном (~45 град): за ~2 с он разгоняется до ~37 м/с и
  выбрасывается на ~30 м. Собственной тяги SITL для такого разгона у модели нет (на земле
  SITL добавляет торможение 0.3*v), поэтому выстрел не моделируется: при постановке на
  охрану борт сразу ставится в воздух в состоянии "после выстрела".

  Метод тот же, что в официальном примере ArduPilot libraries/AP_Scripting/examples/
  sim_arming_pos.lua: sim:set_pose() при переходе в состояние "заармлен". Параметры здесь
  не SIM_APOS_*, а константы ниже -- параметры, создаваемые скриптом, не могут быть заданы
  в файле параметров по умолчанию (их ещё нет в момент его загрузки).

  Состояние выбрано по реальному полёту (tlog 2025-12-29), момент ~2 с после выстрела:
  высота ~28 м, скорость вдоль земли ~37 м/с, вертикальная ~+9 м/с.

  ТРЕБУЕТ в параметрах (есть в xx1.parm): SCR_ENABLE=1, AHRS_EKF_TYPE=10, EK3_ENABLE=0.
  Без AHRS от симулятора фильтр навигации видит скачок позиции и скорости.
  Положить файл в папку SITL/scripts/ (рядом с ArduPlane.elf).
--]]

-- ===== состояние после выстрела (при необходимости править здесь) =====
local LAUNCH_ALT_M     = 30.0   -- высота над точкой постановки на охрану, м
local LAUNCH_SPEED_MS  = 38.0   -- скорость вдоль траектории (относительно земли), м/с
local LAUNCH_PATH_DEG  = 9.0    -- угол траектории к горизонту, град
local LAUNCH_PITCH_DEG = 12.0   -- тангаж, град (на угол атаки ~3 град больше угла траектории)
local LAUNCH_MODE      = 10     -- режим после старта: 10 = AUTO
local FALLBACK_MODE    = 5      -- если AUTO не включился (нет миссии): 5 = FBWA
local MAX_ARM_ALT_M    = 3.0    -- срабатывать только на земле (не при повторном arm в воздухе)

local launched = false          -- уже поставили борт в воздух для текущей постановки на охрану

local function launch()
    local loc = ahrs:get_location()
    if not loc then
        return false                       -- позиции ещё нет -- попробуем в следующем цикле
    end

    local pitch = math.rad(LAUNCH_PITCH_DEG)
    local yaw = ahrs:get_yaw_rad()         -- курс берём текущий: борт летит туда, куда смотрел на старте
    local gamma = math.rad(LAUNCH_PATH_DEG)

    local quat = Quaternion()
    quat:from_euler(0.0, pitch, yaw)

    -- set_pose принимает скорость в ЗЕМНОЙ системе NED (север, восток, вниз)
    local vel = Vector3f()
    vel:x(LAUNCH_SPEED_MS * math.cos(gamma) * math.cos(yaw))
    vel:y(LAUNCH_SPEED_MS * math.cos(gamma) * math.sin(yaw))
    vel:z(-LAUNCH_SPEED_MS * math.sin(gamma))

    loc:alt(loc:alt() + math.floor(LAUNCH_ALT_M * 100.0 + 0.5))   -- высота в сантиметрах

    local gyro = Vector3f()                -- угловая скорость 0

    if not sim:set_pose(0, loc, quat, vel, gyro) then
        gcs:send_text(4, "XX-1 launch: sim:set_pose failed")
        return true                        -- не повторяем бесконечно
    end
    gcs:send_text(6, string.format("XX-1 launch: %.0f m, %.0f m/s", LAUNCH_ALT_M, LAUNCH_SPEED_MS))

    if not vehicle:set_mode(LAUNCH_MODE) then
        vehicle:set_mode(FALLBACK_MODE)
    end
    return true
end

local function update()
    if not arming:is_armed() then
        launched = false                   -- следующая постановка на охрану снова запустит борт
        return update, 100
    end
    if launched then
        return update, 100
    end

    local d = ahrs:get_relative_position_D_home()    -- вниз, м; на земле ~0
    if d and d < -MAX_ARM_ALT_M then
        launched = true                    -- уже в воздухе: ничего не трогаем
        return update, 100
    end

    if launch() then
        launched = true
    end
    return update, 100
end

gcs:send_text(6, "XX-1 launch script loaded")
return update, 1000
