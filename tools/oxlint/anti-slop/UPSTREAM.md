# Upstream provenance

- Source: https://github.com/dmmulroy/anti-slop (MIT)
- Commit: 63dbb09f73438e550a6991dc6d778f979ffbf183
- Copied with: `skills/install-anti-slop/scripts/install.mjs` (no `--force`)
- Installed paths: `tools/oxlint/anti-slop/index.ts` (generic rules), `tools/oxlint/anti-slop/effect/index.ts` (copied, NOT enabled: koliz has no `effect` dependency)
- Dependencies: `oxlint` and `@oxlint/plugins` pinned exactly at 1.98.0 in `package.json`
- Intentional deviations: none
- Note: upstream recommends https://github.com/cloudflare/oxlint-config over anti-slop
