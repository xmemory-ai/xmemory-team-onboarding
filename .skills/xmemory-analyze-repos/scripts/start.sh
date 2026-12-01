#!/bin/sh
# Start (or reuse) the interactive discovery session. Checks for Python first, since everything else runs on it.
# Usage: start.sh [--invocation-prefix slash|dollar] [--no-open] [REPOSITORY_URL_OR_PATH ...]
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    python=$candidate
    break
  fi
done
if [ -z "$python" ]; then
  echo "Python 3.9 or newer is required and was not found." >&2
  case "$(uname -s 2>/dev/null)" in
    Darwin) echo "Install it with 'xcode-select --install' or 'brew install python', or from https://www.python.org/downloads/, then run the skill again." >&2 ;;
    Linux) echo "Install it with your package manager (for example 'sudo apt install python3' or 'sudo dnf install python3'), then run the skill again." >&2 ;;
    *) echo "Install it from https://www.python.org/downloads/, then run the skill again." >&2 ;;
  esac
  exit 127
fi
exec "$python" "$here/session.py" start "$@"
