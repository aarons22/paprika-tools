#!/usr/bin/env bash
# Applies this Worker's Workers Builds settings, so they live in the repo instead
# of the Cloudflare dashboard. Re-run after changing a value here, or if someone
# edits the build settings in the dashboard.
#
# Requires a cf login (`npx cf auth login`) for the account that owns the Worker.
# Run from index_worker/: `npm run configure-builds`.
set -euo pipefail
cd "$(dirname "$0")/.."

WORKER=paprika-index-worker
BRANCH=main
ROOT_DIRECTORY=index_worker
BUILD_COMMAND="npm ci"
# --force: cloudflare.config.ts is the source of truth, so a deploy overwrites
# Worker settings changed in the dashboard instead of aborting.
DEPLOY_COMMAND="npx cf deploy --force"
WATCH_PATH="index_worker/*"

# Builds settings are keyed by the Worker's script tag, not its name.
tag=$(npx cf workers get "$WORKER" | node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>console.log(JSON.parse(s).id))')

# Previews are off: they would share the production KV namespace and R2 bucket.
npx cf builds workers edit "$tag" \
  --git-repository-branch "$BRANCH" \
  --production-settings-root-directory "$ROOT_DIRECTORY" \
  --production-settings-build-command "$BUILD_COMMAND" \
  --production-settings-deploy-command "$DEPLOY_COMMAND" \
  --production-settings-path-includes "$WATCH_PATH" \
  --previews-enabled false \
  > /dev/null

npx cf builds workers get "$tag" | node -e '
let s = "";
process.stdin.on("data", d => s += d).on("end", () => {
  const c = JSON.parse(s), p = c.production_settings;
  console.log(`branch:          ${c.git_repository.branch}`);
  console.log(`root directory:  ${p.root_directory}`);
  console.log(`build command:   ${p.build_command}`);
  console.log(`deploy command:  ${p.deploy_command}`);
  console.log(`watch paths:     ${p.path_includes.join(", ")}`);
  console.log(`previews:        ${c.previews_enabled ? "on" : "off"}`);
});'
