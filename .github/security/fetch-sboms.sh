#!/usr/bin/env bash
# Scan every published image tag, from its SBOM when the SBOM is current.
#
# Usage: fetch-sboms.sh <out-dir>
# Env:   GH_TOKEN, GITHUB_REPOSITORY, TRIVY_USERNAME and TRIVY_PASSWORD (registry login)
#
# Writes <out-dir>/<tag>.json for each expected tag, plus <out-dir>/tags.txt
# (comma-separated tags) and <out-dir>/fallbacks.txt (one "tag: reason" line
# for each image that was scanned directly) and <out-dir>/skipped.txt (tags
# that are not in the registry yet, which are not scanned).
# An SBOM is current when the digest stored with it matches the registry digest.
set -euo pipefail

if [ "$#" -ne 1 ]; then
	echo "Usage: $0 <out-dir>" >&2
	exit 2
fi

out_dir="$1"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
image_base="ghcr.io/${repo}"
work_dir="$(mktemp -d)"
trap 'rm -rf "${work_dir}"' EXIT

mkdir -p "${out_dir}"
: >"${out_dir}/fallbacks.txt"
: >"${out_dir}/skipped.txt"

# Expected tags: each is also the image tag and the artifact name suffix.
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

# Pinned version tags are amd64 images, and their artifacts end in "-amd64".
artifact_name() {
	case "$1" in
	*-amd64 | *-arm64) echo "sbom-$1" ;;
	*) echo "sbom-$1-amd64" ;;
	esac
}

registry_digest() {
	docker buildx imagetools inspect "${image_base}:$1" --format '{{json .Manifest}}' |
		jq -r '.digest'
}

# Print the folder of the newest current SBOM of a tag, or nothing and return 1.
fetch_sbom() {
	local tag="$1" name artifact_id target
	name="$(artifact_name "${tag}")"
	artifact_id="$(gh api "repos/${repo}/actions/artifacts?name=${name}&per_page=20" \
		--jq '[.artifacts[] | select(.expired | not)] | sort_by(.created_at) | last | .id // empty')"
	if [ -z "${artifact_id}" ]; then
		echo "no SBOM artifact ${name}"
		return 1
	fi
	target="${work_dir}/${tag}"
	mkdir -p "${target}"
	if ! gh api "repos/${repo}/actions/artifacts/${artifact_id}/zip" >"${target}.zip" ||
		! unzip -q -o "${target}.zip" -d "${target}"; then
		echo "SBOM artifact ${name} could not be downloaded"
		return 1
	fi
	if [ ! -s "${target}/sbom.cdx.json" ] || [ ! -s "${target}/digest.txt" ]; then
		echo "SBOM artifact ${name} is incomplete"
		return 1
	fi
	echo "${target}"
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
	reason=""
	sbom_dir=""
	if message="$(fetch_sbom "${tag}")"; then
		sbom_dir="${message}"
		stored="$(tr -d '[:space:]' <"${sbom_dir}/digest.txt")"
		if [ "${current}" != "${stored}" ]; then
			reason="SBOM is stale (stored ${stored:-none}, registry ${current})"
		fi
	else
		reason="${message}"
	fi

	if [ -z "${reason}" ]; then
		target=(sbom "${sbom_dir}/sbom.cdx.json")
	else
		echo "${tag}: ${reason}" | tee -a "${out_dir}/fallbacks.txt"
		target=(image --image-src remote "${image_base}:${tag}")
	fi
	trivy "${target[@]}" \
		--scanners vuln \
		--ignorefile .github/security/trivyignore.yaml \
		--show-suppressed \
		--format json \
		--output "${out_dir}/${tag}.json"
done

(
	IFS=,
	echo "${scanned[*]}" >"${out_dir}/tags.txt"
)

echo "Scanned ${#scanned[@]} tags; $(wc -l <"${out_dir}/fallbacks.txt" | tr -d ' ') used a direct scan."
