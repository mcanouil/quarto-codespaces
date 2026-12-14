#!/usr/bin/env bash

set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

VERSION=${VERSION:-"latest"}
R_VERSION=${RVERSION:-"release"}
MIN_RIG_VERSION="0.11.0"

if [ "$(id -u)" -ne 0 ]; then
  echo -e 'Script must be run as root. Use sudo, su, or add "USER root" to your Dockerfile before running this script.'
  exit 1
fi

architecture="$(dpkg --print-architecture)"
case "${architecture}" in
  amd64) rig_architecture="x86_64" ;;
  arm64) rig_architecture="aarch64" ;;
  *)
    echo "(!) Architecture ${architecture} unsupported"
    exit 2
    ;;
esac

apt_get_update() {
  if [ "$(find /var/lib/apt/lists/* | wc -l)" = "0" ]; then
    echo "Running apt-get update..."
    apt-get update -y
  fi
}

# Checks if packages are installed and installs them if not
check_packages() {
  if ! dpkg -s "$@" >/dev/null 2>&1; then
    apt_get_update
    apt-get -y install --no-install-recommends "$@"
  fi
}

install_rig() {
  local version=$1
  local url
  if [ "${version}" = "latest" ]; then
    url="https://github.com/r-lib/rig/releases/download/latest/rig-linux-${rig_architecture}-latest.tar.gz"
  else
    url="https://github.com/r-lib/rig/releases/download/v${version#v}/rig-linux-${rig_architecture}-${version#v}.tar.gz"
  fi
  check_packages curl ca-certificates
  if ! curl --proto '=https' --tlsv1.2 -fsSL "${url}" | tar xz -C /usr/local; then
    echo "(!) Could not download rig ${version} from ${url}. Check that this rig release exists."
    exit 1
  fi
}

check_rig_version() {
  local found
  found="$(rig --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)"
  if [ "$(printf '%s\n%s\n' "${MIN_RIG_VERSION}" "${found}" | sort -V | head -n 1)" != "${MIN_RIG_VERSION}" ]; then
    echo "(!) rig ${found} is older than ${MIN_RIG_VERSION}, the minimum this feature supports."
    exit 1
  fi
}

install_rig "${VERSION}"
check_rig_version
rig add "${R_VERSION}" --without-pak

apt-get clean && rm -rf /var/lib/apt/lists/*

echo "Done!"
