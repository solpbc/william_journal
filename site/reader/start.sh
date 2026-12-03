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
exec /opt/solstone/bin/solstone-core convey --read-only --journal /journal --bind 0.0.0.0 --port 8080 --clock 2025-12-31T22:00:00Z --allow-host read.williams-journal.org
