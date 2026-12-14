#!/bin/zsh
set -eu
cd -- "${0:A:h}"
# Finder may omit Homebrew from PATH. Versioned installs can lack a python3 link.
for runtime in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 \
    /opt/homebrew/bin/python3.<->(NOn) /usr/local/bin/python3.<->(NOn); do
  if command -v "$runtime" >/dev/null 2>&1 && "$runtime" -I -S -c 'import sys; sys.exit(sys.version_info < (3,10))' 2>/dev/null; then
    exec "$runtime" -E -S -Bu scripts/server.py --open
  fi
done
print -u2 '启动需要 Python 3.10 或更高版本。安装后重新双击本启动器。'
exit 1
