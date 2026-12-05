#!/bin/sh
set -eu
umask 077
export DISPLAY=:99
xvfb_pid=''
vnc_pid=''
web_pid=''
browser_pid=''
trap 'kill $browser_pid $web_pid $vnc_pid $xvfb_pid 2>/dev/null || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
xvfb_pid=$!
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if [ -S /tmp/.X11-unix/X99 ]; then
        break
    fi
    sleep 1
done
if [ ! -S /tmp/.X11-unix/X99 ]; then
    echo "The login display could not start." >&2
    exit 1
fi

x11vnc -display "$DISPLAY" -localhost -nopw -forever -rfbport 5900 &
vnc_pid=$!
websockify --web=/usr/share/novnc 6080 127.0.0.1:5900 &
web_pid=$!

profile=${NOTEBOOKLM_PROFILE:-personal}
browser_profile="/state/notebooklm/chrome-profiles/$profile"
mkdir -p "$browser_profile"
"${NLM_BROWSER_PATH:-/usr/local/bin/podlodka-chromium}" \
    --user-data-dir="$browser_profile" --remote-debugging-address=127.0.0.1 --remote-debugging-port=18800 \
    --no-first-run --no-default-browser-check --disable-gpu --start-maximized https://notebook.google.com/ &
browser_pid=$!

python - <<'PY'
from time import sleep
from urllib.request import urlopen

for _ in range(20):
    try:
        with urlopen('http://127.0.0.1:18800/json/version', timeout=1):
            break
    except OSError:
        sleep(1)
else:
    raise SystemExit('The login browser could not start.')
PY

echo "Open http://localhost:6080/vnc.html?autoconnect=1 through the SSH tunnel."
echo "The browser stays open while the NotebookLM client waits for Google sign-in."
# Keep the same browser and in-progress Google sign-in across the CLI's five-minute attempts.
deadline=$(($(date +%s) + 2700))
while [ "$(date +%s)" -lt "$deadline" ] && kill -0 "$browser_pid" 2>/dev/null; do
    if nlm login --provider openclaw --cdp-url http://127.0.0.1:18800 --profile "$profile" --storage file; then
        nlm login --check --profile "$profile"
        exit
    fi
    sleep 5
done
echo 'NotebookLM sign-in window closed before authorization completed.' >&2
exit 1
