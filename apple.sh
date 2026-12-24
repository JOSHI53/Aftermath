#!/bin/sh
# How does Apple's own Python start, and does it keep its compiled library?
cd "$(dirname "$0")"
cat > /tmp/t.py <<'PY'
import subprocess, sys, time, json, os, tempfile
label, argv = sys.argv[1], sys.argv[2:]
data = json.dumps({"hook_event_name": "PreToolUse", "session_id": "speed", "cwd": "/tmp", "tool_name": "Bash", "tool_use_id": "x", "tool_input": {"command": os.environ.get("CMD", "npm test")}}).encode()
env = dict(os.environ, AFTERMATH_HOME=os.environ.get("AH") or tempfile.mkdtemp())
times = []
for _ in range(9):
    began = time.perf_counter(); done = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env); times.append((time.perf_counter() - began) * 1000)
print("%-64s first %6.1f  median of the rest %6.1f  min %6.1f  exit %s %s" % (label, times[0], sorted(times[1:])[4], min(times), done.returncode, done.stderr.decode()[-200:].strip()), flush=True)
PY
T="/usr/local/bin/python3 /tmp/t.py"; [ -x /opt/homebrew/bin/python3 ] && T="/opt/homebrew/bin/python3 /tmp/t.py"
sysctl -n machdep.cpu.brand_string; sw_vers | tr '\n' ' '; echo; xcode-select -p; ls -l /var/db/xcode_select_link; csrutil status
echo "== the launcher as it is now"
export AH=$(mktemp -d)
CMD="git status" $T "launcher, git status" ./scripts/aftermath hook PreToolUse
$T "launcher, npm test, before" ./scripts/aftermath hook PreToolUse
$T "launcher, npm test, after" ./scripts/aftermath hook PostToolUse
$T "xcode-select -p" /usr/bin/xcode-select -p
$T "sh -c :" /bin/sh -c :
$T "dash -c :" /bin/dash -c :
for p in /usr/bin/python3 /Library/Developer/CommandLineTools/usr/bin/python3 "$(xcode-select -p)/usr/bin/python3"; do
  echo "== $p"; [ -x "$p" ] || { echo "not here"; continue; }
  for flags in "" "-S" "-I" "-I -S"; do echo "  flags '$flags': $("$p" $flags -c 'import sys, json; print(sys.pycache_prefix, json.__cached__, sys.version.split()[0])')"; done
  "$p" -I -S -c 'import json, os; d = os.path.dirname(json.__file__); print("  its library:", d, "has __pycache__:", os.path.isdir(d + "/__pycache__"), "writable:", os.access(d, os.W_OK))'
  $T "  -c pass" "$p" -I -S -c pass
  $T "  hook, -I -S" "$p" -I -S scripts/start.py hook PreToolUse
  $T "  hook, -I" "$p" -I scripts/start.py hook PreToolUse
  $T "  hook, -I -S, Apple's cache folder" "$p" -I -S -X "pycache_prefix=$HOME/Library/Caches/com.apple.python" scripts/start.py hook PreToolUse
done
ls "$HOME/Library/Caches/com.apple.python" 2>/dev/null | head
echo "== doctor"; ./scripts/aftermath doctor | tail -4
echo "== a few test files, which took 71, 33 and 70 s here before"; python3 -m tests tracker docker hooks 2>&1 | tail -5
