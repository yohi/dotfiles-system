#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT_DIR/_scripts/memory-tuning.sh"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

assert_contains() {
    local content="$1" expected="$2"
    [[ "$content" == *"$expected"* ]] || fail "expected output to contain: $expected"
}

make_fixture() {
    local name="$1" mem_kb="$2" cores="$3"
    local root="$TMP_DIR/$name"
    mkdir -p "$root/proc/sys/vm" "$root/bin"
    printf 'MemTotal: %s kB\nMemAvailable: 4000000 kB\n' "$mem_kb" > "$root/proc/meminfo"
    printf '60\n' > "$root/proc/sys/vm/swappiness"
    cat > "$root/proc/swaps" <<'EOF'
Filename                                Type            Size            Used            Priority
/dev/nvme0n1p6                          partition       31457276        1000            -1
EOF
    cat > "$root/bin/uname" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' Linux
EOF
    cat > "$root/bin/nproc" <<EOF
#!/usr/bin/env bash
printf '%s\\n' '$cores'
EOF
    chmod +x "$root/bin/uname" "$root/bin/nproc"
}

run_dry() {
    local root="$1"
    PATH="$root/bin:$PATH" MEMORY_TUNING_ROOT="$root" bash "$SCRIPT" apply --dry-run
}

setup_sysctl_mock() {
    local root="$1"
    cat > "$root/bin/sysctl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
root="${MEMORY_TUNING_ROOT:?}"
case "$1" in
    -w)
        value="${2#*=}"
        printf '%s\n' "$value" > "$root/proc/sys/vm/swappiness"
        touch "$root/proc/sysctl-written"
        [[ "${MEMORY_TUNING_SYSCTL_FAIL_VALUE:-}" != "$value" ]] || exit 1
        [[ "${MEMORY_TUNING_SYSCTL_FAIL_AFTER_WRITE:-}" != "$value" ]] || exit 1
        printf 'vm.swappiness = %s\n' "$value"
        ;;
    -n)
        if [[ "${MEMORY_TUNING_SYSCTL_READ_FAIL:-0}" == 1 && -e "$root/proc/sysctl-written" ]]; then
            exit 1
        fi
        cat "$root/proc/sys/vm/swappiness"
        ;;
    --system)
        [[ "${MEMORY_TUNING_SYSCTL_FAIL:-0}" != 1 ]] || exit 1
        ;;
    *)
        exit 2
        ;;
esac
EOF
    chmod +x "$root/bin/sysctl"
}

run_tuning() {
    local root="$1"
    shift
    PATH="$root/bin:$PATH" MEMORY_TUNING_ROOT="$root" MEMORY_TUNING_TEST_MODE=1 bash "$SCRIPT" "$@"
}

make_fixture "ram30" 31457280 16
setup_sysctl_mock "$TMP_DIR/ram30"
output="$(run_dry "$TMP_DIR/ram30")"
assert_contains "$output" "RAM: 30 GiB"
assert_contains "$output" "CPU threads: 16"
assert_contains "$output" "Swap: enabled"
assert_contains "$output" "Profile: high-memory"
assert_contains "$output" "vm.swappiness=40"
[[ ! -e "$TMP_DIR/ram30/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "dry-run wrote config"

make_fixture "ram8" 8388608 4
output="$(run_dry "$TMP_DIR/ram8")"
assert_contains "$output" "Profile: low-memory"
assert_contains "$output" "vm.swappiness=60"

make_fixture "ram8-plus" 8388609 8
output="$(run_dry "$TMP_DIR/ram8-plus")"
assert_contains "$output" "Profile: balanced"
assert_contains "$output" "vm.swappiness=50"

make_fixture "ram16" 16777216 8
output="$(run_dry "$TMP_DIR/ram16")"
assert_contains "$output" "Profile: balanced"
assert_contains "$output" "vm.swappiness=50"

make_fixture "ram16-plus" 16777217 16
output="$(run_dry "$TMP_DIR/ram16-plus")"
assert_contains "$output" "Profile: high-memory"
assert_contains "$output" "vm.swappiness=40"

make_fixture "ram32" 33554432 16
output="$(run_dry "$TMP_DIR/ram32")"
assert_contains "$output" "Profile: high-memory"
assert_contains "$output" "vm.swappiness=40"

make_fixture "unknown-cpu" 33554432 unknown
output="$(run_dry "$TMP_DIR/unknown-cpu")"
assert_contains "$output" "Profile: balanced"
assert_contains "$output" "vm.swappiness=50"

make_fixture "unknown" 0 8
output="$(run_dry "$TMP_DIR/unknown")"
assert_contains "$output" "Profile: balanced"
assert_contains "$output" "vm.swappiness=60"

make_fixture "unknown-swap" 31457280 16
rm "$TMP_DIR/unknown-swap/proc/swaps"
output="$(run_dry "$TMP_DIR/unknown-swap")"
assert_contains "$output" "Swap: unknown"

make_fixture "nonlinux" 31457280 16
cat > "$TMP_DIR/nonlinux/bin/uname" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' Darwin
EOF
chmod +x "$TMP_DIR/nonlinux/bin/uname"
output="$(run_dry "$TMP_DIR/nonlinux")"
assert_contains "$output" "unsupported OS"

output="$(run_tuning "$TMP_DIR/ram30" apply)"
config="$TMP_DIR/ram30/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
[[ -f "$config" ]] || fail "apply did not create managed config"
grep -Fxq 'vm.swappiness = 40' "$config" || fail "managed config has incorrect swappiness"
[[ "$(< "$TMP_DIR/ram30/proc/sys/vm/swappiness")" == 40 ]] || fail "apply did not set swappiness"
[[ "$(< "$TMP_DIR/ram30/var/lib/dotfiles-system/memory-tuning/original-swappiness")" == 60 ]] || fail "original value was not recorded"

run_tuning "$TMP_DIR/ram30" apply >/dev/null
[[ "$(< "$TMP_DIR/ram30/var/lib/dotfiles-system/memory-tuning/original-swappiness")" == 60 ]] || fail "reapply changed recorded original value"
output="$(run_tuning "$TMP_DIR/ram30" status)"
assert_contains "$output" "Current vm.swappiness: 40"
assert_contains "$output" "$config"

printf 'MemTotal: 16777216 kB\nMemAvailable: 4000000 kB\n' > "$TMP_DIR/ram30/proc/meminfo"
if PATH="$TMP_DIR/ram30/bin:$PATH" MEMORY_TUNING_ROOT="$TMP_DIR/ram30" MEMORY_TUNING_TEST_MODE=1 MEMORY_TUNING_SYSCTL_FAIL_VALUE=50 bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "reapply succeeded despite sysctl failure"
fi
grep -Fxq 'vm.swappiness = 40' "$config" || fail "failed reapply did not restore previous config"
[[ "$(< "$TMP_DIR/ram30/proc/sys/vm/swappiness")" == 40 ]] || fail "failed reapply did not restore previous value"

printf 'MemTotal: 31457280 kB\nMemAvailable: 4000000 kB\n' > "$TMP_DIR/ram30/proc/meminfo"
run_tuning "$TMP_DIR/ram30" restore >/dev/null
[[ ! -e "$config" ]] || fail "restore left managed config"
[[ "$(< "$TMP_DIR/ram30/proc/sys/vm/swappiness")" == 60 ]] || fail "restore did not restore original swappiness"

make_fixture "isolated-status" 31457280 16
rm "$TMP_DIR/isolated-status/proc/sys/vm/swappiness"
output="$(run_tuning "$TMP_DIR/isolated-status" status)"
assert_contains "$output" "Current vm.swappiness: unknown"

run_tuning "$TMP_DIR/ram30" apply >/dev/null
printf '# local edit\n' >> "$config"
if run_tuning "$TMP_DIR/ram30" restore >/dev/null 2>&1; then
    fail "restore removed a user-modified config"
fi
[[ -f "$config" ]] || fail "modified config was removed"
if run_tuning "$TMP_DIR/ram30" apply >/dev/null 2>&1; then
    fail "apply overwrote a user-modified config"
fi
grep -Fq '# local edit' "$config" || fail "apply changed a user-modified config"

make_fixture "sysctl-failure" 31457280 16
setup_sysctl_mock "$TMP_DIR/sysctl-failure"
if PATH="$TMP_DIR/sysctl-failure/bin:$PATH" MEMORY_TUNING_ROOT="$TMP_DIR/sysctl-failure" MEMORY_TUNING_TEST_MODE=1 MEMORY_TUNING_SYSCTL_FAIL_VALUE=40 bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "apply succeeded despite sysctl failure"
fi
[[ ! -e "$TMP_DIR/sysctl-failure/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "failed apply left a managed config"
[[ "$(< "$TMP_DIR/sysctl-failure/proc/sys/vm/swappiness")" == 60 ]] || fail "failed apply changed swappiness"

make_fixture "sysctl-read-failure" 31457280 16
setup_sysctl_mock "$TMP_DIR/sysctl-read-failure"
if PATH="$TMP_DIR/sysctl-read-failure/bin:$PATH" MEMORY_TUNING_ROOT="$TMP_DIR/sysctl-read-failure" MEMORY_TUNING_TEST_MODE=1 MEMORY_TUNING_SYSCTL_READ_FAIL=1 bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "apply succeeded despite sysctl verification failure"
fi
[[ ! -e "$TMP_DIR/sysctl-read-failure/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "verification failure left a managed config"
[[ "$(< "$TMP_DIR/sysctl-read-failure/proc/sys/vm/swappiness")" == 60 ]] || fail "verification failure did not restore swappiness"

make_fixture "sysctl-partial-failure" 31457280 16
setup_sysctl_mock "$TMP_DIR/sysctl-partial-failure"
if PATH="$TMP_DIR/sysctl-partial-failure/bin:$PATH" MEMORY_TUNING_ROOT="$TMP_DIR/sysctl-partial-failure" MEMORY_TUNING_TEST_MODE=1 MEMORY_TUNING_SYSCTL_FAIL_AFTER_WRITE=40 bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "apply succeeded after a partial sysctl failure"
fi
[[ ! -e "$TMP_DIR/sysctl-partial-failure/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "partial failure left a managed config"
[[ "$(< "$TMP_DIR/sysctl-partial-failure/proc/sys/vm/swappiness")" == 60 ]] || fail "partial failure did not restore swappiness"

make_fixture "missing-awk" 31457280 16
mkdir -p "$TMP_DIR/missing-awk/limited-path"
ln -s "$(command -v uname)" "$TMP_DIR/missing-awk/limited-path/uname"
if output="$(PATH="$TMP_DIR/missing-awk/limited-path" MEMORY_TUNING_ROOT="$TMP_DIR/missing-awk" /bin/bash "$SCRIPT" apply --dry-run 2>&1)"; then
    assert_contains "$output" "required command"
else
    fail "missing required command did not safely skip"
fi

printf 'memory tuning detection tests passed\n'
