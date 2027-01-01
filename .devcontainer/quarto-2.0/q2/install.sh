#!/usr/bin/env bash

set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

VERSION=${VERSION:-"2.0"}
PANDOC_VERSION=${PANDOCVERSION:-"latest"}
Q2_URL="https://github.com/quarto-dev/q2"
PANDOC_URL="https://github.com/jgm/pandoc"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "(!) Script must be run as root. Use sudo, su, or add \"USER root\" to your Dockerfile before running this script."
  exit 1
fi

architecture="$(dpkg --print-architecture)"
case "${architecture}" in
  amd64) quarto_architecture="x86_64" ;;
  arm64) quarto_architecture="aarch64" ;;
  *)
    echo "(!) Architecture ${architecture} unsupported"
    exit 2
    ;;
esac

download() {
  curl --proto '=https' --tlsv1.2 -fsSL --retry 3 "$@"
}

# A tag can exist before its archives are published, so take the newest
# release that has a signed archive for this architecture.
resolve_q2_version() {
  local requested=${1#v}
  local candidates candidate
  if [[ "${requested}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "${requested}"
    return
  fi
  if [[ ! "${requested}" =~ ^[0-9]+\.[0-9]+$ ]]; then
    echo "(!) '${requested}' is not a q2 version. Use a minor version such as 2.0, or a release such as 2.0.56." >&2
    return 1
  fi
  candidates="$(git ls-remote --tags --refs "${Q2_URL}" "refs/tags/v${requested}.*" |
    sed 's|.*/v||' | { grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' || true; } | sort -rV)"
  for candidate in ${candidates}; do
    if download --head -o /dev/null "${Q2_URL}/releases/download/v${candidate}/q2-${candidate}-linux_${architecture}.tar.gz.minisig" 2>/dev/null; then
      echo "${candidate}"
      return
    fi
    echo "q2 ${candidate} has no published archive for ${architecture}, trying the release before it." >&2
  done
  echo "(!) No q2 ${requested} release found at ${Q2_URL}/releases." >&2
  return 1
}

install_q2() {
  local version=$1
  local installer
  installer="$(mktemp)"
  download -o "${installer}" https://raw.githubusercontent.com/quarto-dev/q2/main/install.sh
  bash "${installer}" --version "v${version}" --dest /usr/local/bin
  rm -f "${installer}"

  local found
  found="$(q2 --version | awk '{ print $NF }')"
  if [[ "${found}" != "${version}" ]]; then
    echo "(!) Expected q2 ${version}, found '${found}'."
    exit 1
  fi
}

install_pandoc() {
  local version=$1
  if [[ "${version}" == "latest" ]]; then
    version="$(download --head -o /dev/null -w '%{url_effective}' "${PANDOC_URL}/releases/latest")"
    version="${version##*/}"
  fi
  local url="${PANDOC_URL}/releases/download/${version}/pandoc-${version}-linux-${architecture}.tar.gz"
  if ! download "${url}" | tar -xz --no-same-owner --strip-components=1 -C /usr/local; then
    echo "(!) Could not install Pandoc ${version} from ${url}. Check that this release exists."
    exit 1
  fi
}

link_typst() {
  local typst="/opt/quarto/bin/tools/${quarto_architecture}/typst"
  if [[ ! -x "${typst}" ]]; then
    echo "(!) ${typst} not found. This feature uses the Typst binary of Quarto 1, which must be in /opt/quarto."
    exit 1
  fi
  ln -sf "${typst}" /usr/local/bin/typst
}

apt-get update -y
apt-get install -y --no-install-recommends --no-upgrade ca-certificates curl git minisign

q2_version="$(resolve_q2_version "${VERSION}")"
install_q2 "${q2_version}"
install_pandoc "${PANDOC_VERSION}"
link_typst

apt-get purge -y minisign
apt-get clean && rm -rf /var/lib/apt/lists/*

echo "Done!"
