#!/bin/zsh
set -eu
TOOL_DIR="${0:A:h}"
cd -- "$TOOL_DIR"
export PYTHONDONTWRITEBYTECODE=1

# 双击时 PATH 可能只有系统目录。优先使用指定解释器和推荐的 3.13。
min_minor=11
typeset -aU candidates fallback dirs
candidates=("${TILE_SIM_PYTHON:-}")
dirs=("$path[@]" /opt/homebrew/bin /usr/local/bin \
    /opt/homebrew/opt/python@3.<->/bin(N) /usr/local/opt/python@3.<->/bin(N) \
    /Library/Frameworks/Python.framework/Versions/3.<->/bin(N))
for dir in "$dirs[@]"; do
  [[ "$dir" == /* && "$dir" != /usr/bin ]] || continue
  candidates+=("$dir/python3.13")
  fallback+=("$dir/python3" "$dir"/python3.<->(NnOn) "$dir/python")
done
candidates+=("$fallback[@]" /usr/bin/python3)

PYTHON_BIN=""
for candidate in "$candidates[@]"; do
  [[ -n "$candidate" ]] && command -v "$candidate" >/dev/null 2>&1 || continue
  if "$candidate" -I -S -c 'import sys; sys.exit(sys.version_info < (3, int(sys.argv[1])))' "$min_minor" 2>/dev/null; then
    PYTHON_BIN="$candidate"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  print -u2 "未找到可运行的 Python 3.$min_minor 或更高版本。请安装 Python 3.13 后重新双击启动器。"
  if [[ -t 0 ]]; then read -r "?按回车关闭…"; fi
  exit 1
fi

print -r -- "当前运行环境：$("$PYTHON_BIN" -I -S --version)（$PYTHON_BIN）"
if [[ -x /usr/bin/caffeinate ]]; then
  exec /usr/bin/caffeinate -i "$PYTHON_BIN" "$TOOL_DIR/scripts/app.py" --open
fi
exec "$PYTHON_BIN" "$TOOL_DIR/scripts/app.py" --open
