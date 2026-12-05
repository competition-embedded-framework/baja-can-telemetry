/*
 * baja_frames.c -- baja.dbc v0.2 packing and the can_forge lap, in plain C.
 *
 * Every function here is pure: no HAL, no globals except the noise seed. See
 * baja_frames.h for why that matters, and host/frames_selfcheck.py for the
 * proof that the bytes decode to the right values.
 *
 * All v0.2 signals are byte-aligned little-endian (@1 in the DBC), so packing
 * is: clamp to the DBC range, divide by the scale, round, write LSB first.
 */
#include "baja_frames.h"

#include <math.h>
#include <string.h>

/* ------------------------------------------------------------------ noise */
/* Compile with -DBAJA_NO_NOISE to get the noiseless lap the self-check
 * compares against can_forge.py. On the car nodes the noise stays on: a
 * perfectly smooth trace hides decimation and scaling bugs. */
#ifdef BAJA_NO_NOISE
#define NOISE(sigma) (0.0f)
void bf_seed(uint32_t seed) { (void)seed; }
#else
static uint32_t rng_state = 0x2545F491u;

void bf_seed(uint32_t seed) { rng_state = seed ? seed : 0x2545F491u; }

static float urand(void)                     /* [0, 1) from a 32-bit LCG */
{
    rng_state = rng_state * 1664525u + 1013904223u;
    return (float)(rng_state >> 8) * (1.0f / 16777216.0f);
}

/* Approximately gaussian: sum of 4 uniforms, rescaled to unit variance.
 * Box-Muller needs log/sqrt/cos, expensive on a Cortex-M3 with no FPU. */
static float gauss(float sigma)
{
    return (urand() + urand() + urand() + urand() - 2.0f) * 1.7320508f * sigma;
}
#define NOISE(sigma) gauss(sigma)
#endif

/* ---------------------------------------------------------------- helpers */
static float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}

static void put_u8(uint8_t *d, float phys, float scale, float lo, float hi)
{
    long raw = lroundf(clampf(phys, lo, hi) / scale);
    if (raw < 0) raw = 0;
    if (raw > 255) raw = 255;
    d[0] = (uint8_t)raw;
}

static void put_u16(uint8_t *d, float phys, float scale, float lo, float hi)
{
    long raw = lroundf(clampf(phys, lo, hi) / scale);
    if (raw < 0) raw = 0;
    if (raw > 65535) raw = 65535;
    d[0] = (uint8_t)(raw & 0xFF);
    d[1] = (uint8_t)((raw >> 8) & 0xFF);
}

static void put_i16(uint8_t *d, float phys, float scale, float lo, float hi)
{
    long raw = lroundf(clampf(phys, lo, hi) / scale);
    if (raw < -32768) raw = -32768;
    if (raw > 32767) raw = 32767;
    uint16_t u = (uint16_t)(int16_t)raw;             /* two's complement */
    d[0] = (uint8_t)(u & 0xFF);
    d[1] = (uint8_t)((u >> 8) & 0xFF);
}

static void put_u32(uint8_t *d, uint32_t v)
{
    d[0] = (uint8_t)(v & 0xFF);
    d[1] = (uint8_t)((v >> 8) & 0xFF);
    d[2] = (uint8_t)((v >> 16) & 0xFF);
    d[3] = (uint8_t)((v >> 24) & 0xFF);
}

/* ------------------------------------------------------------------ scene */
/* Line-by-line port of scene() in car/tools/can_forge.py. If you change the
 * lap there, change it here and rerun host/frames_selfcheck.py. */
void bf_scene(float t, bf_scene_t *s)
{
    float phase = sinf(t / 9.0f);                       /* accel/brake cycle */
    float speed = 30.0f + 22.0f * phase + 4.0f * sinf(t / 2.3f);
    if (speed < 0.0f) speed = 0.0f;
    float throttle = clampf(55.0f + 45.0f * sinf(t / 9.0f + 0.3f), 0.0f, 100.0f);
    float brk = -sinf(t / 9.0f + 0.3f);
    float braking = (brk > 0.0f ? brk : 0.0f) * 90.0f;
    float steer = 180.0f * sinf(t / 6.0f) + 30.0f * sinf(t / 1.7f);
    float steer_rate = 30.0f * cosf(t / 6.0f) + 17.6f * cosf(t / 1.7f);
    float lat_g = clampf(steer / 720.0f * 1.4f * (speed / 40.0f), -1.6f, 1.6f);
    float long_g = clampf(0.25f * cosf(t / 9.0f) * (throttle > 50.0f ? 1.0f : -1.0f)
                          - braking / 300.0f, -1.5f, 1.2f);
    float shake = sinf(t * 11.0f);

    s->speed      = speed;
    s->throttle   = throttle;
    s->braking    = braking;
    s->steer      = steer;
    s->lat_g      = lat_g;
    s->long_g     = long_g;
    s->yaw_rate   = steer / 4.0f;
    s->roll_rate  = steer_rate * 0.6f + 12.0f * shake;
    s->pitch_rate = -55.0f * sinf(t / 9.0f + 0.3f) * 0.15f + 9.0f * shake;
}

/* ------------------------------------------------------------------ build */
/* Physical values: port of signals_for() in can_forge.py.
 * Layouts, scales and ranges: car/baja.dbc v0.2. */
int bf_build(uint16_t id, float t, const bf_scene_t *s, uint32_t uptime_s,
             bf_frame_t *f)
{
    memset(f, 0, sizeof *f);
    f->id = id;

    switch (id) {
    case BF_ID_ENGINE_STATUS: {          /* rpm u16 x1 [0,8000]; fuel u8 x0.5 [0,100] */
        float rpm  = 1500.0f + s->speed * 70.0f + s->throttle * 8.0f + NOISE(40.0f);
        float fuel = 85.0f - t / 90.0f;
        if (fuel < 4.0f) fuel = 4.0f;    /* never pinned at 0 in a long soak */
        f->dlc = 3;
        put_u16(&f->data[0], rpm, 1.0f, 0.0f, 8000.0f);
        put_u8(&f->data[2], fuel, 0.5f, 0.0f, 100.0f);
        return 0;
    }
    case BF_ID_WHEEL_SPEED: {            /* speed_kmh u16 x0.01 [0,150] */
        float v = s->speed + NOISE(0.4f);
        f->dlc = 2;
        put_u16(&f->data[0], v < 0.0f ? 0.0f : v, 0.01f, 0.0f, 150.0f);
        return 0;
    }
    case BF_ID_IMU_ACCEL:                /* 3 x i16 x0.001 [-16,16] g */
        f->dlc = 6;
        put_i16(&f->data[0], s->long_g + NOISE(0.03f), 0.001f, -16.0f, 16.0f);
        put_i16(&f->data[2], s->lat_g  + NOISE(0.03f), 0.001f, -16.0f, 16.0f);
        put_i16(&f->data[4], 1.0f      + NOISE(0.05f), 0.001f, -16.0f, 16.0f);
        return 0;
    case BF_ID_IMU_GYRO:                 /* 3 x i16 x0.01 [-300,300] deg/s */
        f->dlc = 6;
        put_i16(&f->data[0], s->roll_rate  + NOISE(2.0f), 0.01f, -300.0f, 300.0f);
        put_i16(&f->data[2], s->pitch_rate + NOISE(2.0f), 0.01f, -300.0f, 300.0f);
        put_i16(&f->data[4], s->yaw_rate   + NOISE(1.5f), 0.01f, -300.0f, 300.0f);
        return 0;
    case BF_ID_BRAKE_PRESSURE:           /* 2 x u16 x0.1 [0,150] bar */
        f->dlc = 4;
        put_u16(&f->data[0], s->braking + NOISE(1.0f),        0.1f, 0.0f, 150.0f);
        put_u16(&f->data[2], s->braking * 0.8f + NOISE(1.0f), 0.1f, 0.0f, 150.0f);
        return 0;
    case BF_ID_BATTERY:                  /* voltage_v u16 x0.01 [0,20] */
        f->dlc = 2;
        put_u16(&f->data[0], 13.2f + 0.3f * sinf(t / 3.0f) + NOISE(0.05f),
                0.01f, 0.0f, 20.0f);
        return 0;
    case BF_ID_DIAGNOSTICS:              /* fault_flags u32; ecu_uptime_s u32 */
        f->dlc = 8;
        /* Mostly clean; blip bit 0 every 37 s so the panel is not dead. */
        put_u32(&f->data[0], ((uint32_t)t % 37u == 0u) ? 1u : 0u);
        put_u32(&f->data[4], uptime_s);
        return 0;
    default:
        return -1;
    }
}
