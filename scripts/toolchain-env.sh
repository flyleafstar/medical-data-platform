#!/usr/bin/env bash
# Source from scripts; uses project-local tools when available.
PILOT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -x "$PILOT_ROOT/.tools/jdk/Contents/Home/bin/java" ]; then
  export JAVA_HOME="$PILOT_ROOT/.tools/jdk/Contents/Home"
elif [ -x "$PILOT_ROOT/.tools/jdk/bin/java" ]; then
  export JAVA_HOME="$PILOT_ROOT/.tools/jdk"
fi
if [ -n "${JAVA_HOME:-}" ]; then
  export PATH="$JAVA_HOME/bin:$PATH"
fi
if [ -x "$PILOT_ROOT/.tools/maven/bin/mvn" ]; then
  export PATH="$PILOT_ROOT/.tools/maven/bin:$PATH"
fi
