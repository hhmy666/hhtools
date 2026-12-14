#!/bin/zsh
set -eu
TOOL_DIR="${0:A:h}"
cd -- "$TOOL_DIR"
export PYTHONDONTWRITEBYTECODE=1

# 双击时 PATH 可能只有系统目录。优先使用指定解释器和推荐的 3.13。
min_minor=9
typeset -aU candidates fallback dirs
candidates=()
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

if ! "$PYTHON_BIN" -c 'import pandas, numpy' >/dev/null 2>&1; then
  VENV_DIR="$TOOL_DIR/.venv"
  VENV_PYTHON="$VENV_DIR/bin/python"
  if ! "$VENV_PYTHON" -c 'import sys, pandas, numpy; sys.exit(sys.version_info < (3, int(sys.argv[1])))' "$min_minor" >/dev/null 2>&1; then
    echo "首次启动正在准备分析环境，请保持网络连接。"
    if ! "$PYTHON_BIN" -m venv "$VENV_DIR" ||
       ! "$VENV_PYTHON" -m pip install -r "$TOOL_DIR/scripts/requirements.txt"; then
      echo "分析依赖安装失败。请检查网络和 Python 安装，再双击启动器重试。"
      read "?按回车关闭窗口..."
      exit 1
    fi
  fi
  PYTHON_BIN="$VENV_PYTHON"
fi

print -r -- "当前运行环境：$("$PYTHON_BIN" -I -S --version)（$PYTHON_BIN）"
exec "$PYTHON_BIN" "$TOOL_DIR/scripts/app.py" --open
