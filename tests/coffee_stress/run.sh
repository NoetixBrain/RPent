#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
base=examples/coffee_agent
export PYTHONPATH="$PWD:$PWD/$base/integration:$PWD/$base/demo/coffee-eight-stage-replay"
python_bin="${RPENT_PYTHON:-../RPent/.venv/bin/python}"
if [[ ! -x "$python_bin" ]]; then python_bin=python3; fi
out="${2:-logs/coffee-stress/$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$out"
run_suite() {
  timeout 420 "$python_bin" -u "tests/coffee_stress/$1.py" | tee "$out/$1.jsonl"
}
case "${1:-all}" in
  all)
    run_suite window
    run_suite load
    run_suite faults
    run_suite consistency
    run_suite isolation
    run_suite endurance
    "$python_bin" tests/coffee_stress/check.py "$out"
    ;;
  load|faults|consistency|isolation|endurance|window) run_suite "$1" ;;
  *) echo 'Usage: bash tests/coffee_stress/run.sh [all|load|faults|consistency|isolation|endurance|window] [output-dir]' >&2; exit 2 ;;
esac
