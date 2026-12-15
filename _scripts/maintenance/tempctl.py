#!/usr/bin/env python3
"""Read-only storage observation primitives and temporary quota diagnostics."""

import ctypes
import argparse
import errno
import json
import os
import platform
import re
import sys
import time


SYS_QUOTACTL_FD = 443
Q_GETQUOTA = 0x800007
USRQUOTA = 0
QCMD_GETQUOTA_USER = (Q_GETQUOTA << 8) | USRQUOTA

DQBLK_VALID_BLOCK_LIMITS = 1
DQBLK_VALID_SPACE = 2
DQBLK_VALID_INODE_LIMITS = 4
DQBLK_VALID_INODES = 8
DQBLK_VALID_BLOCK_GRACE = 16
DQBLK_VALID_INODE_GRACE = 32

GiB = 1024**3


class Dqblk(ctypes.Structure):
    _fields_ = [
        ("bhardlimit", ctypes.c_uint64),
        ("bsoftlimit", ctypes.c_uint64),
        ("curspace", ctypes.c_uint64),
        ("ihardlimit", ctypes.c_uint64),
        ("isoftlimit", ctypes.c_uint64),
        ("curinodes", ctypes.c_uint64),
        ("btime", ctypes.c_uint64),
        ("itime", ctypes.c_uint64),
        ("valid", ctypes.c_uint32),
    ]


def _abi_supported():
    return (
        sys.platform.startswith("linux")
        and platform.machine().lower() in {"x86_64", "amd64"}
        and ctypes.sizeof(ctypes.c_void_p) == 8
        and ctypes.sizeof(ctypes.c_long) == 8
        and sys.byteorder == "little"
        and ctypes.sizeof(Dqblk) == 72
        and Dqblk.valid.offset == 64
    )


def quota_error(error_number, uid):
    if error_number in {errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP}:
        state = "UNSUPPORTED"
    elif error_number in {
        errno.EPERM,
        errno.EACCES,
        errno.ESRCH,
        errno.EINVAL,
    }:
        state = "UNKNOWN"
    else:
        state = "ERROR"
    return {
        "state": state,
        "uid": uid,
        "valid_mask": None,
        "used_bytes": None,
        "block_soft_limit_bytes": None,
        "block_hard_limit_bytes": None,
        "used_inodes": None,
        "inode_soft_limit": None,
        "inode_hard_limit": None,
        "block_grace_expiry": None,
        "inode_grace_expiry": None,
        "errno": error_number,
        "reason": errno.errorcode.get(error_number, "quota query failed"),
    }


def decode_quota(raw, uid):
    valid = raw.valid
    fields = {
        "state": "AVAILABLE",
        "uid": uid,
        "valid_mask": valid,
        "used_bytes": raw.curspace if valid & DQBLK_VALID_SPACE else None,
        "block_soft_limit_bytes": (
            raw.bsoftlimit * 1024 if valid & DQBLK_VALID_BLOCK_LIMITS else None
        ),
        "block_hard_limit_bytes": (
            raw.bhardlimit * 1024 if valid & DQBLK_VALID_BLOCK_LIMITS else None
        ),
        "used_inodes": raw.curinodes if valid & DQBLK_VALID_INODES else None,
        "inode_soft_limit": (
            raw.isoftlimit if valid & DQBLK_VALID_INODE_LIMITS else None
        ),
        "inode_hard_limit": (
            raw.ihardlimit if valid & DQBLK_VALID_INODE_LIMITS else None
        ),
        "block_grace_expiry": raw.btime if valid & DQBLK_VALID_BLOCK_GRACE else None,
        "inode_grace_expiry": raw.itime if valid & DQBLK_VALID_INODE_GRACE else None,
        "errno": None,
        "reason": None,
    }
    required = (
        DQBLK_VALID_SPACE
        | DQBLK_VALID_BLOCK_LIMITS
        | DQBLK_VALID_INODES
        | DQBLK_VALID_INODE_LIMITS
    )
    if valid & required != required:
        fields["state"] = "UNKNOWN"
        fields["reason"] = "quota response lacks required valid fields"
    return fields


def query_user_quota(fd, uid, fs_type):
    if fs_type != "tmpfs":
        return quota_error(errno.EOPNOTSUPP, uid)
    if not _abi_supported():
        return quota_error(errno.ENOSYS, uid)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        syscall = libc.syscall
        syscall.argtypes = [
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(Dqblk),
        ]
        syscall.restype = ctypes.c_long
        raw = Dqblk()
        ctypes.set_errno(0)
        result = syscall(
            SYS_QUOTACTL_FD,
            fd,
            QCMD_GETQUOTA_USER,
            uid,
            ctypes.byref(raw),
        )
        if result == -1:
            return quota_error(ctypes.get_errno(), uid)
        return decode_quota(raw, uid)
    except (AttributeError, OSError) as exc:
        return quota_error(getattr(exc, "errno", errno.ENOSYS) or errno.ENOSYS, uid)


def filesystem_metrics(vfs):
    result = {
        "state": "UNKNOWN",
        "total_bytes": None,
        "used_bytes": None,
        "available_bytes": None,
        "total_inodes": None,
        "used_inodes": None,
        "available_inodes": None,
        "readonly": None,
    }
    try:
        frsize = vfs.f_frsize
        if frsize <= 0 or vfs.f_blocks <= 0:
            return result
        if not (
            0 <= vfs.f_bfree <= vfs.f_blocks
            and 0 <= vfs.f_bavail <= vfs.f_bfree
            and 0 <= vfs.f_ffree <= vfs.f_files
            and 0 <= vfs.f_favail <= vfs.f_ffree
            and vfs.f_files > 0
        ):
            return result
        used_bytes = (vfs.f_blocks - vfs.f_bfree) * frsize
        available_bytes = vfs.f_bavail * frsize
        used_inodes = vfs.f_files - vfs.f_ffree
        available_inodes = vfs.f_favail
        if used_bytes + available_bytes <= 0 or used_inodes + available_inodes <= 0:
            return result
        result.update(
            {
                "state": "AVAILABLE",
                "total_bytes": vfs.f_blocks * frsize,
                "used_bytes": used_bytes,
                "available_bytes": available_bytes,
                "total_inodes": vfs.f_files,
                "used_inodes": used_inodes,
                "available_inodes": available_inodes,
                "readonly": bool(vfs.f_flag & getattr(os, "ST_RDONLY", 1)),
            }
        )
    except (AttributeError, OverflowError, TypeError, ValueError):
        return result
    return result


def _decode_mount_field(value):
    return re.sub(
        r"\\(040|011|012|134)",
        lambda match: chr(int(match.group(1), 8)),
        value,
    )


def _read_mountinfo():
    mounts = {}
    with open("/proc/self/mountinfo", encoding="utf-8") as mountinfo:
        for line in mountinfo:
            left, separator, right = line.rstrip("\n").partition(" - ")
            if not separator:
                continue
            before = left.split()
            after = right.split()
            if len(before) < 6 or len(after) < 3:
                continue
            mounts[before[0]] = {
                "mount_id": before[0],
                "major_minor": before[2],
                "mount_point": _decode_mount_field(before[4]),
                "mount_options": set(before[5].split(",")),
                "fs_type": after[0],
                "source": _decode_mount_field(after[1]),
                "super_options": set(after[2].split(",")),
            }
    return mounts


def _fd_mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="utf-8") as fdinfo:
        for line in fdinfo:
            if line.startswith("mnt_id:"):
                return line.split(":", 1)[1].strip()
    raise OSError(errno.EIO, "fdinfo lacks mount id")


def _unknown_applicability(reason):
    return {"state": "UNKNOWN", "reason": reason}


def quota_applicability(fs_type, mount_options, kernel_tmpfs_quota_supported):
    if fs_type == "tmpfs":
        group = (
            {"state": "UNKNOWN", "reason": "group quota is enabled but not queried"}
            if "grpquota" in mount_options or "quota" in mount_options
            else {
                "state": "NOT_APPLICABLE",
                "reason": "effective tmpfs options do not enable grpquota",
            }
        )
        project = (
            {
                "state": "NOT_APPLICABLE",
                "reason": "Linux 7.0 tmpfs quota interface supports user/group only",
            }
            if kernel_tmpfs_quota_supported
            else _unknown_applicability("tmpfs quota support is unverified")
        )
        return {"group": group, "project": project}
    if "noquota" in mount_options:
        not_applicable = {
            "state": "NOT_APPLICABLE",
            "reason": "active filesystem options explicitly report noquota",
        }
        return {"group": not_applicable.copy(), "project": not_applicable.copy()}
    unknown = _unknown_applicability(
        "quota applicability is not established for this filesystem"
    )
    return {"group": unknown.copy(), "project": unknown.copy()}


def _tmpfs_project_quota_implementation_verified():
    return platform.release().split("-", 1)[0] == "7.0.0"


def _ext4_noquota_confirmed(mount):
    device_number = mount.get("major_minor", "")
    if not re.fullmatch(r"[0-9]+:[0-9]+", device_number):
        return False
    device_path = os.path.realpath(f"/sys/dev/block/{device_number}")
    device_name = os.path.basename(device_path)
    try:
        with open(
            f"/proc/fs/ext4/{device_name}/options",
            encoding="utf-8",
        ) as options_file:
            return any(line.strip() == "noquota" for line in options_file)
    except OSError:
        return False


def _empty_quota_state(state, reason):
    return {"state": state, "reason": reason}


def observe(path):
    observed_at = int(time.time())
    uid = os.getuid()
    observation = {
        "path": path,
        "resolved_path": None,
        "mount_id": None,
        "mount_namespace": None,
        "fs_type": None,
        "uid": uid,
        "observed_at": observed_at,
        "filesystem": {
            "state": "UNKNOWN",
            "total_bytes": None,
            "used_bytes": None,
            "available_bytes": None,
            "total_inodes": None,
            "used_inodes": None,
            "available_inodes": None,
            "readonly": None,
        },
        "quota": {
            "user": _empty_quota_state("UNKNOWN", "not observed"),
            "group": _empty_quota_state("UNKNOWN", "not observed"),
            "project": _empty_quota_state("UNKNOWN", "not observed"),
        },
        "errors": [],
    }
    if not _abi_supported():
        observation["filesystem"]["state"] = "UNSUPPORTED"
        observation["quota"] = {
            key: _empty_quota_state("UNSUPPORTED", "unsupported OS or ABI")
            for key in ("user", "group", "project")
        }
        observation["errors"].append("unsupported OS or ABI")
        return observation
    if os.getuid() != os.geteuid():
        observation["errors"].append("real and effective UIDs differ")
        return observation
    try:
        fd = os.open(
            path,
            os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC,
        )
    except OSError as exc:
        observation["errors"].append(
            {"operation": "open", "errno": exc.errno, "reason": str(exc)}
        )
        return observation

    try:
        observation["resolved_path"] = os.readlink(f"/proc/self/fd/{fd}")
        observation["mount_namespace"] = os.readlink("/proc/self/ns/mnt")
        mount_id = _fd_mount_id(fd)
        mount = _read_mountinfo().get(mount_id)
        if mount is None:
            raise OSError(errno.ESTALE, "fd mount id is absent from mountinfo")
        observation["mount_id"] = mount_id
        observation["fs_type"] = mount["fs_type"]
        if os.path.realpath(path) != os.path.realpath(observation["resolved_path"]):
            raise OSError(errno.ESTALE, "path identity changed during observation")
        observation["filesystem"] = filesystem_metrics(os.fstatvfs(fd))
        if observation["filesystem"]["state"] != "AVAILABLE":
            observation["errors"].append("filesystem metrics are incomplete")

        quota_mount_options = mount["mount_options"] | mount["super_options"]
        if mount["fs_type"] == "ext4" and _ext4_noquota_confirmed(mount):
            quota_mount_options = quota_mount_options | {"noquota"}
        if mount["fs_type"] == "tmpfs":
            observation["quota"]["user"] = query_user_quota(
                fd, uid, mount["fs_type"]
            )
        elif "noquota" in quota_mount_options:
            observation["quota"]["user"] = _empty_quota_state(
                "NOT_APPLICABLE",
                "active ext4 options explicitly report noquota",
            )
        else:
            observation["quota"]["user"] = _empty_quota_state(
                "UNKNOWN",
                "quota support for this filesystem is not observed",
            )

        applicability = quota_applicability(
            mount["fs_type"],
            quota_mount_options,
            kernel_tmpfs_quota_supported=(
                mount["fs_type"] == "tmpfs"
                and _tmpfs_project_quota_implementation_verified()
            ),
        )
        observation["quota"]["group"] = applicability["group"]
        observation["quota"]["project"] = applicability["project"]
        if os.getuid() != os.geteuid():
            raise OSError(errno.EPERM, "effective UID changed during observation")
    except OSError as exc:
        observation["filesystem"] = {
            "state": "UNKNOWN",
            "total_bytes": None,
            "used_bytes": None,
            "available_bytes": None,
            "total_inodes": None,
            "used_inodes": None,
            "available_inodes": None,
            "readonly": None,
        }
        observation["errors"].append(
            {"operation": "observe", "errno": exc.errno, "reason": str(exc)}
        )
        observation["quota"] = {
            key: _empty_quota_state("UNKNOWN", "mount identity could not be verified")
            for key in ("user", "group", "project")
        }
    finally:
        os.close(fd)
    return observation


def _reason(path, code, metric, **details):
    return {"path": path, "code": code, "metric": metric, **details}


def _usage_code(used, remaining):
    denominator = used + remaining
    if used < 0 or remaining < 0 or denominator <= 0:
        return None
    if used * 100 >= denominator * 90:
        return "USAGE_CRITICAL"
    if used * 100 >= denominator * 75:
        return "USAGE_WARNING"
    return None


def _valid_quota(quota):
    required = (
        "used_bytes",
        "block_soft_limit_bytes",
        "block_hard_limit_bytes",
        "used_inodes",
        "inode_soft_limit",
        "inode_hard_limit",
    )
    return all(
        key in quota and isinstance(quota[key], int) and quota[key] >= 0
        for key in required
    )


def evaluate(observations, required_bytes, required_inodes, now):
    reasons = []
    if (
        not isinstance(observations, list)
        or not observations
        or not isinstance(required_bytes, int)
        or isinstance(required_bytes, bool)
        or required_bytes <= 0
        or not isinstance(required_inodes, int)
        or isinstance(required_inodes, bool)
        or required_inodes <= 0
        or not isinstance(now, int)
        or isinstance(now, bool)
    ):
        return {
            "decision": "HOLD",
            "exit_code": 40,
            "reasons": [_reason(None, "INVALID_INPUT", "input")],
        }

    hold_codes = set()
    warnings = False
    for observation in observations:
        if not isinstance(observation, dict) or not isinstance(
            observation.get("path"), str
        ):
            reasons.append(_reason(None, "HOLD_UNKNOWN", "observation"))
            hold_codes.add("HOLD_UNKNOWN")
            continue
        path = observation["path"]
        filesystem = observation.get("filesystem")
        quota_types = observation.get("quota")
        if not isinstance(filesystem, dict) or not isinstance(quota_types, dict):
            reasons.append(_reason(path, "HOLD_UNKNOWN", "observation"))
            hold_codes.add("HOLD_UNKNOWN")
            continue

        if filesystem.get("state") != "AVAILABLE":
            reasons.append(_reason(path, "HOLD_UNKNOWN", "filesystem"))
            hold_codes.add("HOLD_UNKNOWN")
        else:
            available_bytes = filesystem.get("available_bytes")
            used_bytes = filesystem.get("used_bytes")
            available_inodes = filesystem.get("available_inodes")
            used_inodes = filesystem.get("used_inodes")
            if not all(
                isinstance(value, int) and value >= 0
                for value in (
                    available_bytes,
                    used_bytes,
                    available_inodes,
                    used_inodes,
                )
            ):
                reasons.append(_reason(path, "HOLD_UNKNOWN", "filesystem"))
                hold_codes.add("HOLD_UNKNOWN")
            else:
                usage = _usage_code(used_bytes, available_bytes)
                if usage:
                    reasons.append(
                        _reason(path, usage, "filesystem_bytes", used=used_bytes)
                    )
                    warnings = True
                if filesystem.get("readonly") is True:
                    reasons.append(
                        _reason(path, "HOLD_CAPACITY", "readonly", value=True)
                    )
                    hold_codes.add("HOLD_CAPACITY")
                elif filesystem.get("readonly") is not False:
                    reasons.append(_reason(path, "HOLD_UNKNOWN", "readonly"))
                    hold_codes.add("HOLD_UNKNOWN")
                elif available_bytes < required_bytes:
                    reasons.append(
                        _reason(
                            path,
                            "HOLD_CAPACITY",
                            "filesystem_bytes",
                            available=available_bytes,
                            required=required_bytes,
                        )
                    )
                    hold_codes.add("HOLD_CAPACITY")

                usage = _usage_code(used_inodes, available_inodes)
                if usage:
                    reasons.append(
                        _reason(path, usage, "filesystem_inodes", used=used_inodes)
                    )
                    warnings = True
                if available_inodes < required_inodes:
                    reasons.append(
                        _reason(
                            path,
                            "HOLD_INODE",
                            "filesystem_inodes",
                            available=available_inodes,
                            required=required_inodes,
                        )
                    )
                    hold_codes.add("HOLD_INODE")

        for quota_name in ("user", "group", "project"):
            quota = quota_types.get(quota_name)
            if not isinstance(quota, dict):
                reasons.append(
                    _reason(path, "HOLD_UNKNOWN", f"quota_{quota_name}")
                )
                hold_codes.add("HOLD_UNKNOWN")
                continue
            state = quota.get("state")
            if state == "NOT_APPLICABLE":
                continue
            if state != "AVAILABLE":
                reasons.append(
                    _reason(
                        path,
                        "HOLD_UNKNOWN",
                        f"quota_{quota_name}",
                        state=state or "UNKNOWN",
                        errno=quota.get("errno"),
                        reason=quota.get("reason"),
                    )
                )
                hold_codes.add("HOLD_UNKNOWN")
                continue
            if quota_name != "user" or not _valid_quota(quota):
                reasons.append(
                    _reason(path, "HOLD_UNKNOWN", f"quota_{quota_name}")
                )
                hold_codes.add("HOLD_UNKNOWN")
                continue
            required_valid = (
                DQBLK_VALID_SPACE
                | DQBLK_VALID_BLOCK_LIMITS
                | DQBLK_VALID_INODES
                | DQBLK_VALID_INODE_LIMITS
            )
            if (
                not isinstance(quota.get("valid_mask"), int)
                or quota["valid_mask"] & required_valid != required_valid
            ):
                reasons.append(_reason(path, "HOLD_UNKNOWN", "quota_user_validity"))
                hold_codes.add("HOLD_UNKNOWN")
                continue

            for metric, used_key, soft_key, hard_key, demand in (
                (
                    "quota_user_bytes",
                    "used_bytes",
                    "block_soft_limit_bytes",
                    "block_hard_limit_bytes",
                    required_bytes,
                ),
                (
                    "quota_user_inodes",
                    "used_inodes",
                    "inode_soft_limit",
                    "inode_hard_limit",
                    required_inodes,
                ),
            ):
                used = quota[used_key]
                limits = [quota[key] for key in (soft_key, hard_key) if quota[key] > 0]
                if not limits:
                    continue
                limit = min(limits)
                remaining = max(0, limit - used)
                usage = _usage_code(used, remaining)
                if usage:
                    reasons.append(_reason(path, usage, metric, used=used, limit=limit))
                    warnings = True
                if used >= limit or remaining < demand:
                    reasons.append(
                        _reason(
                            path,
                            "HOLD_QUOTA",
                            metric,
                            used=used,
                            limit=limit,
                            available=remaining,
                            required=demand,
                        )
                    )
                    hold_codes.add("HOLD_QUOTA")
                grace_key = (
                    "block_grace_expiry"
                    if metric == "quota_user_bytes"
                    else "inode_grace_expiry"
                )
                grace = quota.get(grace_key)
                soft_limit = quota[soft_key]
                if soft_limit > 0 and used >= soft_limit and grace is None:
                    reasons.append(
                        _reason(path, "HOLD_UNKNOWN", f"{metric}_grace")
                    )
                    hold_codes.add("HOLD_UNKNOWN")

    if "HOLD_UNKNOWN" in hold_codes:
        return {"decision": "HOLD", "exit_code": 23, "reasons": reasons}
    if "HOLD_QUOTA" in hold_codes:
        return {"decision": "HOLD", "exit_code": 22, "reasons": reasons}
    if "HOLD_INODE" in hold_codes:
        return {"decision": "HOLD", "exit_code": 21, "reasons": reasons}
    if "HOLD_CAPACITY" in hold_codes:
        return {"decision": "HOLD", "exit_code": 20, "reasons": reasons}
    if warnings:
        return {"decision": "WARN", "exit_code": 10, "reasons": reasons}
    return {"decision": "ALLOW", "exit_code": 0, "reasons": reasons}


def default_paths():
    paths = ["/tmp", "/dev/shm", "/var/tmp"]  # nosec S5443: observe() opens directories read-only with O_PATH.
    home = os.environ.get("HOME", "")
    if home:
        paths.append(home)
    paths.append(os.getcwd())
    tmpdir = os.environ.get("TMPDIR", "")  # nosec S5443: TMPDIR is only observed; no files are created or written.
    if tmpdir:
        paths.append(tmpdir if os.path.isabs(tmpdir) else os.path.join(os.getcwd(), tmpdir))
    return list(dict.fromkeys(paths))


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(40, f"{self.prog}: error: {message}\n")


def _build_parser():
    parser = _ArgumentParser(
        prog="tempctl.py",
        description="Read-only temporary storage diagnostics and task preflight.",
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)
    for name in ("status", "doctor"):
        subparser = commands.add_parser(name, help=f"observe storage using {name}")
        subparser.add_argument("--path", action="append", dest="paths")
        subparser.add_argument("--json", action="store_true")
    preflight = commands.add_parser("preflight", help="evaluate a declared task budget")
    preflight.add_argument("--path", action="append", dest="paths", required=True)
    preflight.add_argument("--required-bytes", required=True)
    preflight.add_argument("--required-inodes", required=True)
    preflight.add_argument("--json", action="store_true")
    return parser


def _positive_decimal(value, name):
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"{name} must be a positive decimal integer")
    parsed = int(value)
    if parsed <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return parsed


def _coverage(observations):
    if not observations:
        return "PARTIAL"
    required_states = ("user", "group", "project")
    for observation in observations:
        if observation.get("errors"):
            return "PARTIAL"
        if observation.get("filesystem", {}).get("state") != "AVAILABLE":
            return "PARTIAL"
        quota = observation.get("quota", {})
        if any(
            quota.get(name, {}).get("state")
            not in {"AVAILABLE", "NOT_APPLICABLE"}
            for name in required_states
        ):
            return "PARTIAL"
    return "COMPLETE"


def _observation_health(observation):
    filesystem = observation.get("filesystem", {})
    quota = observation.get("quota", {}).get("user", {})
    findings = []
    unknown = filesystem.get("state") != "AVAILABLE"

    for metric, used_key, available_key in (
        ("filesystem_bytes", "used_bytes", "available_bytes"),
        ("filesystem_inodes", "used_inodes", "available_inodes"),
    ):
        used = filesystem.get(used_key)
        available = filesystem.get(available_key)
        if isinstance(used, int) and isinstance(available, int):
            code = _usage_code(used, available)
            if code:
                findings.append({"code": code, "metric": metric})
        else:
            unknown = True

    if quota.get("state") == "AVAILABLE" and _valid_quota(quota):
        for metric, used_key, soft_key, hard_key in (
            (
                "quota_user_bytes",
                "used_bytes",
                "block_soft_limit_bytes",
                "block_hard_limit_bytes",
            ),
            (
                "quota_user_inodes",
                "used_inodes",
                "inode_soft_limit",
                "inode_hard_limit",
            ),
        ):
            limits = [quota[key] for key in (soft_key, hard_key) if quota[key] > 0]
            if limits:
                used = quota[used_key]
                limit = min(limits)
                code = _usage_code(used, max(0, limit - used))
                if code:
                    findings.append({"code": code, "metric": metric})
    elif quota.get("state") != "NOT_APPLICABLE":
        unknown = True

    if any(item["code"] == "USAGE_CRITICAL" for item in findings):
        state = "CRITICAL"
    elif findings:
        state = "WARNING"
    elif unknown:
        state = "UNKNOWN"
    else:
        state = "NORMAL"
    return {"state": state, "reasons": findings}


def _envelope(command, observations, preflight=None, errors=None):
    observations = [
        {**observation, "health": _observation_health(observation)}
        for observation in observations
    ]
    result = {
        "schema_version": 1,
        "command": command,
        "coverage": _coverage(observations),
        "observations": observations,
        "preflight": preflight,
        "write_probe": "NOT_PERFORMED",
    }
    if errors:
        result["errors"] = errors
    return result


def _print_human(command, observations, preflight):
    print(f"coverage={_coverage(observations)}")
    for observation in observations:
        fs = observation.get("filesystem", {})
        health = _observation_health(observation)
        health_reasons = ",".join(item["code"] for item in health["reasons"]) or "-"
        print(
            f"{observation.get('path')}: {observation.get('fs_type') or 'UNKNOWN'} "
            f"filesystem={fs.get('state')} "
            f"health={health['state']} health_reasons={health_reasons} "
            f"available_bytes={fs.get('available_bytes')} "
            f"available_inodes={fs.get('available_inodes')} "
            f"readonly={fs.get('readonly')}"
        )
        for quota_name, quota in observation.get("quota", {}).items():
            print(
                f"  quota.{quota_name}={quota.get('state')} "
                f"reason={quota.get('reason') or '-'}"
            )
        for error in observation.get("errors", []):
            print(f"  observation_error={error}", file=sys.stderr)
    if command == "doctor":
        print(
            "Limitations: read-only point-in-time metadata; no write probe, "
            "memory-pressure guarantee, ACL/MAC check, or future-space guarantee."
        )
    if preflight is not None:
        print(
            f"preflight={preflight['decision']} exit_code={preflight['exit_code']}"
        )
        for reason in preflight["reasons"]:
            print(
                f"  {reason.get('path')}: {reason['code']} "
                f"metric={reason['metric']}"
            )


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    command = args.command
    json_output = args.json
    try:
        if command == "preflight":
            required_bytes = _positive_decimal(args.required_bytes, "--required-bytes")
            required_inodes = _positive_decimal(args.required_inodes, "--required-inodes")
            paths = list(dict.fromkeys(args.paths))
        else:
            paths = list(dict.fromkeys(args.paths)) if args.paths else default_paths()
        if not paths or any(not path for path in paths):
            raise ValueError("at least one non-empty path is required")
        observations = [observe(path) for path in paths]
        preflight = None
        if command == "preflight":
            preflight = evaluate(
                observations,
                required_bytes,
                required_inodes,
                now=int(time.time()),
            )
        envelope = _envelope(command, observations, preflight)
        if json_output:
            print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
        else:
            _print_human(command, observations, preflight)
        if preflight is not None:
            return preflight["exit_code"]
        return 0
    except ValueError as exc:
        if json_output:
            error_envelope = _envelope(
                command,
                [],
                errors=[{"code": "INVALID_INPUT", "reason": str(exc)}],
            )
            print(json.dumps(error_envelope, ensure_ascii=False, allow_nan=False))
        else:
            print(f"tempctl: {exc}", file=sys.stderr)
        return 40
    except Exception as exc:
        if json_output:
            error_envelope = _envelope(
                command,
                [],
                errors=[{"code": "INTERNAL_ERROR", "reason": str(exc)}],
            )
            print(json.dumps(error_envelope, ensure_ascii=False, allow_nan=False))
        else:
            print(f"tempctl: internal error: {exc}", file=sys.stderr)
        return 50


if __name__ == "__main__":
    raise SystemExit(main())
