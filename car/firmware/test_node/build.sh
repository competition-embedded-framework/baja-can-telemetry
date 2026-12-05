#!/bin/bash
# build.sh -- compila os nós de teste do MOD-04 fora da IDE (Git Bash, Windows).
#
#   bash build.sh            -> build/MOD04_NosTeste.{elf,bin,map} + tamanho
#
# Usa o compilador que vem com o STM32CubeIDE 1.15.1. Os arquivos da HAL e o
# startup são os do projeto (cópia do CAN_F103_teste). O projeto continua
# abrindo no CubeIDE; este script só evita depender da IDE para compilar.
set -euo pipefail
cd "$(dirname "$0")"

GCCBIN=${GCCBIN:-/c/ST/STM32CubeIDE_1.15.1/STM32CubeIDE/plugins/com.st.stm32cube.ide.mcu.externaltools.gnu-tools-for-stm32.12.3.rel1.win32_1.0.100.202403111256/tools/bin}
CC="$GCCBIN/arm-none-eabi-gcc"
OBJCOPY="$GCCBIN/arm-none-eabi-objcopy"
SIZE="$GCCBIN/arm-none-eabi-size"
OUT=build
NAME=MOD04_NosTeste

ARCH="-mcpu=cortex-m3 -mthumb -mfloat-abi=soft"
DEFS="-DUSE_HAL_DRIVER -DSTM32F103xB"
INCS="-ICore/Inc -IDrivers/STM32F1xx_HAL_Driver/Inc -IDrivers/STM32F1xx_HAL_Driver/Inc/Legacy -IDrivers/CMSIS/Device/ST/STM32F1xx/Include -IDrivers/CMSIS/Include"
CFLAGS="$ARCH $DEFS $INCS -Os -g3 -std=gnu11 -ffunction-sections -fdata-sections -Wall"
STRICT="-Wextra -Wshadow -Wdouble-promotion -Werror"     # só para o código novo

rm -rf "$OUT"; mkdir -p "$OUT"
objs=()
for f in Core/Src/*.c Drivers/STM32F1xx_HAL_Driver/Src/*.c; do
  o="$OUT/$(basename "${f%.c}").o"
  extra=""
  [ "$(basename "$f")" = "test_node.c" ] && extra="$STRICT"
  "$CC" $CFLAGS $extra -c "$f" -o "$o"
  objs+=("$o")
done
"$CC" $ARCH -x assembler-with-cpp -c Core/Startup/startup_stm32f103c8tx.s -o "$OUT/startup.o"
objs+=("$OUT/startup.o")

"$CC" $ARCH -T STM32F103C8TX_FLASH.ld --specs=nano.specs --specs=nosys.specs \
  -Wl,--gc-sections -Wl,-Map="$OUT/$NAME.map" -Wl,--print-memory-usage -Wl,--no-warn-rwx-segments \
  "${objs[@]}" -lm -o "$OUT/$NAME.elf"
"$OBJCOPY" -O binary "$OUT/$NAME.elf" "$OUT/$NAME.bin"
"$SIZE" "$OUT/$NAME.elf"
echo "ok: $OUT/$NAME.bin ($(wc -c < "$OUT/$NAME.bin") bytes)"
