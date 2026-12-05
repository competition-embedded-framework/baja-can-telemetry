/*
 * baja_frames.h -- the baja.dbc v0.2 frame layouts and the bench lap, in C.
 *
 * No HAL, no hardware: this file and baja_frames.c compile on the PC as well
 * as on the STM32, which is what lets host/frames_selfcheck.py prove the
 * packing against cantools and the lap against tools/can_forge.py.
 *
 * Keep these IDs, layouts and scale factors identical to car/baja.dbc.
 * Change the DBC -> change this file -> rerun host/frames_selfcheck.py.
 */
#ifndef BAJA_FRAMES_H
#define BAJA_FRAMES_H

#include <stdint.h>

/* Frame IDs (standard 11-bit). 258, 261 and 272 are RETIRED - never reuse. */
#define BF_ID_ENGINE_STATUS   0x100u   /* 256  POWERTRAIN  DLC 3 */
#define BF_ID_WHEEL_SPEED     0x101u   /* 257  CHASSIS     DLC 2 */
#define BF_ID_IMU_ACCEL       0x103u   /* 259  SENSORS     DLC 6 */
#define BF_ID_BRAKE_PRESSURE  0x104u   /* 260  CHASSIS     DLC 4 */
#define BF_ID_IMU_GYRO        0x106u   /* 262  SENSORS     DLC 6 */
#define BF_ID_BATTERY         0x111u   /* 273  POWERTRAIN  DLC 2 */
#define BF_ID_DIAGNOSTICS     0x112u   /* 274  TELEMETRY   DLC 8 */

/* One frame, ready for HAL_CAN_AddTxMessage. */
typedef struct {
    uint16_t id;
    uint8_t  dlc;
    uint8_t  data[8];
} bf_frame_t;

/* Latent state of the fake lap -- a line-by-line port of scene() in
 * car/tools/can_forge.py, so a dashboard fed by these nodes looks exactly
 * like one fed by the forge. `throttle` and `steer` are not on the bus; they
 * are what makes rpm, brakes, lateral g and yaw rate agree with each other. */
typedef struct {
    float speed;       /* km/h  */
    float throttle;    /* %     */
    float braking;     /* bar   */
    float steer;       /* deg   */
    float lat_g;       /* g     */
    float long_g;      /* g     */
    float yaw_rate;    /* deg/s */
    float roll_rate;   /* deg/s */
    float pitch_rate;  /* deg/s */
} bf_scene_t;

/* Seed the noise generator (give each node a different seed). */
void bf_seed(uint32_t seed);

/* Lap state at lap time t, seconds. */
void bf_scene(float t, bf_scene_t *s);

/* Build frame `id` from the lap state. `uptime_s` is used by DIAGNOSTICS only.
 * Returns 0 on success, -1 for an ID this file does not know. */
int bf_build(uint16_t id, float t, const bf_scene_t *s, uint32_t uptime_s,
             bf_frame_t *f);

#endif /* BAJA_FRAMES_H */
