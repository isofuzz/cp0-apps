#!/bin/sh
# Build the device binary in the arm64 cp0-builder image. The source is streamed
# in and the binary streamed out, so no bind mount is needed.
# build/piano is only replaced if the compile succeeded.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$DIR/build"
COPYFILE_DISABLE=1 tar --no-mac-metadata -C "$DIR" -cf - Makefile src third_party |
  docker run --rm -i cp0-builder sh -c 'mkdir -p /m && tar -C /m -xf - && make -s -C /m cp0 >&2 && cat /m/build/piano' > "$DIR/build/piano.tmp"
if [ -s "$DIR/build/piano.tmp" ]; then mv "$DIR/build/piano.tmp" "$DIR/build/piano"; chmod +x "$DIR/build/piano"; else rm -f "$DIR/build/piano.tmp"; echo "build failed" >&2; exit 1; fi
file "$DIR/build/piano"
