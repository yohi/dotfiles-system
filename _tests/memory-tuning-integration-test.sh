#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SYSTEM_MK="$ROOT_DIR/_mk/system.mk"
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

run_setup() {
    local name="$1" marker="$2" force="$3" conflict="${4:-0}"
    local root="$TMP_DIR/$name"
    local bin="$root/bin"
    mkdir -p "$bin" "$root/proc/sys/vm" "$root/etc"
    printf 'MemTotal: 31457280 kB\nMemAvailable: 4000000 kB\n' > "$root/proc/meminfo"
    printf '60\n' > "$root/proc/sys/vm/swappiness"
    cat > "$root/proc/swaps" <<'EOF'
Filename                                Type            Size            Used            Priority
/dev/nvme0n1p6                          partition       31457276        1000            -1
EOF
    cat > "$bin/uname" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' Linux
EOF
    cat > "$bin/nproc" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' 16
EOF
    cat > "$bin/sysctl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
    -w)
        printf '%s\n' "${2#*=}" > "$MEMORY_TUNING_ROOT/proc/sys/vm/swappiness"
        ;;
    -n)
        cat "$MEMORY_TUNING_ROOT/proc/sys/vm/swappiness"
        ;;
    *)
        exit 2
        ;;
esac
EOF
    cat > "$bin/sudo" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$SETUP_CALL_LOG"
exec "$@"
EOF
    cat > "$bin/mock-make" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'make %s\n' "$*" >> "$SETUP_CALL_LOG"
EOF
    chmod +x "$bin/uname" "$bin/nproc" "$bin/sysctl" "$bin/sudo" "$bin/mock-make"
    if [[ "$conflict" == 1 ]]; then
        printf 'vm.swappiness=25\n' > "$root/etc/sysctl.conf"
    fi

    cat > "$root/Makefile" <<'EOF'
MAKE := $(MOCK_MAKE)
define check_marker
$(SETUP_MARKER)
endef
IDEMPOTENCY_SKIP_MSG = setup already complete
include $(SYSTEM_MK)
EOF

    local output
    output="$(
        PATH="$bin:$PATH" \
        SYSTEM_MK="$SYSTEM_MK" \
        MOCK_MAKE="$bin/mock-make" \
        SETUP_MARKER="$marker" \
        SETUP_CALL_LOG="$root/calls.log" \
        MEMORY_TUNING_ROOT="$root" \
        MEMORY_TUNING_TEST_MODE=1 \
        MEMORY_TUNING_SYSCTL="$bin/sysctl" \
        make -s -f "$root/Makefile" system-setup ${force:+FORCE="$force"} 2>&1
    )" || fail "system-setup failed unexpectedly: $output"

    if [[ "$conflict" == 1 ]]; then
        assert_contains "$output" "ハードウェア適応型メモリ設定に失敗"
        assert_contains "$output" "Current vm.swappiness: 60"
        assert_contains "$output" "Managed config: absent"
        [[ "$(< "$root/proc/sys/vm/swappiness")" == 60 ]] || fail "unmanaged-setting conflict changed runtime swappiness"
        grep -Fxq 'vm.swappiness=25' "$root/etc/sysctl.conf" || fail "setup changed the unmanaged sysctl.conf"
    else
        assert_contains "$output" "Current vm.swappiness: 40"
        assert_contains "$output" "Managed config:"
        [[ "$(< "$root/proc/sys/vm/swappiness")" == 40 ]] || fail "adaptive swappiness was not applied"
        [[ ! -e "$root/etc/sysctl.conf" ]] || fail "setup created sysctl.conf"
    fi
    [[ "$(grep -cF '_scripts/memory-tuning.sh apply' "$root/calls.log" || true)" == 1 ]] ||
        fail "system-setup did not invoke apply exactly once"
    [[ "$(grep -cF '_scripts/memory-tuning.sh status' "$SYSTEM_MK" || true)" == 1 ]] ||
        fail "system-setup did not report status exactly once"
    if [[ -n "$force" || "$marker" == false ]]; then
        grep -qF 'make .system-setup-impl' "$root/calls.log" || fail "setup implementation did not continue"
    else
        if grep -qF 'make .system-setup-impl' "$root/calls.log"; then
            fail "completed setup unexpectedly ran the implementation"
        fi
    fi
}

if grep -Eq 'vm\.swappiness[[:space:]]*=[[:space:]]*10|sysctl vm\.swappiness=10|90%を超えるまでスワップ' "$SYSTEM_MK"; then
    fail "legacy fixed swappiness policy or inaccurate completion claim remains"
fi

run_setup "first-setup" false "" 0
run_setup "already-setup" true "" 0
run_setup "forced-setup" true 1 0
run_setup "conflicted-setup" false "" 1

printf 'memory tuning setup integration tests passed\n'
