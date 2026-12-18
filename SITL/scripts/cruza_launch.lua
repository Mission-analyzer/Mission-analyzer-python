--[[
  cruza_launch.lua -- старт Heewing T2 Cruza броском с руки в SITL (Mission Analyzer).

  Когда: в AUTO -- сразу после ARM; в остальных режимах (FBWA, MANUAL...) -- после ARM, как только газ поднят
  выше половины (как в жизни: дал газ, бросил). Один бросок на одно включение ARM.

  Что: ставит борт на 2 м над точкой старта, нос вверх на 15 градусов, скорость 15 м/с по курсу и вверх на 5 градусов --
  ниже носа, как у броска рукой: угол атаки ~10 градусов, крыло держит сразу (в AUTO просадка после броска ~0.3 м).
  Скорость -- в ЗЕМНОЙ системе: sim:set_pose ждёт velocity_ef (SIM_Aircraft.cpp). 15.12.2026: раньше переводилась в
  связанную (earth_to_body) -- при курсе не 0 борт летел не по курсу (курс 280 -> 207) и сразу падал вбок.
  15 м/с -- бросок плюс поток от двух винтов: тяга SITL на малой скорости не растёт, и с реальных ~10 м/с
  броска борт в модели просел бы на ~5 м. Метод -- как в официальном примере ArduPilot sim_arming_pos.lua
  (sim:set_pose); в cruza_t2.parm для этого AHRS_EKF_TYPE=10.
--]]

local MODE_AUTO = 10
local K_THROTTLE = 70          -- SRV_Channel::k_throttle
local THROW_SPEED = 15.0       -- м/с
local THROW_HEIGHT = 2.0       -- м над точкой старта
local THROW_PITCH = 15.0       -- градусы: нос над горизонтом
local THROW_PATH = 5.0         -- градусы: куда летит борт (ниже носа на 10 -- угол атаки, как у броска с руки)

local thrown = false

-- Работаем только с моделью Cruza: у неё обычный хвост, руль высоты на канале 2 (SERVO2_FUNCTION=19, cruza_t2.parm).
-- У XX-1 там половина V-хвоста (80) -- тогда скрипт молчит и не мешает xx1_launch.lua.
local function is_cruza()
    return param:get('SERVO2_FUNCTION') == 19
end

local function throw()
    local loc = ahrs:get_location()
    if not loc then
        return false
    end
    local yaw = ahrs:get_yaw()
    loc:alt(loc:alt() + math.floor(THROW_HEIGHT * 100))

    local quat = Quaternion()
    quat:from_euler(0, math.rad(THROW_PITCH), yaw)

    local vel = Vector3f()                              -- по земле: на север/восток/вниз
    local cp = math.cos(math.rad(THROW_PATH))
    vel:x(THROW_SPEED * cp * math.cos(yaw))
    vel:y(THROW_SPEED * cp * math.sin(yaw))
    vel:z(-THROW_SPEED * math.sin(math.rad(THROW_PATH)))
    -- скорость остаётся в земной системе: sim:set_pose ждёт velocity_ef

    sim:set_pose(0, loc, quat, vel, Vector3f())
    gcs:send_text(6, "Cruza: кидок з руки")
    return true
end

local function update()
    if not is_cruza() then
        return update, 1000
    end
    if not arming:is_armed() then
        thrown = false
        return update, 50
    end
    if thrown then
        return update, 200
    end
    local thr = SRV_Channels:get_output_scaled(K_THROTTLE) or 0
    if vehicle:get_mode() == MODE_AUTO or thr > 50 then
        thrown = throw()
    end
    return update, 50
end

gcs:send_text(6, "Cruza: старт кидком з руки готовий")
return update, 1000
