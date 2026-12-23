#!/bin/bash
# Generate help that can be opened without a checkout. Pin links to the shipped revision.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?output directory}"
repo="${GITHUB_REPOSITORY:-xiaozealer/kakapo}"
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || exit 1
sha="$(git rev-parse HEAD)"
base="https://github.com/$repo"
mkdir -p "$out"
printf 'Kakapo Studio\nRevision %s\nSource and build scripts: %s/tree/%s\nSource archive: %s/archive/%s.tar.gz\n' "$sha" "$base" "$sha" "$base" "$sha" > "$out/SOURCE.txt"
for language in en zh; do
  if [ "$language" = en ]; then
    name=README.md
    title='Local AI audio studio'
    help='Setup and editing guide'
    source='Source and build scripts'
  else
    name=README_zh-CN.md
    title='本地 AI 音频工作室'
    help='安装与编辑指南'
    source='源代码与构建脚本'
  fi
  printf '# Kakapo · %s\n\n[%s](%s/blob/%s/docs/USAGE.md)\n\n[%s](%s/tree/%s)\n\n[AGPL-3.0-only · Apache-2.0](%s/blob/%s/docs/LICENSING-SCOPE.md)\n' \
    "$title" "$help" "$base" "$sha" "$source" "$base" "$sha" "$base" "$sha" > "$out/$name"
done
