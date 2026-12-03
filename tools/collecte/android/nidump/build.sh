#!/bin/bash
# Build NiDump.java -> nidump.dex and push it to the device.
# Needs a JDK (Gradle's JDK 17 under ~/.gradle/jdks works) and Android build-tools.
set -euo pipefail
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
ADB="${ADB:-$SDK/platform-tools/adb}"
SERIAL="${ANDROID_SERIAL:-127.0.0.1:6555}"
JAVAC="${JAVAC:-$(find "$HOME/.gradle/jdks" -path '*Contents/Home/bin/javac' 2>/dev/null | head -1)}"
JAVA_HOME="$(dirname "$(dirname "$JAVAC")")"
export JAVA_HOME
BT="$(ls -d "$SDK"/build-tools/* | sort -V | tail -1)"
PLATFORM="$(ls -d "$SDK"/platforms/android-3[0-9]* | sort -V | head -1)"

rm -rf build && mkdir build
"$JAVAC" --release 11 -cp "$PLATFORM/android.jar" -d build NiDump.java
"$BT/d8" --min-api 26 --lib "$PLATFORM/android.jar" --output build build/NiDump.class
mv build/classes.dex nidump.dex
[ "${NO_PUSH:-}" = 1 ] && { echo "built nidump.dex (not pushed)"; exit 0; }
"$ADB" -s "$SERIAL" push nidump.dex /data/local/tmp/nidump.dex
echo "pushed nidump.dex to $SERIAL"
