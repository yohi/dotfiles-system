#!/usr/bin/env python3
"""Synthetic tests for the temporary-storage diagnostics."""

import ctypes
import errno
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock


REPOSITORY = Path(__file__).resolve().parents[1]
MODULE_PATH = REPOSITORY / "_scripts" / "maintenance" / "tempctl.py"


if MODULE_PATH.exists():
    SPEC = importlib.util.spec_from_file_location("tempctl", MODULE_PATH)
    tempctl = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(tempctl)
else:
    tempctl = None


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(tempctl, "tempctl module has not been implemented")

    def test_quota_valid_mask_and_units(self):
        raw = tempctl.Dqblk(
            bhardlimit=1024,
            bsoftlimit=1024,
            curspace=9_990_758_400,
            ihardlimit=0,
            isoftlimit=0,
            curinodes=588_622,
            btime=120,
            itime=0,
            valid=0x3F,
        )

        result = tempctl.decode_quota(raw, uid=1000)

        self.assertEqual(result["state"], "AVAILABLE")
        self.assertEqual(result["used_bytes"], 9_990_758_400)
        self.assertEqual(result["block_soft_limit_bytes"], 1_048_576)
        self.assertEqual(result["block_hard_limit_bytes"], 1_048_576)
        self.assertEqual(result["used_inodes"], 588_622)
        self.assertEqual(result["inode_soft_limit"], 0)
        self.assertEqual(result["inode_hard_limit"], 0)
        self.assertEqual(result["block_grace_expiry"], 120)

    def test_missing_valid_bits_do_not_mean_unlimited(self):
        raw = tempctl.Dqblk(curspace=4096, curinodes=12, valid=0x02)

        result = tempctl.decode_quota(raw, uid=1000)

        self.assertEqual(result["used_bytes"], 4096)
        self.assertIsNone(result["block_soft_limit_bytes"])
        self.assertIsNone(result["block_hard_limit_bytes"])
        self.assertIsNone(result["inode_soft_limit"])
        self.assertNotEqual(result["state"], "AVAILABLE")

        unlimited = tempctl.Dqblk(
            curspace=4096,
            curinodes=12,
            valid=0x3F,
        )
        unlimited_result = tempctl.decode_quota(unlimited, uid=1000)
        self.assertEqual(unlimited_result["state"], "AVAILABLE")
        self.assertEqual(unlimited_result["block_soft_limit_bytes"], 0)
        self.assertEqual(unlimited_result["block_hard_limit_bytes"], 0)
        self.assertEqual(unlimited_result["inode_soft_limit"], 0)
        self.assertEqual(unlimited_result["inode_hard_limit"], 0)

    def test_quota_errors_keep_errno_and_fail_closed(self):
        cases = (
            (errno.ENOSYS, "UNSUPPORTED"),
            (errno.EOPNOTSUPP, "UNSUPPORTED"),
            (errno.EPERM, "UNKNOWN"),
            (errno.EACCES, "UNKNOWN"),
            (errno.ESRCH, "UNKNOWN"),
            (errno.EINVAL, "UNKNOWN"),
            (errno.EIO, "ERROR"),
        )
        for error_number, state in cases:
            with self.subTest(errno=error_number):
                result = tempctl.quota_error(error_number, uid=1000)
                self.assertEqual(result["state"], state)
                self.assertEqual(result["errno"], error_number)
                self.assertIsNone(result["block_hard_limit_bytes"])

    def test_abi_guard_rejects_unsupported_platform_without_syscall(self):
        real_sizeof = ctypes.sizeof
        cases = (
            ("darwin", "x86_64", None),
            ("linux", "aarch64", None),
            (
                "linux",
                "x86_64",
                lambda value: 4
                if value in (ctypes.c_void_p, ctypes.c_long)
                else real_sizeof(value),
            ),
        )
        for operating_system, machine, sizeof in cases:
            with self.subTest(os=operating_system, machine=machine):
                with (
                    mock.patch.object(tempctl.sys, "platform", operating_system),
                    mock.patch.object(
                        tempctl.platform,
                        "machine",
                        return_value=machine,
                    ),
                    mock.patch.object(tempctl.ctypes, "CDLL") as load_library,
                ):
                    if sizeof:
                        with mock.patch.object(
                            tempctl.ctypes,
                            "sizeof",
                            side_effect=sizeof,
                        ):
                            result = tempctl.query_user_quota(
                                fd=17,
                                uid=1000,
                                fs_type="tmpfs",
                            )
                    else:
                        result = tempctl.query_user_quota(
                            fd=17,
                            uid=1000,
                            fs_type="tmpfs",
                        )
                self.assertEqual(result["state"], "UNSUPPORTED")
                load_library.assert_not_called()

    def test_syscall_contract_is_read_only_q_getquota(self):
        fake_libc = mock.Mock()

        def fill_quota(_syscall_number, _fd, _command, _uid, output):
            quota = ctypes.cast(output, ctypes.POINTER(tempctl.Dqblk)).contents
            quota.valid = 0x3F
            return 0

        fake_libc.syscall.side_effect = fill_quota
        with mock.patch.object(tempctl.ctypes, "CDLL", return_value=fake_libc):
            result = tempctl.query_user_quota(fd=17, uid=1000, fs_type="tmpfs")

        self.assertEqual(result["state"], "AVAILABLE")
        args = fake_libc.syscall.call_args.args
        self.assertEqual(args[0], 443)
        self.assertEqual(args[1], 17)
        self.assertEqual(args[2], 0x80000700)
        self.assertEqual(args[3], 1000)
        output = ctypes.cast(args[4], ctypes.POINTER(tempctl.Dqblk)).contents
        self.assertEqual(output.valid, 0x3F)
        self.assertEqual(fake_libc.syscall.call_count, 1)

    def test_filesystem_metrics_respect_reserved_blocks(self):
        vfs = os.statvfs_result((4096, 4096, 100, 20, 10, 100, 30, 25, 4096, 255))

        result = tempctl.filesystem_metrics(vfs)

        self.assertEqual(result["state"], "AVAILABLE")
        self.assertEqual(result["used_bytes"], 327_680)
        self.assertEqual(result["available_bytes"], 40_960)
        self.assertEqual(result["total_bytes"], 409_600)
        self.assertEqual(result["used_inodes"], 70)
        self.assertEqual(result["available_inodes"], 25)

    def test_filesystem_metrics_reject_invalid_denominators(self):
        zero = os.statvfs_result((4096, 4096, 0, 0, 0, 0, 0, 0, 4096, 255))
        contradictory = os.statvfs_result((4096, 4096, 100, 101, 0, 100, 30, 25, 4096, 255))

        for vfs in (zero, contradictory):
            with self.subTest(vfs=vfs):
                result = tempctl.filesystem_metrics(vfs)
                self.assertEqual(result["state"], "UNKNOWN")
                self.assertIsNone(result["available_bytes"])

    def test_enabled_group_quota_is_unknown_and_project_is_not_applicable(self):
        result = tempctl.quota_applicability(
            fs_type="tmpfs",
            mount_options={"usrquota", "grpquota"},
            kernel_tmpfs_quota_supported=True,
        )

        self.assertEqual(result["group"]["state"], "UNKNOWN")
        self.assertEqual(result["project"]["state"], "NOT_APPLICABLE")

    def test_ext4_noquota_evidence_does_not_skip_required_quota(self):
        vfs = os.statvfs_result((4096, 4096, 100, 5, 5, 100, 20, 15, 4096, 255))
        cases = (
            ("mount", {"rw", "noquota"}, {"rw"}),
            ("super", {"rw"}, {"rw", "noquota"}),
            ("procfs", {"rw"}, {"rw"}),
            ("absent", {"rw"}, {"rw"}),
        )

        for source, mount_options, super_options in cases:
            with self.subTest(source=source):
                mount = {
                    "mount_id": "77",
                    "mount_point": "/workspace",
                    "mount_options": mount_options,
                    "super_options": super_options,
                    "fs_type": "ext4",
                    "source": "/dev/mapper/root",
                    "major_minor": "252:0",
                }
                with (
                    mock.patch.object(tempctl.os, "open", return_value=19),
                    mock.patch.object(
                        tempctl.os,
                        "readlink",
                        side_effect=["/workspace", "mnt:[4026531832]"],
                    ),
                    mock.patch.object(tempctl, "_fd_mount_id", return_value="77"),
                    mock.patch.object(
                        tempctl, "_read_mountinfo", return_value={"77": mount}
                    ),
                    mock.patch.object(
                        tempctl.os.path,
                        "realpath",
                        side_effect=lambda path: (
                            "/sys/devices/virtual/block/dm-0"
                            if path == "/sys/dev/block/252:0"
                            else "/workspace"
                        ),
                    ),
                    mock.patch.object(tempctl.os, "fstatvfs", return_value=vfs),
                    mock.patch(
                        "builtins.open",
                        mock.mock_open(read_data="rw\nnoquota\nrelatime\n"),
                    ) as procfs_options,
                    mock.patch.object(tempctl.os, "close"),
                ):
                    observation = tempctl.observe("/workspace")

                procfs_options.assert_not_called()
                self.assertEqual(observation["filesystem"]["state"], "AVAILABLE")
                self.assertEqual(observation["filesystem"]["available_bytes"], 5 * 4096)
                self.assertEqual(
                    observation["filesystem"]["available_inodes"], 15
                )
                self.assertEqual(
                    {quota["state"] for quota in observation["quota"].values()},
                    {"UNKNOWN"},
                )
                self.assertEqual(
                    tempctl._observation_health(observation)["state"], "CRITICAL"
                )
                result = tempctl.evaluate([observation], 1, 1, now=50)
                self.assertEqual(result["decision"], "HOLD")
                self.assertEqual(result["exit_code"], 23)
                self.assertIn(
                    "HOLD_UNKNOWN", [reason["code"] for reason in result["reasons"]]
                )

    def test_disabled_tmpfs_group_and_project_quotas_have_evidence(self):
        result = tempctl.quota_applicability(
            fs_type="tmpfs",
            mount_options={"usrquota"},
            kernel_tmpfs_quota_supported=True,
        )

        self.assertEqual(result["group"]["state"], "NOT_APPLICABLE")
        self.assertEqual(result["project"]["state"], "NOT_APPLICABLE")

    def test_observe_binds_mount_quota_and_statvfs_to_same_fd(self):
        vfs = os.statvfs_result((4096, 4096, 100, 20, 10, 100, 30, 25, 4096, 255))
        mount = {
            "mount_id": "77",
            "mount_point": "/tmp",
            "mount_options": {"rw"},
            "super_options": {"usrquota"},
            "fs_type": "tmpfs",
            "source": "tmpfs",
        }
        with (
            mock.patch.object(tempctl.os, "open", return_value=19),
            mock.patch.object(
                tempctl.os,
                "readlink",
                side_effect=["/tmp/target", "mnt:[4026531832]"],
            ),
            mock.patch.object(tempctl, "_fd_mount_id", return_value="77"),
            mock.patch.object(tempctl, "_read_mountinfo", return_value={"77": mount}),
            mock.patch.object(tempctl.os.path, "realpath", return_value="/tmp/target"),
            mock.patch.object(tempctl.os, "fstatvfs", return_value=vfs) as statvfs,
            mock.patch.object(
                tempctl,
                "query_user_quota",
                return_value={"state": "AVAILABLE"},
            ) as query_quota,
            mock.patch.object(tempctl.os, "close") as close_fd,
        ):
            result = tempctl.observe("/tmp/link")

        self.assertEqual(result["resolved_path"], "/tmp/target")
        self.assertEqual(result["mount_id"], "77")
        self.assertEqual(result["filesystem"]["state"], "AVAILABLE")
        statvfs.assert_called_once_with(19)
        query_quota.assert_called_once_with(19, os.getuid(), "tmpfs")
        close_fd.assert_called_once_with(19)

    def test_mount_identity_mismatch_fails_closed_and_closes_fd(self):
        with (
            mock.patch.object(tempctl.os, "open", return_value=20),
            mock.patch.object(
                tempctl.os,
                "readlink",
                side_effect=["/tmp/target", "mnt:[4026531832]"],
            ),
            mock.patch.object(tempctl, "_fd_mount_id", return_value="88"),
            mock.patch.object(tempctl, "_read_mountinfo", return_value={}),
            mock.patch.object(tempctl.os, "fstatvfs") as statvfs,
            mock.patch.object(tempctl.os, "close") as close_fd,
        ):
            result = tempctl.observe("/tmp/target")

        self.assertEqual(result["filesystem"]["state"], "UNKNOWN")
        self.assertEqual(result["quota"]["user"]["state"], "UNKNOWN")
        statvfs.assert_not_called()
        close_fd.assert_called_once_with(20)

    def test_missing_path_and_uid_mismatch_do_not_open_or_create(self):
        with (
            mock.patch.object(
                tempctl.os,
                "open",
                side_effect=FileNotFoundError(errno.ENOENT, "missing"),
            ) as open_path,
            mock.patch.object(tempctl.os, "close") as close_fd,
        ):
            missing = tempctl.observe("/tmp/does-not-exist")

        self.assertEqual(missing["filesystem"]["state"], "UNKNOWN")
        self.assertEqual(missing["errors"][0]["operation"], "open")
        open_path.assert_called_once()
        close_fd.assert_not_called()

        with (
            mock.patch.object(tempctl.os, "getuid", return_value=1000),
            mock.patch.object(tempctl.os, "geteuid", return_value=0),
            mock.patch.object(tempctl.os, "open") as open_path,
        ):
            mismatch = tempctl.observe("/tmp/target")
        self.assertIn("UIDs differ", mismatch["errors"][0])
        open_path.assert_not_called()

    def test_unsupported_platform_is_explicit_without_filesystem_access(self):
        with (
            mock.patch.object(tempctl.sys, "platform", "darwin"),
            mock.patch.object(tempctl.os, "open") as open_path,
        ):
            result = tempctl.observe("/tmp")

        self.assertEqual(result["filesystem"]["state"], "UNSUPPORTED")
        self.assertEqual(result["quota"]["user"]["state"], "UNSUPPORTED")
        open_path.assert_not_called()


def make_observation(
    path="/tmp",
    used_bytes=10,
    available_bytes=90,
    used_inodes=10,
    available_inodes=90,
    readonly=False,
    user_state="NOT_APPLICABLE",
):
    return {
        "path": path,
        "resolved_path": path,
        "mount_id": "1",
        "mount_namespace": "mnt:[1]",
        "fs_type": "tmpfs",
        "uid": 1000,
        "observed_at": 1,
        "filesystem": {
            "state": "AVAILABLE",
            "total_bytes": used_bytes + available_bytes,
            "used_bytes": used_bytes,
            "available_bytes": available_bytes,
            "total_inodes": used_inodes + available_inodes,
            "used_inodes": used_inodes,
            "available_inodes": available_inodes,
            "readonly": readonly,
        },
        "quota": {
            "user": {
                "state": user_state,
                "uid": 1000,
                "valid_mask": 0x3F if user_state == "AVAILABLE" else None,
                "used_bytes": None,
                "block_soft_limit_bytes": None,
                "block_hard_limit_bytes": None,
                "used_inodes": None,
                "inode_soft_limit": None,
                "inode_hard_limit": None,
                "block_grace_expiry": None,
                "inode_grace_expiry": None,
                "errno": None,
                "reason": None,
            },
            "group": {"state": "NOT_APPLICABLE", "reason": "not enabled"},
            "project": {"state": "NOT_APPLICABLE", "reason": "unsupported"},
        },
        "errors": [],
    }


def finite_user_quota(used_bytes, soft_bytes, hard_bytes, used_inodes=10):
    return {
        "state": "AVAILABLE",
        "uid": 1000,
        "valid_mask": 0x3F,
        "used_bytes": used_bytes,
        "block_soft_limit_bytes": soft_bytes,
        "block_hard_limit_bytes": hard_bytes,
        "used_inodes": used_inodes,
        "inode_soft_limit": 0,
        "inode_hard_limit": 0,
        "block_grace_expiry": 100,
        "inode_grace_expiry": 100,
        "errno": None,
        "reason": None,
    }


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(tempctl, "tempctl module has not been implemented")

    def test_threshold_boundaries_and_usage_reason_codes(self):
        cases = (
            (74, "ALLOW", []),
            (75, "WARN", ["USAGE_WARNING"]),
            (89, "WARN", ["USAGE_WARNING"]),
            (90, "WARN", ["USAGE_CRITICAL"]),
        )
        for percent, decision, expected_codes in cases:
            with self.subTest(percent=percent):
                observation = make_observation(
                    used_bytes=percent,
                    available_bytes=100 - percent,
                    used_inodes=percent,
                    available_inodes=100 - percent,
                )
                result = tempctl.evaluate([observation], 1, 1, now=50)
                self.assertEqual(result["decision"], decision)
                codes = [reason["code"] for reason in result["reasons"]]
                self.assertEqual(
                    [code for code in codes if code.startswith("USAGE_")],
                    expected_codes * 2,
                )
                self.assertEqual(result["exit_code"], 0 if decision == "ALLOW" else 10)

    def test_reserved_capacity_uses_available_blocks_for_health(self):
        observation = make_observation(
            used_bytes=80,
            available_bytes=10,
            used_inodes=10,
            available_inodes=90,
        )

        result = tempctl.evaluate([observation], 1, 1, now=50)

        self.assertEqual(result["decision"], "WARN")
        self.assertIn(
            "USAGE_WARNING",
            [reason["code"] for reason in result["reasons"]],
        )

    def test_budget_and_inode_exhaustion_boundaries(self):
        exact = make_observation(used_bytes=10, available_bytes=21)
        self.assertEqual(
            tempctl.evaluate([exact], 21, 1, now=50)["decision"],
            "ALLOW",
        )
        over = make_observation(used_bytes=10, available_bytes=20)
        result = tempctl.evaluate([over], 21, 1, now=50)
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["exit_code"], 20)
        self.assertIn("HOLD_CAPACITY", [reason["code"] for reason in result["reasons"]])

        no_inodes = make_observation(available_inodes=0)
        result = tempctl.evaluate([no_inodes], 1, 1, now=50)
        self.assertEqual(result["exit_code"], 21)

    def test_quota_limits_and_grace_do_not_allow_exceeding_soft_limit(self):
        observation = make_observation(used_bytes=10, available_bytes=90)
        observation["quota"]["user"] = finite_user_quota(70, 80, 100)

        result = tempctl.evaluate([observation], 11, 1, now=50)

        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["exit_code"], 22)
        self.assertIn("HOLD_QUOTA", [reason["code"] for reason in result["reasons"]])

        at_soft_limit = make_observation()
        at_soft_limit["quota"]["user"] = finite_user_quota(80, 80, 100)
        result = tempctl.evaluate([at_soft_limit], 1, 1, now=200)
        self.assertEqual(result["exit_code"], 22)

    def test_zero_quota_limits_are_unlimited_only_when_valid(self):
        observation = make_observation()
        observation["quota"]["user"] = finite_user_quota(10, 0, 0)
        result = tempctl.evaluate([observation], 1, 1, now=50)
        self.assertEqual(result["decision"], "ALLOW")

        observation["quota"]["user"]["valid_mask"] = 0x02
        result = tempctl.evaluate([observation], 1, 1, now=50)
        self.assertEqual(result["exit_code"], 23)

    def test_unknown_quota_and_missing_observation_fail_closed(self):
        states = ("UNKNOWN", "UNSUPPORTED", "ERROR")
        for state in states:
            with self.subTest(state=state):
                observation = make_observation(user_state=state)
                result = tempctl.evaluate([observation], 1, 1, now=50)
                self.assertEqual(result["exit_code"], 23)

        group_unknown = make_observation()
        group_unknown["quota"]["group"] = {"state": "UNKNOWN"}
        self.assertEqual(
            tempctl.evaluate([group_unknown], 1, 1, now=50)["exit_code"],
            23,
        )
        missing = make_observation()
        missing["filesystem"]["state"] = "UNKNOWN"
        self.assertEqual(
            tempctl.evaluate([missing], 1, 1, now=50)["exit_code"],
            23,
        )

    def test_readonly_and_independent_mounts_are_evaluated(self):
        readonly = make_observation(readonly=True)
        result = tempctl.evaluate([readonly], 1, 1, now=50)
        self.assertEqual(result["exit_code"], 20)

        first = make_observation(path="/tmp", available_bytes=100)
        second = make_observation(path="/dev/shm", available_bytes=9)
        result = tempctl.evaluate([first, second], 10, 1, now=50)
        self.assertEqual(result["exit_code"], 20)
        self.assertTrue(any(reason["path"] == "/dev/shm" for reason in result["reasons"]))

    def test_shared_quota_is_not_double_counted_across_paths(self):
        first = make_observation(path="/tmp/a")
        second = make_observation(path="/tmp/b")
        first["quota"]["user"] = finite_user_quota(900, 1000, 1000)
        second["quota"]["user"] = finite_user_quota(900, 1000, 1000)

        result = tempctl.evaluate([first, second], 150, 1, now=50)

        self.assertEqual(result["exit_code"], 22)
        self.assertEqual(
            sum(reason["code"] == "HOLD_QUOTA" for reason in result["reasons"]),
            2,
        )

    def test_multiple_failures_keep_order_and_unknown_exit_precedence(self):
        observation = make_observation(
            available_bytes=0,
            available_inodes=0,
        )
        observation["quota"]["user"] = finite_user_quota(100, 100, 200)
        observation["quota"]["group"] = {"state": "ERROR"}

        result = tempctl.evaluate([observation], 1, 1, now=50)

        self.assertEqual(result["exit_code"], 23)
        self.assertEqual(
            [reason["code"] for reason in result["reasons"]],
            [
                "USAGE_CRITICAL",
                "HOLD_CAPACITY",
                "USAGE_CRITICAL",
                "HOLD_INODE",
                "USAGE_CRITICAL",
                "HOLD_QUOTA",
                "HOLD_UNKNOWN",
            ],
        )

    def test_root_critical_usage_warns_when_budget_and_quota_pass(self):
        observation = make_observation(
            path="/",
            used_bytes=912 * tempctl.GiB,
            available_bytes=48 * tempctl.GiB,
            used_inodes=1000,
            available_inodes=100_000,
        )

        result = tempctl.evaluate([observation], 21 * tempctl.GiB, 20_000, now=50)

        self.assertEqual(result["decision"], "WARN")
        self.assertEqual(result["exit_code"], 10)
        self.assertIn("USAGE_CRITICAL", [reason["code"] for reason in result["reasons"]])

        observation["quota"]["user"] = {"state": "UNKNOWN"}
        self.assertEqual(
            tempctl.evaluate([observation], 21 * tempctl.GiB, 20_000, now=50)[
                "exit_code"
            ],
            23,
        )

    def test_critical_quota_and_inode_usage_are_warn_not_hold(self):
        observation = make_observation()
        observation["quota"]["user"] = finite_user_quota(90, 100, 100)
        observation["quota"]["user"]["inode_soft_limit"] = 100
        observation["quota"]["user"]["inode_hard_limit"] = 100
        observation["quota"]["user"]["used_inodes"] = 90

        result = tempctl.evaluate([observation], 1, 1, now=50)

        self.assertEqual(result["decision"], "WARN")
        self.assertEqual(result["exit_code"], 10)

    def test_required_quota_capacity_shortfall_holds(self):
        observation = make_observation()
        observation["quota"]["user"] = finite_user_quota(70, 80, 100)
        result = tempctl.evaluate([observation], 11, 1, now=50)
        self.assertEqual(result["exit_code"], 22)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(tempctl, "tempctl module has not been implemented")

    def run_cli(self, argv):
        stdout = mock.patch("sys.stdout", new_callable=__import__("io").StringIO)
        stderr = mock.patch("sys.stderr", new_callable=__import__("io").StringIO)
        with stdout as out, stderr as err:
            code = tempctl.main(argv)
            return code, out.getvalue(), err.getvalue()

    def test_cli_missing_required_arguments_and_invalid_numbers(self):
        for argv in (
            ["preflight"],
            ["preflight", "--path", "/tmp", "--required-bytes", "0", "--required-inodes", "1"],
            ["preflight", "--path", "/tmp", "--required-bytes", "1", "--required-inodes", "-1"],
        ):
            with self.subTest(argv=argv):
                code, _out, _err = self.run_cli(argv)
                self.assertEqual(code, 40)

    def test_status_partial_is_diagnostic_not_allow(self):
        partial = make_observation(user_state="UNKNOWN")
        with mock.patch.object(tempctl, "observe", return_value=partial):
            code, stdout, _stderr = self.run_cli(["status", "--path", "/tmp", "--json"])

        envelope = __import__("json").loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(envelope["coverage"], "PARTIAL")
        self.assertIsNone(envelope["preflight"])
        self.assertIsNone(
            envelope["observations"][0]["quota"]["user"]["block_hard_limit_bytes"]
        )
        with mock.patch.object(tempctl, "observe", return_value=partial):
            _code, human_output, _stderr = self.run_cli(["status", "--path", "/tmp"])
        self.assertIn("coverage=PARTIAL", human_output)

    def test_status_reports_critical_health_without_execution_decision(self):
        critical = make_observation(
            used_bytes=90,
            available_bytes=10,
            used_inodes=10,
            available_inodes=90,
        )
        with mock.patch.object(tempctl, "observe", return_value=critical):
            code, stdout, _stderr = self.run_cli(["status", "--path", "/tmp", "--json"])

        envelope = __import__("json").loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(envelope["observations"][0]["health"]["state"], "CRITICAL")
        self.assertEqual(envelope["preflight"], None)
        with mock.patch.object(tempctl, "observe", return_value=critical):
            _human_code, human_output, _human_stderr = self.run_cli(
                ["doctor", "--path", "/tmp"]
            )
        self.assertIn("USAGE_CRITICAL", human_output)

    def test_incomplete_coverage_does_not_hide_observed_critical_health(self):
        critical = make_observation(
            used_bytes=90,
            available_bytes=10,
            user_state="UNKNOWN",
        )
        with mock.patch.object(tempctl, "observe", return_value=critical):
            code, stdout, _stderr = self.run_cli(["status", "--path", "/tmp", "--json"])

        envelope = __import__("json").loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(envelope["coverage"], "PARTIAL")
        self.assertEqual(envelope["observations"][0]["health"]["state"], "CRITICAL")
        self.assertIsNone(envelope["preflight"])

    def test_json_schema_and_preflight_exit_contract(self):
        observation = make_observation()
        with mock.patch.object(tempctl, "observe", return_value=observation):
            code, stdout, _stderr = self.run_cli(
                [
                    "preflight",
                    "--path",
                    "/tmp",
                    "--required-bytes",
                    "1",
                    "--required-inodes",
                    "1",
                    "--json",
                ]
            )

        envelope = __import__("json").loads(stdout)
        self.assertEqual(envelope["schema_version"], 1)
        self.assertEqual(envelope["command"], "preflight")
        self.assertEqual(envelope["coverage"], "COMPLETE")
        self.assertEqual(envelope["write_probe"], "NOT_PERFORMED")
        self.assertEqual(envelope["preflight"]["decision"], "ALLOW")
        self.assertEqual(envelope["preflight"]["exit_code"], code)
        self.assertEqual(len(stdout.strip().splitlines()), 1)

    def test_default_paths_deduplicate_and_resolve_relative_tmpdir(self):
        with (
            mock.patch.dict(
                tempctl.os.environ,
                {"HOME": "/home/test", "TMPDIR": "scratch"},
                clear=True,
            ),
            mock.patch.object(tempctl.os, "getcwd", return_value="/work"),
        ):
            paths = tempctl.default_paths()

        self.assertEqual(
            paths,
            ["/tmp", "/dev/shm", "/var/tmp", "/home/test", "/work", "/work/scratch"],
        )

    def test_explicit_paths_override_defaults(self):
        observations = [make_observation(path="/specified")]
        with (
            mock.patch.object(tempctl, "default_paths", side_effect=AssertionError),
            mock.patch.object(tempctl, "observe", return_value=observations[0]) as observe,
        ):
            self.run_cli(["status", "--path", "/specified"])
        observe.assert_called_once_with("/specified")

    def test_cleanup_and_write_probe_commands_are_invalid(self):
        with mock.patch.object(tempctl, "observe") as observe:
            for command in ("cleanup", "probe", "write-probe"):
                code, _stdout, _stderr = self.run_cli([command])
                self.assertEqual(code, 40)
        observe.assert_not_called()

    def test_unexpected_observation_failure_returns_internal_error(self):
        with mock.patch.object(tempctl, "observe", side_effect=RuntimeError("boom")):
            code, stdout, stderr = self.run_cli(["status", "--path", "/tmp", "--json"])

        self.assertEqual(code, 50)
        self.assertEqual(stderr, "")
        envelope = __import__("json").loads(stdout)
        self.assertEqual(envelope["errors"][0]["code"], "INTERNAL_ERROR")


class IntegrationContractTests(unittest.TestCase):
    def test_make_targets_are_opt_in_and_existing_test_dependencies_remain(self):
        makefile = (REPOSITORY / "Makefile").read_text(encoding="utf-8")
        module_path = REPOSITORY / "_mk" / "temp-storage.mk"
        self.assertIn("include _mk/temp-storage.mk", makefile)
        self.assertGreater(
            makefile.index("include _mk/temp-storage.mk"),
            makefile.index("include _mk/memory.mk"),
        )
        self.assertRegex(
            makefile,
            r"(?m)^test:\s+test-docker-setup\s+test-memory-tuning\s+"
            r"test-memory-tuning-integration\s+temp-test(?:\s|$)",
        )
        self.assertTrue(module_path.is_file())
        module = module_path.read_text(encoding="utf-8")
        for target in ("temp-status", "temp-doctor", "temp-preflight", "temp-test"):
            self.assertRegex(module, rf"(?m)^{target}:")
        self.assertIn(
            ".PHONY: temp-status temp-doctor temp-preflight temp-test",
            module,
        )
        module_sources = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [REPOSITORY / "Makefile", *sorted((REPOSITORY / "_mk").glob("*.mk"))]
        )
        for target in (
            "all",
            "install",
            "setup",
            "prepare-system",
            "system-install",
            "system-setup",
            "clean",
        ):
            target_lines = [
                line
                for line in module_sources.splitlines()
                if line.startswith(f"{target}:")
            ]
            self.assertTrue(target_lines, f"expected existing target {target}")
            self.assertTrue(all("temp-" not in line for line in target_lines))

    def test_make_preflight_exports_quoted_values_without_eval(self):
        module = (REPOSITORY / "_mk" / "temp-storage.mk").read_text(encoding="utf-8")
        for variable in ("TEMP_PATH", "TEMP_REQUIRED_BYTES", "TEMP_REQUIRED_INODES"):
            self.assertRegex(
                module,
                rf"(?m)^temp-preflight: export {variable}\s*(?::=|=)",
            )
            self.assertIn(f'"$${{{variable}}}"', module)
        self.assertNotIn("eval", module)
        recipe = module.split("temp-preflight: ##", 1)[-1]
        self.assertNotIn("$(TEMP_PATH)", recipe)
        self.assertNotRegex(module, r"(?im)^\s*(?:sudo|rm|install)\b")

    def test_runbook_explains_health_budget_and_recovery_contract(self):
        runbook_path = REPOSITORY / "_docs" / "TEMPORARY_STORAGE_RUNBOOK.md"
        self.assertTrue(runbook_path.is_file())
        runbook = runbook_path.read_text(encoding="utf-8")
        for required in (
            "USAGE_CRITICAL",
            "HOLD_UNKNOWN",
            "TEMP_REQUIRED_BYTES",
            "安全余裕",
            "Write Probe",
            "tmpfs",
            "mount namespace",
            "EDQUOT",
            "ENOSPC",
            "自動再試行",
        ):
            self.assertIn(required, runbook)

    def test_runbook_documents_ext4_quota_fail_closed_boundary(self):
        runbook_path = REPOSITORY / "_docs" / "TEMPORARY_STORAGE_RUNBOOK.md"
        runbook = runbook_path.read_text(encoding="utf-8")
        for required in (
            "ext4 quotaの完全観測はMVP対象外",
            "`noquota`単独では、実効quota非適用を保証できません",
            "ext4の実効quota状態を確認できない場合",
            "`HOLD_UNKNOWN`",
            "`status` / `doctor`",
            "HOLDを回避するために安全条件を無効化しない",
            "Human Owner",
        ):
            self.assertIn(required, runbook)


if __name__ == "__main__":
    unittest.main(verbosity=2)
