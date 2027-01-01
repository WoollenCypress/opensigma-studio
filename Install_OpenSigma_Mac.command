#!/bin/bash
cd "$(dirname "$0")"

PYTHON=""
for candidate in /opt/anaconda3/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 2>/dev/null)"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
        PYTHON="$candidate"
        break
    fi
done

if [ -z "$PYTHON" ]; then
    echo "ERROR: Python 3 was not found on this Mac."
    echo "Please install Python 3 from https://www.python.org/downloads/ or use flash.html in Chrome/Edge."
    read -r -p "Press Enter to close..."
    exit 1
fi

"$PYTHON" "$(dirname "$0")/install_opensigma.py"
