#!/bin/sh
set -eu
if [ "$(id -u)" = 0 ]; then
  exec setpriv --reuid=65534 --regid=65534 --clear-groups --bounding-set=-all --inh-caps=-all --ambient-caps=-all --no-new-privs /bin/sh "$0"
fi
# Check the privileges of this serving process, including on hosts that grant
# capabilities to processes launched with a non-root image USER.
grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
grep -Eq '^CapBnd:[[:space:]]+0+$' /proc/self/status
grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
test ! -w /empty
test ! -w /journal/config/journal.json
if touch /journal/.startup-write-check 2>/dev/null; then
  echo 'Reader refused a writable fixture.' >&2
  exit 1
fi
core=/opt/solstone/bin/solstone-core
# Freeze the process clock on the reader's clock. An @ start-at would walk
# out of the 30-second device window while this process stays up.
if ldd "$core" 2>/dev/null | grep -Eq 'libc\.so'; then
  lib=
  for candidate in \
    /usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1 \
    /usr/lib/faketime/libfaketime.so.1
  do
    if [ -f "$candidate" ]; then
      lib=$candidate
      break
    fi
  done
  if [ -z "$lib" ]; then
    echo 'Reader clock preload is missing.' >&2
    exit 1
  fi
  export LD_PRELOAD="$lib"
  export FAKETIME='2025-12-31 22:00:00'
  export FAKETIME_DONT_FAKE_MONOTONIC=1
fi
exec "$core" convey --read-only --journal /journal --bind 0.0.0.0 --port 8080 --clock 2025-12-31T22:00:00Z --allow-host read.williams-journal.org
