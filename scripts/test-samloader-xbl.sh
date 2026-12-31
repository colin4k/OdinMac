#!/usr/bin/env bash
# Use only the upstream mock backend with a synthetic test fixture.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
rev=f7cc0e4020e0f1cab00f89e5a4375eebf6c57ed2
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp/engine"
cd "$tmp/engine"
git fetch --quiet --depth=1 https://github.com/topjohnwu/samloader-rs.git "$rev"
git checkout -q --detach FETCH_HEAD
test "$(git rev-parse HEAD)" = "$rev"
printf '\n' >> odin/src/flash/tests.rs
cat "$root/tests/samloader_xbl.rs" >> odin/src/flash/tests.rs
cargo test --locked -p samloader-odin --lib odinmac_xbl_transport -- --nocapture | tee "$tmp/log"
grep -q 'test result: ok. 1 passed' "$tmp/log"
test "$(grep -c 'ODINMAC v2' "$tmp/log")" = 5
