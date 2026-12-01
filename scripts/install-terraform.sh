#!/usr/bin/env bash
set -euo pipefail
version=1.13.5
if command -v terraform >/dev/null && [ "$(terraform version | head -1)" = "Terraform v$version" ]; then
  exit 0
fi
directory="$(mktemp -d)"
base="https://releases.hashicorp.com/terraform/$version"
asset="terraform_${version}_linux_amd64.zip"
curl -fsSLo "$directory/$asset" "$base/$asset"
curl -fsSLo "$directory/SHA256SUMS" "$base/terraform_${version}_SHA256SUMS"
(cd "$directory" && awk -v asset="$asset" '$2 == asset' SHA256SUMS | sha256sum --check --strict -)
mkdir -p "${PIPELINE_WORKSPACE:-$PWD/.runtime}/bin"
unzip -o "$directory/$asset" terraform -d "${PIPELINE_WORKSPACE:-$PWD/.runtime}/bin"
printf '##vso[task.prependpath]%s\n' "${PIPELINE_WORKSPACE:-$PWD/.runtime}/bin"
