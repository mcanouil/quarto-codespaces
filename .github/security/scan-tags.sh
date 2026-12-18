#!/usr/bin/env bash
# Scan every published image tag with Trivy.
#
# Usage: scan-tags.sh <out-dir>
# Env:   GITHUB_REPOSITORY, TRIVY_USERNAME and TRIVY_PASSWORD (registry login)
#
# Writes <out-dir>/<tag>.json for each published tag, plus <out-dir>/tags.txt
# (comma-separated tags that were scanned) and <out-dir>/skipped.txt (pinned
# version tags that are not in the registry yet, which are not scanned).
set -euo pipefail

if [ "$#" -ne 1 ]; then
	echo "Usage: $0 <out-dir>" >&2
	exit 2
fi

out_dir="$1"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
image_base="ghcr.io/${repo}"

mkdir -p "${out_dir}"
: >"${out_dir}/skipped.txt"

# The four fixed tags are always published, so a registry error on them stops
# the script. A pinned version can be missing until its first build, so it is skipped.
required_tags=(release-amd64 release-arm64 prerelease-amd64 prerelease-arm64)
tags=("${required_tags[@]}")
for dir in .devcontainer/quarto-*; do
	version="${dir##*/quarto-}"
	case "${version}" in
	[0-9]*) tags+=("${version}") ;;
	esac
done

registry_digest() {
	docker buildx imagetools inspect "${image_base}:$1" --format '{{json .Manifest}}' |
		jq -r '.digest'
}

scanned=()
for tag in "${tags[@]}"; do
	if [[ " ${required_tags[*]} " == *" ${tag} "* ]]; then
		current="$(registry_digest "${tag}")"
	else
		current="$(registry_digest "${tag}" || true)"
	fi
	if [ -z "${current}" ]; then
		echo "${tag}: not in the registry, skipped" | tee -a "${out_dir}/skipped.txt"
		continue
	fi
	scanned+=("${tag}")
	trivy image \
		--image-src remote \
		--scanners vuln \
		--ignorefile .github/security/trivyignore.yaml \
		--show-suppressed \
		--format json \
		--output "${out_dir}/${tag}.json" \
		"${image_base}:${tag}"
done

(
	IFS=,
	echo "${scanned[*]}" >"${out_dir}/tags.txt"
)

echo "Scanned ${#scanned[@]} tags."
