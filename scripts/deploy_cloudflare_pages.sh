#!/usr/bin/env sh
set -eu

PROJECT_NAME="${CLOUDFLARE_PAGES_PROJECT:-kydra-web-pages}"

# The Pages output is generated and ignored by Git, so always build it before
# invoking the Pages-specific deploy command.
python scripts/build_cloudflare_pages.py
exec npx wrangler@latest --config wrangler.pages.jsonc pages deploy \
  cloudflare/pages/public --project-name "$PROJECT_NAME"
