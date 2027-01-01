# Changelog

## Unreleased

- feat: The Security tab lists only findings this project can fix.
  A pinned issue lists the unfixed ones. (#205)
- feat: Every current image tag is checked for vulnerabilities every day. (#206)
- feat: A new experimental `2.0` image and configuration let you try Quarto 2.
  The `q2` command runs Quarto 2, and `quarto` stays on Quarto 1. (#214)
- fix: Dated tags such as `release-<YYYYMMDDHHMM>` keep resolving. (#204)
- fix: npm in the image is updated to version 12, which closes 13 vulnerability alerts. (#208)
- perf: The image is about 240 MB smaller to download.
  Features clear their caches as they install, and Git comes from the PPA.
  The default Codespace no longer reinstalls Quarto, so it starts faster. (#204)

## 2026.12.16 (2026-12-16)

- feat: R and its packages now come from rig, and `init-env.sh` creates a rig project instead of a renv one. The image no longer includes renv or pak. (#202)

## 2026.11.02 (2026-11-02)

- build: Quarto CLI 1.11 stable release.

## 2026.10.16 (2026-10-16)

- feat: Release notes now come from this changelog. (#182)
- feat: The documentation website has icons and a social preview card. (#165)
- fix: Screen readers no longer read the navigation bar and footer icons twice.
