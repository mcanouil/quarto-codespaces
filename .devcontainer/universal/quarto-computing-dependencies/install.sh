#!/usr/bin/env bash

set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

USERNAME=${USERNAME:-${_REMOTE_USER:-"automatic"}}

PLATFORMS=${INSTALL_ON_PLATFORMS:-"amd64,arm64"}

R_DEPS=${RDEPS:-"rmarkdown"}
R_TOOL_DEPS=${RTOOLDEPS:-"languageserver"}
PYTHON_DEPS=${PYTHONDEPS:-"jupyter,papermill"}
JULIA_DEPS=${JULIADEPS:-"IJulia"}

if ! command -v rig >/dev/null 2>&1; then
  echo "(!) rig is not installed. Add the ./rig feature before this feature."
  exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
  echo -e 'Script must be run as root. Use sudo, su, or add "USER root" to your Dockerfile before running this script.'
  exit 1
fi

architecture="$(dpkg --print-architecture)"
if [ "${architecture}" != "amd64" ] && [ "${architecture}" != "arm64" ]; then
  echo "(!) Architecture ${architecture} unsupported"
  exit 2
fi

# Determine the appropriate non-root user
if [ "${USERNAME}" = "auto" ] || [ "${USERNAME}" = "automatic" ]; then
  USERNAME=""
  POSSIBLE_USERS=("vscode" "node" "codespace" "$(awk -v val=1000 -F ":" '$3==val{print $1}' /etc/passwd)")
  for CURRENT_USER in "${POSSIBLE_USERS[@]}"; do
    if id -u "${CURRENT_USER}" >/dev/null 2>&1; then
      USERNAME=${CURRENT_USER}
      break
    fi
  done
  if [ "${USERNAME}" = "" ]; then
    USERNAME=root
  fi
elif [ "${USERNAME}" = "none" ] || ! id -u "${USERNAME}" >/dev/null 2>&1; then
  USERNAME=root
fi

quarto_r_deps() {
  local deps=$1
  deps=${deps//,/ }
  su "${USERNAME}" -c "rig pkg install ${deps}"
}

quarto_r_tool_deps() {
  local deps=$1
  deps=${deps//,/ }
  if ! grep -q '"name": "tools"' <<<"$(su "${USERNAME}" -c "rig library list --json")"; then
    su "${USERNAME}" -c "rig library add tools"
  fi
  su "${USERNAME}" -c "rig pkg install --library tools ${deps}"
}

quarto_python_deps() {
  local deps=$1
  deps=${deps//,/ }
  # shellcheck disable=SC2086
  python3 -m pip install --no-cache-dir ${deps}
}

quarto_julia_deps() {
  local deps=$1
  deps=${deps//,/\",\"}
  # shellcheck disable=SC2088
  su "${USERNAME}" -c "~/.juliaup/bin/julia -e 'using Pkg; Pkg.add.([\"${deps}\"])'"
}

if [[ ",${PLATFORMS}," == *",${architecture},"* ]]; then
  apt-get update -y && apt-get install -y --no-install-recommends libuv1-dev && rm -rf /var/lib/apt/lists/*
  quarto_r_deps "${R_DEPS}"
  quarto_r_tool_deps "${R_TOOL_DEPS}"
  quarto_python_deps "${PYTHON_DEPS}"
  quarto_julia_deps "${JULIA_DEPS}"
else
  echo "(!) Skipping R, Python, and Julia dependencies for ${architecture} architecture"
fi

USER_HOME="$(getent passwd "${USERNAME}" | cut -d: -f6)"
rm -rf "${USER_HOME}/.cache/rig" "${USER_HOME}/.julia/logs" /root/.cache/rig /root/.cache/pip

apt-get clean && rm -rf /var/lib/apt/lists/*

echo "Done!"
