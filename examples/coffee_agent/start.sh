#!/usr/bin/env bash
set -euo pipefail

example_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
repo_dir=$(cd -- "$example_dir/../.." && pwd -P)
demo_dir="$example_dir/demo/coffee-eight-stage-replay"

case "${1:-}" in
    replay|mock|live|orders) mode="$1"; shift ;;
    ""|-h|--*) mode=replay ;;
    *) printf '用法 ./examples/coffee_agent/start.sh [replay|mock|live|orders] [参数]\n' >&2; exit 2 ;;
esac

bundle="${RPENT_COFFEE_BUNDLE:-}"
if [[ -z "$bundle" && -x "$repo_dir/.rpent/coffee-bundle/run.sh" ]]; then
    bundle="$repo_dir/.rpent/coffee-bundle"
fi
if [[ -n "$bundle" ]]; then
    bundle=$(cd -- "$bundle" && pwd -P)
    export RPENT_COFFEE_BUNDLE="$bundle"
    export PATH="$bundle/runtime/bin:$PATH"
    runtime_packages=":$bundle/runtime/python-packages"
    bundled_python="$bundle/runtime/python/bin/python3.12"
else
    runtime_packages=
    bundled_python=python3
fi
python_bin="${RPENT_PYTHON:-$bundled_python}"
export PYTHONPATH="$repo_dir:$example_dir/integration:$demo_dir$runtime_packages${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1

export RPENT_DASHBOARD_PORT="${RPENT_DASHBOARD_PORT:-44080}"
export RPENT_QWEN_PORT="${RPENT_QWEN_PORT:-18077}"
base_url="${RPENT_QWEN_BASE_URL:-http://127.0.0.1:$RPENT_QWEN_PORT/v1}"
output="${RPENT_COFFEE_OUTPUT_DIR:-$repo_dir/logs/coffee-agent}"
common=(--base-url "$base_url" --port "$RPENT_DASHBOARD_PORT" --output-dir "$output"
        --review-timeout "${RPENT_REVIEW_TIMEOUT_S:-115}")

case "$mode" in
    orders) exec "$python_bin" "$example_dir/integration/live_agent.py" --list-orders "$@" ;;
    replay) command=("$python_bin" "$demo_dir/replay.py" "${common[@]}") ;;
    mock) command=("$python_bin" "$example_dir/integration/live_agent.py" "${common[@]}" --mock) ;;
    live) command=("$python_bin" "$example_dir/integration/live_agent.py" "${common[@]}") ;;
esac

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
    exec "${command[@]}" --help
fi
if [[ -n "${RPENT_QWEN_BASE_URL:-}" ]]; then
    exec "${command[@]}" "$@"
fi
if [[ -z "$bundle" || ! -x "$bundle/run.sh" ]]; then
    printf '设置 RPENT_COFFEE_BUNDLE 指向解压的部署包，或设置 RPENT_QWEN_BASE_URL 指向兼容的 Qwen 服务。\n' >&2
    exit 2
fi

"$python_bin" - "$RPENT_QWEN_PORT" <<'PY'
import socket
import sys

with socket.socket() as probe:
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", int(sys.argv[1])))
    except (OSError, ValueError) as exc:
        sys.exit(f"本地 Qwen 端口不可用：{exc}")
PY

mkdir -p "$output"
qwen_pid=
dashboard_pid=
cleanup() {
    if [[ -n "$dashboard_pid" ]]; then
        kill -TERM "$dashboard_pid" 2>/dev/null || true
        wait "$dashboard_pid" 2>/dev/null || true
    fi
    if [[ -n "$qwen_pid" ]]; then
        kill -TERM "$qwen_pid" 2>/dev/null || true
        wait "$qwen_pid" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"$bundle/run.sh" qwen > "$output/qwen-server.log" 2>&1 &
qwen_pid=$!
deadline=$((SECONDS + ${RPENT_QWEN_START_TIMEOUT_S:-180}))
while true; do
    if ! kill -0 "$qwen_pid" 2>/dev/null || (( SECONDS >= deadline )); then
        printf '本地 Qwen 启动失败，查看 %s/qwen-server.log。\n' "$output" >&2
        exit 1
    fi
    if "$python_bin" - "$base_url/models" <<'PY'
import json
import sys
from urllib.request import ProxyHandler, build_opener

try:
    with build_opener(ProxyHandler({})).open(sys.argv[1], timeout=2) as response:
        models = json.load(response)["data"]
except (OSError, KeyError, ValueError):
    sys.exit(1)
sys.exit(not any(entry["id"] == "Qwen/Qwen3.6-27B" for entry in models))
PY
    then
        break
    fi
    sleep 1
done
"${command[@]}" "$@" &
dashboard_pid=$!
wait "$dashboard_pid"
