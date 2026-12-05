#!/bin/sh
# The browser runs as an unprivileged user in the temporary login container.
exec /usr/bin/chromium --no-sandbox --disable-dev-shm-usage "$@"
