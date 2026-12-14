#!/usr/bin/env bash

set -euo pipefail

show_help() {
  echo "Usage: $0 [--what/-w all|r|python|julia] [--force/-f] [--help/-h]"
  echo "  --what/-w: Specify what to initialise (default: all)."
  echo "    all: Initialise R (rig project), Python (uv), and Julia (project)."
  echo "    r: Initialise R (rig project)."
  echo "    python: Initialise Python (uv)."
  echo "    julia: Initialise Julia (project)."
  echo "  --force/-f: Force initialisation regardless of existing files."
  echo "  --help/-h: Show this help message."
}

initialise_r() {
  local deps=$1
  deps=${deps//,/ }
  if [ "${FORCE}" = true ] || [ ! -f "rproj.toml" ]; then
    if ! command -v rig >/dev/null 2>&1; then
      echo "rig is not installed. Install rig 0.11.0 or newer from https://github.com/r-lib/rig, then run this script again."
      exit 1
    fi
    if [ "${FORCE}" = true ]; then
      rig proj init --force
    else
      rig proj init
    fi
    # shellcheck disable=SC2086
    rig proj add ${deps}
  fi
}

initialise_uv() {
  local deps=$1
  deps=${deps//,/ }
  if [ "${FORCE}" = true ] || [ ! -f "uv.lock" ]; then
    uv init --no-package --vcs none --bare --no-readme --author-from none
    uv venv
    # shellcheck disable=SC1091
    source .venv/bin/activate
    # shellcheck disable=SC2086
    uv add ${deps}
    uv sync
  fi
}

initialise_julia() {
  local deps=$1
  deps=${deps//,/\",\"}
  if [ "${FORCE}" = true ] || [ ! -f "Project.toml" ]; then
    julia -e 'using Pkg; Pkg.activate("."); Pkg.instantiate()'
    julia --project=. -e "using Pkg; Pkg.add([\"${deps}\"])"
  fi
}

WHAT="all"
FORCE=false

while [[ "$#" -gt 0 ]]; do
  case $1 in
    --what | -w)
      WHAT="$2"
      shift
      ;;
    --force | -f)
      FORCE=true
      ;;
    --help | -h)
      show_help
      exit 0
      ;;
    *)
      echo "Unknown parameter passed: $1"
      show_help
      exit 1
      ;;
  esac
  shift
done

case ${WHAT} in
  all)
    initialise_r "rmarkdown"
    initialise_uv "jupyter,papermill"
    initialise_julia "IJulia"
    ;;
  r)
    initialise_r "rmarkdown"
    ;;
  python)
    initialise_uv "jupyter,papermill"
    ;;
  julia)
    initialise_julia "IJulia"
    ;;
  *)
    echo "Unknown option for --what: ${WHAT}"
    show_help
    exit 1
    ;;
esac
