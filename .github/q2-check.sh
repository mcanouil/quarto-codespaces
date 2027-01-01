#!/usr/bin/env bash
#
# Render small documents with q2, because "q2 check" does not exist yet.
# Exits non-zero when a render fails or its output is missing.

set -euo pipefail

work_dir="$(mktemp -d)"
trap 'rm -rf "${work_dir}"' EXIT
cd "${work_dir}"

front_matter=$'---\ntitle: "q2 check"\n---\n'
printf '%s\nHello *world*.\n' "${front_matter}" >plain.qmd
fence='```'
printf '%s\n%s\n40 + 2\n%s\n' "${front_matter}" "${fence}{r}" "${fence}" >knitr.qmd
printf '%s\n%s\n40 + 2\n%s\n' "${front_matter}" "${fence}{python}" "${fence}" >jupyter.qmd

render() {
  local name=$1 format=$2 extension=$3
  q2 render "${name}.qmd" --to "${format}"
  if [[ ! -s "${name}.${extension}" ]]; then
    echo "(!) q2 did not create ${name}.${extension}."
    exit 1
  fi
  echo "[ok] ${name} to ${format}"
}

q2 --version
render plain html html
render plain docx docx
render plain typst pdf

for engine in knitr jupyter; do
  render "${engine}" html html
  if ! grep -qE '(^|[^0-9])42([^0-9]|$)' "${engine}.html"; then
    echo "(!) ${engine}.html does not hold the result of the code cell."
    exit 1
  fi
done
