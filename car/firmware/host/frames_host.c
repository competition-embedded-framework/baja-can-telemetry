/* frames_host.c -- run baja_frames.c on the PC and print every frame over a
 * ten-minute lap, one line per frame:  t id dlc b0 b1 ...
 * Driven by frames_selfcheck.py; not part of the STM32 build. */
#include <stdio.h>
#include "baja_frames.h"

static const uint16_t ids[] = {
    BF_ID_ENGINE_STATUS, BF_ID_WHEEL_SPEED, BF_ID_IMU_ACCEL, BF_ID_BRAKE_PRESSURE,
    BF_ID_IMU_GYRO, BF_ID_BATTERY, BF_ID_DIAGNOSTICS,
};

int main(void)
{
    bf_scene_t s;
    bf_frame_t f;
    for (int i = 0; i <= 1600; i++) {
        float t = (float)i * 0.371f;                 /* 0 .. ~594 s */
        bf_scene(t, &s);
        for (unsigned k = 0; k < sizeof ids / sizeof ids[0]; k++) {
            if (bf_build(ids[k], t, &s, (uint32_t)t, &f) != 0) return 2;
            printf("%.6f %u %u", (double)t, (unsigned)f.id, (unsigned)f.dlc);
            for (unsigned j = 0; j < f.dlc; j++) printf(" %02X", f.data[j]);
            printf("\n");
        }
    }
    return 0;
}
