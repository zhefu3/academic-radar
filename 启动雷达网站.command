#!/bin/bash
# 学术机会雷达 · 一键启动本地网站（双击即用）
# 双击本文件 → Terminal 里启动 radar.py serve（仅 127.0.0.1）→ 自动开浏览器。
# 终端窗口保持打开显示日志；关窗 / Ctrl-C 即停服务。
# 说明：serve 只是"用时开、关窗即停"的展示层，不影响后台每晚 3:47 的自动数据更新。
# 路径由脚本自身位置推导，可随项目目录整体移动。

set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
PORT=8787
URL="http://127.0.0.1:${PORT}"

cd "$DIR" || { echo "无法进入项目目录: $DIR"; exit 1; }

echo "============================================================"
echo " 学术机会雷达 · 本地网站启动器"
echo " 项目目录：$DIR"
echo " 访问地址：$URL （仅本机可访问，未对公网监听）"
echo "============================================================"

# 端口已被占用（服务已在跑）→ 直接开浏览器，不再起第二个，不报错
if lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
  echo "检测到 ${PORT} 端口已在运行——服务已启动，直接打开浏览器。"
  open "$URL"
  echo "（本窗口可关闭；服务在原来那个终端窗口里，去那里 Ctrl-C 才停）"
  exit 0
fi

# 激活 .venv（有则激活；无论如何都用 .venv/bin/python 直呼，双保险）
if [ -f "$DIR/.venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  source "$DIR/.venv/bin/activate"
  PY="$DIR/.venv/bin/python"
else
  echo "未找到 .venv，改用系统 python3（若缺依赖请先建 venv，见 README 安装段）。"
  PY="python3"
fi

# 后台等端口起来后自动开浏览器（最多约 6 秒）；服务在前台跑显示日志
(
  for _ in $(seq 1 20); do
    if lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
      open "$URL"
      break
    fi
    sleep 0.3
  done
) &

echo "启动服务中…（Ctrl-C 或关闭本窗口即停止）"
echo
# 前台运行；exec 让 Ctrl-C / 关窗直接终止服务，不留孤儿进程
exec "$PY" radar.py serve --port ${PORT}
