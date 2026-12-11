#!/usr/bin/env bash
set -euo pipefail

ROOT="${MEMORY_TUNING_ROOT:-}"
SYSCTL_DIR="${ROOT}/etc/sysctl.d"
SYSCTL_CONF="${ROOT}/etc/sysctl.conf"
MEMINFO="${ROOT}/proc/meminfo"
SWAPS="${ROOT}/proc/swaps"
CONFIG="$SYSCTL_DIR/90-dotfiles-memory-tuning.conf"
STATE_DIR="${ROOT}/var/lib/dotfiles-system/memory-tuning"
ORIGINAL_VALUE="$STATE_DIR/original-swappiness"
CONFIG_CHECKSUM="$STATE_DIR/config.sha256"
SYSCTL_BIN="${MEMORY_TUNING_SYSCTL:-sysctl}"
MARKER="# Managed by dotfiles-system memory-tuning.sh"
MODE="apply"
DRY_RUN=0

usage() {
    printf 'Usage: %s [apply|status|restore] [--dry-run]\n' "${0##*/}"
}

has_unmanaged_swappiness_setting() {
    local config_file

    for config_file in \
        "$SYSCTL_CONF" \
        "${ROOT}"/etc/sysctl.d/*.conf \
        "${ROOT}"/run/sysctl.d/*.conf \
        "${ROOT}"/usr/local/lib/sysctl.d/*.conf \
        "${ROOT}"/usr/lib/sysctl.d/*.conf \
        "${ROOT}"/lib/sysctl.d/*.conf; do
        [[ -f "$config_file" ]] || continue
        [[ "$config_file" == "$CONFIG" ]] && continue
        if grep -Eq '^[[:space:]]*vm\.swappiness[[:space:]]*=' "$config_file"; then
            printf 'Refusing to apply vm.swappiness; unmanaged sysctl setting found in %s\n' "$config_file" >&2
            return 0
        fi
    done

    return 1
}

for arg in "$@"; do
    case "$arg" in
        apply|status|restore) MODE="$arg" ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

for required_command in uname awk; do
    if ! command -v "$required_command" >/dev/null 2>&1; then
        printf '⏭️  required command unavailable (%s); skipping memory tuning\n' "$required_command"
        exit 0
    fi
done

if [[ "$MODE" != status ]] || [[ -z "$ROOT" ]]; then
    for required_command in mkdir rm; do
        if ! command -v "$required_command" >/dev/null 2>&1; then
            printf '⏭️  required command unavailable (%s); skipping memory tuning\n' "$required_command"
            exit 0
        fi
    done
fi
if [[ "$MODE" == apply || "$MODE" == restore ]]; then
    for required_command in sha256sum install mktemp cp grep "$SYSCTL_BIN"; do
        if ! command -v "$required_command" >/dev/null 2>&1; then
            printf '⏭️  required command unavailable (%s); skipping memory tuning\n' "$required_command"
            exit 0
        fi
    done
fi

if [[ "$(uname -s)" != Linux ]]; then
    printf '⏭️  unsupported OS; skipping memory tuning\n'
    exit 0
fi

if [[ ! -r "$MEMINFO" ]]; then
    printf '⚠️  Cannot read %s; skipping memory tuning\n' "$MEMINFO" >&2
    exit 0
fi

mem_kb="$(awk '$1 == "MemTotal:" { print $2; exit }' "$MEMINFO")"
if [[ "$mem_kb" =~ ^[0-9]+$ ]] && (( mem_kb > 0 )); then
    mem_gib=$((mem_kb / 1048576))
    mem_known=1
else
    mem_gib=0
    mem_known=0
fi

if command -v nproc >/dev/null 2>&1; then
    cpu_threads="$(nproc 2>/dev/null || true)"
else
    cpu_threads=""
fi
[[ "$cpu_threads" =~ ^[0-9]+$ ]] || cpu_threads="unknown"

if [[ -r "$SWAPS" ]]; then
    if awk 'NR > 1 { found=1 } END { exit !found }' "$SWAPS"; then
        swap_state="enabled"
        if awk 'NR > 1 && $1 ~ /zram/ { found=1 } END { exit !found }' "$SWAPS"; then
            zram_state="enabled"
        else
            zram_state="not detected"
        fi
    else
        swap_state="disabled"
        zram_state="not detected"
    fi
else
    swap_state="unknown"
    zram_state="not detected"
fi

if (( ! mem_known )); then
    profile="balanced"
    swappiness=60
elif (( mem_kb <= 8 * 1024 * 1024 )); then
    profile="low-memory"
    swappiness=60
elif (( mem_kb <= 16 * 1024 * 1024 )); then
    profile="balanced"
    swappiness=50
elif [[ "$cpu_threads" =~ ^[0-9]+$ ]] && (( cpu_threads >= 8 )); then
    profile="high-memory"
    swappiness=40
else
    profile="balanced"
    swappiness=50
fi

printf 'Detected hardware and memory configuration:\n'
printf '  RAM: %s GiB%s\n' "$([[ "$mem_known" == 1 ]] && printf '%s' "$mem_gib" || printf 'unknown')" "$([[ "$mem_known" == 1 ]] || printf ' (fallback)')"
printf '  CPU threads: %s\n' "$cpu_threads"
printf '  Swap: %s\n' "$swap_state"
printf '  zram: %s\n' "$zram_state"
printf '  Profile: %s\n' "$profile"

case "$MODE" in
    status)
        printf '  Selected vm.swappiness: %s\n' "$swappiness"
        if [[ -r "$ROOT/proc/sys/vm/swappiness" ]]; then
            printf '  Current vm.swappiness: %s\n' "$(< "$ROOT/proc/sys/vm/swappiness")"
        elif [[ -z "$ROOT" && -r /proc/sys/vm/swappiness ]]; then
            printf '  Current vm.swappiness: %s\n' "$(< /proc/sys/vm/swappiness)"
        else
            printf '  Current vm.swappiness: unknown\n'
        fi
        if [[ -f "$CONFIG" ]]; then
            printf '  Managed config: %s\n' "$CONFIG"
        else
            printf '  Managed config: absent\n'
        fi
        exit 0
        ;;
    restore)
        if [[ ! -e "$CONFIG" ]]; then
            printf 'No managed memory tuning configuration to restore\n'
            exit 0
        fi
        if ! grep -Fxq "$MARKER" "$CONFIG"; then
            printf 'Refusing to remove configuration without ownership marker: %s\n' "$CONFIG" >&2
            exit 1
        fi
        if [[ ! -r "$ORIGINAL_VALUE" ]]; then
            printf 'Missing original value record: %s\n' "$ORIGINAL_VALUE" >&2
            exit 1
        fi
        if [[ ! -r "$CONFIG_CHECKSUM" ]] ||
            [[ "$(sha256sum "$CONFIG" | awk '{print $1}')" != "$(< "$CONFIG_CHECKSUM")" ]]; then
            printf 'Refusing to remove modified configuration: %s\n' "$CONFIG" >&2
            exit 1
        fi
        original="$(< "$ORIGINAL_VALUE")"
        if [[ ! "$original" =~ ^[0-9]+$ ]]; then
            printf 'Invalid original value record: %s\n' "$ORIGINAL_VALUE" >&2
            exit 1
        fi
        if (( DRY_RUN )); then
            printf 'Dry-run: would restore the previous vm.swappiness value and remove %s\n' "$CONFIG"
            exit 0
        fi
        if (( EUID != 0 )) && [[ "${MEMORY_TUNING_TEST_MODE:-0}" != 1 ]]; then
            printf 'Run restore with root privileges\n' >&2
            exit 1
        fi
        "$SYSCTL_BIN" -w "vm.swappiness=$original" >/dev/null
        rm -- "$CONFIG"
        rm -f -- "$ORIGINAL_VALUE" "$CONFIG_CHECKSUM"
        rmdir "$STATE_DIR" 2>/dev/null || true
        printf 'Restored defaults by removing %s\n' "$CONFIG"
        exit 0
        ;;
    apply)
        printf '  Selected setting: vm.swappiness=%s\n' "$swappiness"
        if (( DRY_RUN )); then
            printf 'Dry-run: no changes made\n'
            exit 0
        fi
        if (( EUID != 0 )) && [[ "${MEMORY_TUNING_TEST_MODE:-0}" != 1 ]]; then
            printf 'Run apply with root privileges (or use --dry-run)\n' >&2
            exit 1
        fi
        if has_unmanaged_swappiness_setting; then
            exit 1
        fi
        mkdir -p "$SYSCTL_DIR"
        if [[ -e "$CONFIG" ]] && ! grep -Fxq "$MARKER" "$CONFIG"; then
            printf 'Refusing to overwrite configuration without ownership marker: %s\n' "$CONFIG" >&2
            exit 1
        fi
        if [[ -e "$CONFIG" ]] &&
            { [[ ! -r "$CONFIG_CHECKSUM" ]] ||
                [[ "$(sha256sum "$CONFIG" | awk '{print $1}')" != "$(< "$CONFIG_CHECKSUM")" ]]; }; then
            printf 'Refusing to overwrite modified configuration: %s\n' "$CONFIG" >&2
            exit 1
        fi
        pre_apply_value="$("$SYSCTL_BIN" -n vm.swappiness)" || {
            printf 'Cannot read current vm.swappiness value\n' >&2
            exit 1
        }
        if [[ ! "$pre_apply_value" =~ ^[0-9]+$ ]]; then
            printf 'Invalid current vm.swappiness value: %s\n' "$pre_apply_value" >&2
            exit 1
        fi
        state_dir_was_absent=0
        [[ -d "$STATE_DIR" ]] || state_dir_was_absent=1
        if ! mkdir -p "$SYSCTL_DIR" "$STATE_DIR"; then
            printf 'Cannot create memory tuning state directories\n' >&2
            (( ! state_dir_was_absent )) || rmdir "$STATE_DIR" 2>/dev/null || true
            exit 1
        fi
        backup_dir="$(mktemp -d "$STATE_DIR/.apply-rollback.XXXXXX")" || {
            printf 'Cannot create memory tuning rollback snapshot\n' >&2
            (( ! state_dir_was_absent )) || rmdir "$STATE_DIR" 2>/dev/null || true
            exit 1
        }
        temporary=""
        original_temporary=""
        checksum_temporary=""
        config_existed=0
        original_existed=0
        checksum_existed=0
        runtime_may_have_changed=0
        preserve_recovery=0
        cleanup_apply() {
            [[ -z "$temporary" ]] || rm -f -- "$temporary" || true
            [[ -z "$original_temporary" ]] || rm -f -- "$original_temporary" || true
            [[ -z "$checksum_temporary" ]] || rm -f -- "$checksum_temporary" || true
            if (( ! preserve_recovery )); then
                rm -f -- "$backup_dir/config" "$backup_dir/original-swappiness" "$backup_dir/config.sha256" 2>/dev/null || true
                rmdir "$backup_dir" 2>/dev/null || true
                if (( state_dir_was_absent )); then
                    rmdir "$STATE_DIR" 2>/dev/null || true
                fi
            fi
        }
        rollback_apply() {
            local rollback_failed=0

            if (( runtime_may_have_changed )) &&
                ! "$SYSCTL_BIN" -w "vm.swappiness=$pre_apply_value" >/dev/null; then
                printf 'Rollback of vm.swappiness=%s failed\n' "$pre_apply_value" >&2
                rollback_failed=1
            fi
            if (( ! rollback_failed )); then
                if (( config_existed )); then
                    install -m 0644 "$backup_dir/config" "$CONFIG" || rollback_failed=1
                else
                    rm -f -- "$CONFIG" || rollback_failed=1
                fi
                if (( original_existed )); then
                    install -m 0644 "$backup_dir/original-swappiness" "$ORIGINAL_VALUE" || rollback_failed=1
                else
                    rm -f -- "$ORIGINAL_VALUE" || rollback_failed=1
                fi
                if (( checksum_existed )); then
                    install -m 0644 "$backup_dir/config.sha256" "$CONFIG_CHECKSUM" || rollback_failed=1
                else
                    rm -f -- "$CONFIG_CHECKSUM" || rollback_failed=1
                fi
            fi
            if (( rollback_failed )); then
                preserve_recovery=1
                printf 'Apply rollback incomplete; recovery evidence retained in %s\n' "$backup_dir" >&2
                return 1
            fi
            return 0
        }
        trap cleanup_apply EXIT

        if [[ -e "$ORIGINAL_VALUE" ]]; then
            original="$(< "$ORIGINAL_VALUE")"
            if [[ ! "$original" =~ ^[0-9]+$ ]]; then
                printf 'Invalid recorded vm.swappiness value: %s\n' "$ORIGINAL_VALUE" >&2
                exit 1
            fi
            original_existed=1
        fi
        if [[ -e "$CONFIG" ]]; then
            cp -p -- "$CONFIG" "$backup_dir/config" || {
                printf 'Cannot snapshot managed memory tuning configuration\n' >&2
                exit 1
            }
            config_existed=1
        fi
        if (( original_existed )); then
            cp -p -- "$ORIGINAL_VALUE" "$backup_dir/original-swappiness" || {
                printf 'Cannot snapshot original vm.swappiness value\n' >&2
                exit 1
            }
        fi
        if [[ -e "$CONFIG_CHECKSUM" ]]; then
            cp -p -- "$CONFIG_CHECKSUM" "$backup_dir/config.sha256" || {
                printf 'Cannot snapshot managed configuration checksum\n' >&2
                exit 1
            }
            checksum_existed=1
        fi

        temporary="$(mktemp "$SYSCTL_DIR/.90-dotfiles-memory-tuning.XXXXXX")" || {
            printf 'Cannot create temporary managed configuration\n' >&2
            exit 1
        }
        original_temporary="$(mktemp "$STATE_DIR/.original-swappiness.XXXXXX")" || {
            printf 'Cannot create temporary original value record\n' >&2
            exit 1
        }
        checksum_temporary="$(mktemp "$STATE_DIR/.config.sha256.XXXXXX")" || {
            printf 'Cannot create temporary configuration checksum\n' >&2
            exit 1
        }
        {
            printf '%s\n' "$MARKER"
            printf '# Profile: %s; RAM: %s GiB; CPU threads: %s; swap: %s; zram: %s\n' "$profile" "$mem_gib" "$cpu_threads" "$swap_state" "$zram_state"
            printf 'vm.swappiness = %s\n' "$swappiness"
        } > "$temporary"
        printf '%s\n' "${original:-$pre_apply_value}" > "$original_temporary" || {
            printf 'Cannot stage original vm.swappiness value\n' >&2
            exit 1
        }
        sha256sum "$temporary" | awk '{print $1}' > "$checksum_temporary" || {
            printf 'Cannot stage managed configuration checksum\n' >&2
            exit 1
        }

        if (( ! original_existed )); then
            if ! install -m 0644 "$original_temporary" "$ORIGINAL_VALUE"; then
                printf 'Failed to persist original vm.swappiness value\n' >&2
                rollback_apply || true
                exit 1
            fi
        fi
        if ! install -m 0644 "$temporary" "$CONFIG"; then
            printf 'Failed to persist managed memory tuning configuration\n' >&2
            rollback_apply || true
            exit 1
        fi
        if ! install -m 0644 "$checksum_temporary" "$CONFIG_CHECKSUM"; then
            printf 'Failed to persist managed configuration checksum\n' >&2
            rollback_apply || true
            exit 1
        fi

        runtime_may_have_changed=1
        if ! "$SYSCTL_BIN" -w "vm.swappiness=$swappiness"; then
            rollback_apply || true
            printf 'Failed to apply vm.swappiness=%s\n' "$swappiness" >&2
            exit 1
        fi
        if ! actual="$("$SYSCTL_BIN" -n vm.swappiness)"; then
            rollback_apply || true
            printf 'Cannot verify vm.swappiness after applying setting\n' >&2
            exit 1
        fi
        if [[ "$actual" != "$swappiness" ]]; then
            rollback_apply || true
            printf 'Failed to verify vm.swappiness: expected %s, got %s\n' "$swappiness" "$actual" >&2
            exit 1
        fi
        printf 'Applied profile %s (vm.swappiness=%s)\n' "$profile" "$swappiness"
        ;;
esac
