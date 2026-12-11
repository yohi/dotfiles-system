#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT_DIR/_scripts/memory-tuning.sh"
TMP_DIR="$(mktemp -d)"
REAL_INSTALL="$(command -v install)"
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

setup_install_failure_mock() {
    local root="$1" fail_call="$2"
    cat > "$root/bin/install" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
count_file="${MEMORY_TUNING_ROOT}/proc/install-call-count"
count=0
[[ ! -e "$count_file" ]] || count="$(< "$count_file")"
count=$((count + 1))
printf '%s\n' "$count" > "$count_file"
if [[ "$count" == "${MEMORY_TUNING_INSTALL_FAIL_CALL:-}" ]]; then
    "$MEMORY_TUNING_REAL_INSTALL" "$@"
    exit 1
fi
exec "$MEMORY_TUNING_REAL_INSTALL" "$@"
EOF
    chmod +x "$root/bin/install"
    export MEMORY_TUNING_REAL_INSTALL="$REAL_INSTALL"
    export MEMORY_TUNING_INSTALL_FAIL_CALL="$fail_call"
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

make_fixture "unmanaged-sysctl" 31457280 16
setup_sysctl_mock "$TMP_DIR/unmanaged-sysctl"
mkdir -p "$TMP_DIR/unmanaged-sysctl/etc/sysctl.d"
admin_config="$TMP_DIR/unmanaged-sysctl/etc/sysctl.d/10-admin.conf"
printf '# administrator setting\nvm.swappiness = 25\n' > "$admin_config"
if output="$(run_tuning "$TMP_DIR/unmanaged-sysctl" apply 2>&1)"; then
    fail "apply ignored an unmanaged vm.swappiness setting"
fi
assert_contains "$output" "$admin_config"
[[ "$(< "$TMP_DIR/unmanaged-sysctl/proc/sys/vm/swappiness")" == 60 ]] || fail "conflict changed runtime swappiness"
[[ ! -e "$TMP_DIR/unmanaged-sysctl/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "conflict created a managed config"
grep -Fxq 'vm.swappiness = 25' "$admin_config" || fail "conflict changed administrator config"
rm "$admin_config"
printf 'vm.swappiness=30\n' > "$TMP_DIR/unmanaged-sysctl/etc/sysctl.conf"
if output="$(run_tuning "$TMP_DIR/unmanaged-sysctl" apply 2>&1)"; then
    fail "apply ignored vm.swappiness in sysctl.conf"
fi
assert_contains "$output" "$TMP_DIR/unmanaged-sysctl/etc/sysctl.conf"
[[ "$(< "$TMP_DIR/unmanaged-sysctl/proc/sys/vm/swappiness")" == 60 ]] || fail "sysctl.conf conflict changed runtime swappiness"
[[ ! -e "$TMP_DIR/unmanaged-sysctl/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "sysctl.conf conflict created a managed config"
grep -Fxq 'vm.swappiness=30' "$TMP_DIR/unmanaged-sysctl/etc/sysctl.conf" || fail "sysctl.conf conflict changed administrator config"

make_fixture "unmanaged-sysctl-conf-only" 31457280 16
setup_sysctl_mock "$TMP_DIR/unmanaged-sysctl-conf-only"
mkdir -p "$TMP_DIR/unmanaged-sysctl-conf-only/etc"
printf 'vm.swappiness=30\n' > "$TMP_DIR/unmanaged-sysctl-conf-only/etc/sysctl.conf"
if output="$(run_tuning "$TMP_DIR/unmanaged-sysctl-conf-only" apply 2>&1)"; then
    fail "apply ignored vm.swappiness in sysctl.conf without sysctl.d"
fi
[[ ! -e "$TMP_DIR/unmanaged-sysctl-conf-only/etc/sysctl.d" ]] || fail "conflict created sysctl.d before refusing apply"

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

make_fixture "restore-dry-run-valid" 31457280 16
setup_sysctl_mock "$TMP_DIR/restore-dry-run-valid"
run_tuning "$TMP_DIR/restore-dry-run-valid" apply >/dev/null
dry_root="$TMP_DIR/restore-dry-run-valid"
dry_config="$dry_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
dry_state="$dry_root/var/lib/dotfiles-system/memory-tuning"
valid_config="$(< "$dry_config")"
valid_checksum="$(< "$dry_state/config.sha256")"
valid_original="$(< "$dry_state/original-swappiness")"
output="$(run_tuning "$dry_root" restore --dry-run)"
assert_contains "$output" "Dry-run: would restore"
[[ "$(< "$dry_config")" == "$valid_config" ]] || fail "valid restore dry-run changed config"
[[ "$(< "$dry_state/config.sha256")" == "$valid_checksum" ]] || fail "valid restore dry-run changed checksum"
[[ "$(< "$dry_state/original-swappiness")" == "$valid_original" ]] || fail "valid restore dry-run changed original value"
[[ "$(< "$dry_root/proc/sys/vm/swappiness")" == 40 ]] || fail "valid restore dry-run changed runtime swappiness"

make_fixture "restore-dry-run-missing-original" 31457280 16
setup_sysctl_mock "$TMP_DIR/restore-dry-run-missing-original"
run_tuning "$TMP_DIR/restore-dry-run-missing-original" apply >/dev/null
dry_root="$TMP_DIR/restore-dry-run-missing-original"
dry_config="$dry_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
rm "$dry_root/var/lib/dotfiles-system/memory-tuning/original-swappiness"
if output="$(run_tuning "$dry_root" restore --dry-run 2>&1)"; then
    fail "restore dry-run accepted missing original value"
fi
assert_contains "$output" "Missing original value record"
[[ -f "$dry_config" ]] || fail "missing-original dry-run removed managed config"
[[ "$(< "$dry_root/proc/sys/vm/swappiness")" == 40 ]] || fail "missing-original dry-run changed runtime swappiness"

make_fixture "restore-dry-run-missing-checksum" 31457280 16
setup_sysctl_mock "$TMP_DIR/restore-dry-run-missing-checksum"
run_tuning "$TMP_DIR/restore-dry-run-missing-checksum" apply >/dev/null
dry_root="$TMP_DIR/restore-dry-run-missing-checksum"
dry_config="$dry_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
dry_original="$dry_root/var/lib/dotfiles-system/memory-tuning/original-swappiness"
dry_config_contents="$(< "$dry_config")"
rm "$dry_root/var/lib/dotfiles-system/memory-tuning/config.sha256"
if output="$(run_tuning "$dry_root" restore --dry-run 2>&1)"; then
    fail "restore dry-run accepted missing checksum"
fi
assert_contains "$output" "Refusing to remove modified configuration"
[[ "$(< "$dry_config")" == "$dry_config_contents" && -f "$dry_original" ]] || fail "missing-checksum dry-run changed restore state"
[[ "$(< "$dry_root/proc/sys/vm/swappiness")" == 40 ]] || fail "missing-checksum dry-run changed runtime swappiness"

make_fixture "restore-dry-run-modified-config" 31457280 16
setup_sysctl_mock "$TMP_DIR/restore-dry-run-modified-config"
run_tuning "$TMP_DIR/restore-dry-run-modified-config" apply >/dev/null
dry_root="$TMP_DIR/restore-dry-run-modified-config"
dry_config="$dry_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
printf '# modified\n' >> "$dry_config"
modified_config="$(< "$dry_config")"
if output="$(run_tuning "$dry_root" restore --dry-run 2>&1)"; then
    fail "restore dry-run accepted modified configuration"
fi
assert_contains "$output" "Refusing to remove modified configuration"
[[ "$(< "$dry_config")" == "$modified_config" ]] || fail "modified-config dry-run changed config"
[[ "$(< "$dry_root/proc/sys/vm/swappiness")" == 40 ]] || fail "modified-config dry-run changed runtime swappiness"

make_fixture "restore-dry-run-invalid-original" 31457280 16
setup_sysctl_mock "$TMP_DIR/restore-dry-run-invalid-original"
run_tuning "$TMP_DIR/restore-dry-run-invalid-original" apply >/dev/null
dry_root="$TMP_DIR/restore-dry-run-invalid-original"
dry_config="$dry_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
printf 'invalid\n' > "$dry_root/var/lib/dotfiles-system/memory-tuning/original-swappiness"
if output="$(run_tuning "$dry_root" restore --dry-run 2>&1)"; then
    fail "restore dry-run accepted invalid original value"
fi
assert_contains "$output" "Invalid original value record"
[[ -f "$dry_config" ]] || fail "invalid-original dry-run removed managed config"
[[ "$(< "$dry_root/proc/sys/vm/swappiness")" == 40 ]] || fail "invalid-original dry-run changed runtime swappiness"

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

make_fixture "checksum-failure-first-apply" 31457280 16
setup_sysctl_mock "$TMP_DIR/checksum-failure-first-apply"
setup_install_failure_mock "$TMP_DIR/checksum-failure-first-apply" 3
if PATH="$TMP_DIR/checksum-failure-first-apply/bin:$PATH" \
    MEMORY_TUNING_ROOT="$TMP_DIR/checksum-failure-first-apply" \
    MEMORY_TUNING_TEST_MODE=1 \
    bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "first apply succeeded after checksum persistence failure"
fi
first_state_dir="$TMP_DIR/checksum-failure-first-apply/var/lib/dotfiles-system/memory-tuning"
[[ ! -e "$TMP_DIR/checksum-failure-first-apply/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "first apply left config after checksum failure"
[[ ! -e "$first_state_dir/original-swappiness" && ! -e "$first_state_dir/config.sha256" ]] || fail "first apply left partial state after checksum failure"
[[ "$(< "$TMP_DIR/checksum-failure-first-apply/proc/sys/vm/swappiness")" == 60 ]] || fail "first apply changed runtime after checksum failure"

make_fixture "checksum-failure-reapply" 31457280 16
setup_sysctl_mock "$TMP_DIR/checksum-failure-reapply"
run_tuning "$TMP_DIR/checksum-failure-reapply" apply >/dev/null
reapply_config="$TMP_DIR/checksum-failure-reapply/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
reapply_state_dir="$TMP_DIR/checksum-failure-reapply/var/lib/dotfiles-system/memory-tuning"
old_config="$(< "$reapply_config")"
old_checksum="$(< "$reapply_state_dir/config.sha256")"
old_original="$(< "$reapply_state_dir/original-swappiness")"
printf 'MemTotal: 16777216 kB\nMemAvailable: 4000000 kB\n' > "$TMP_DIR/checksum-failure-reapply/proc/meminfo"
setup_install_failure_mock "$TMP_DIR/checksum-failure-reapply" 2
if PATH="$TMP_DIR/checksum-failure-reapply/bin:$PATH" \
    MEMORY_TUNING_ROOT="$TMP_DIR/checksum-failure-reapply" \
    MEMORY_TUNING_TEST_MODE=1 \
    bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "re-apply succeeded after checksum persistence failure"
fi
[[ "$(< "$reapply_config")" == "$old_config" ]] || fail "re-apply did not restore previous config after checksum failure"
[[ "$(< "$reapply_state_dir/config.sha256")" == "$old_checksum" ]] || fail "re-apply did not restore previous checksum after checksum failure"
[[ "$(< "$reapply_state_dir/original-swappiness")" == "$old_original" ]] || fail "re-apply changed original value after checksum failure"
[[ "$(< "$TMP_DIR/checksum-failure-reapply/proc/sys/vm/swappiness")" == 40 ]] || fail "re-apply changed runtime after checksum failure"

make_fixture "rollback-failure-evidence" 31457280 16
setup_sysctl_mock "$TMP_DIR/rollback-failure-evidence"
run_tuning "$TMP_DIR/rollback-failure-evidence" apply >/dev/null
rollback_root="$TMP_DIR/rollback-failure-evidence"
rollback_config="$rollback_root/etc/sysctl.d/90-dotfiles-memory-tuning.conf"
rollback_state_dir="$rollback_root/var/lib/dotfiles-system/memory-tuning"
rollback_old_config="$(< "$rollback_config")"
rm "$rollback_root/proc/sysctl-written"
printf 'MemTotal: 16777216 kB\nMemAvailable: 4000000 kB\n' > "$rollback_root/proc/meminfo"
if output="$(PATH="$rollback_root/bin:$PATH" \
    MEMORY_TUNING_ROOT="$rollback_root" \
    MEMORY_TUNING_TEST_MODE=1 \
    MEMORY_TUNING_SYSCTL_READ_FAIL=1 \
    MEMORY_TUNING_SYSCTL_FAIL_VALUE=40 \
    bash "$SCRIPT" apply 2>&1)"; then
    fail "re-apply succeeded despite runtime verification and rollback failures"
fi
assert_contains "$output" "recovery evidence retained in"
recovery_dir="$(printf '%s\n' "$output" | sed -n 's/^Apply rollback incomplete; recovery evidence retained in //p')"
[[ -d "$recovery_dir" ]] || fail "rollback failure did not retain recovery directory"
[[ "$(< "$recovery_dir/config")" == "$rollback_old_config" ]] || fail "rollback failure did not retain previous managed config"
[[ -f "$recovery_dir/config.sha256" ]] || fail "rollback failure did not retain previous checksum"
[[ -f "$rollback_config" && -f "$rollback_state_dir/config.sha256" ]] || fail "rollback failure removed retry state"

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
printf '37\n' > "$TMP_DIR/sysctl-partial-failure/proc/sys/vm/swappiness"
if PATH="$TMP_DIR/sysctl-partial-failure/bin:$PATH" MEMORY_TUNING_ROOT="$TMP_DIR/sysctl-partial-failure" MEMORY_TUNING_TEST_MODE=1 MEMORY_TUNING_SYSCTL_FAIL_AFTER_WRITE=40 bash "$SCRIPT" apply >/dev/null 2>&1; then
    fail "apply succeeded after a partial sysctl failure"
fi
[[ ! -e "$TMP_DIR/sysctl-partial-failure/etc/sysctl.d/90-dotfiles-memory-tuning.conf" ]] || fail "partial failure left a managed config"
[[ "$(< "$TMP_DIR/sysctl-partial-failure/proc/sys/vm/swappiness")" == 37 ]] || fail "partial failure did not restore the external runtime value"

make_fixture "missing-awk" 31457280 16
mkdir -p "$TMP_DIR/missing-awk/limited-path"
ln -s "$(command -v uname)" "$TMP_DIR/missing-awk/limited-path/uname"
if output="$(PATH="$TMP_DIR/missing-awk/limited-path" MEMORY_TUNING_ROOT="$TMP_DIR/missing-awk" /bin/bash "$SCRIPT" apply --dry-run 2>&1)"; then
    assert_contains "$output" "required command"
else
    fail "missing required command did not safely skip"
fi

printf 'memory tuning detection tests passed\n'
