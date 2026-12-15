# Temporary Storage MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Human Ownerの明示承認後のみ実行すること。レビューの自動増殖、後続Taskの自動開始は禁止。

**Goal:** 容量・inode・ユーザーquotaの非破壊診断とTask Preflightを実装し、EDQUOT/ENOSPC再発リスクを早期に把握する。

**Architecture:** 方式C（Hybrid）の縮小MVP。OS標準の清掃・既存監視には触れず、単一Python CLIとMakeの明示的な入口、合成テスト、Runbookを提供する。Agentへの自動組込みはしない。

**Tech Stack:** Linux x86_64 LP64、Python 3.10+標準ライブラリ（ctypes, os, argparse, json, unittest）、GNU Make。新規依存なし。

**Spec:** Human Owner承認済み設計v0.2 + Preflight Policy限定改訂v0.3（本書「仕様・判定契約」）。方式Cおよび診断MVPの範囲は維持。別specの存在を仮定しない。

**Repository / Issue:** https://github.com/yohi/dotfiles-system/issues/31
**Path:** `docs/superpowers/plans/2026-12-15-temporary-storage-mvp-plan.md`
**Status:** PLAN_POLICY_V0.3 / IMPLEMENTATION_NOT_AUTHORIZED（本改訂の承認は実装再開の承認ではない）
**Date:** 2026-12-15 JST

## Global Constraints

- 承認されたv0.2のMVP範囲とv0.3の判定契約に限定：容量・inode・User quota診断、Preflight、JSON、Runbook。既存systemd-tmpfilesと監視は変更しない。
- Linux x86_64 LP64で実証した取得方式のみをサポートする。その他は明示的にUNSUPPORTED。Group/Project quotaの完全実装は対象外。
- 新規パッケージ、Daemon、timer、cleanup、Write Probe、TMPDIR変更、quota変更、専用filesystem、Agent wrapper、他Repository変更なし。
- 実機への導入、OS/Agent設定変更、ファイル削除、権限昇格、mount操作、GitHubへの書込み、push、PR、Issue更新は禁止。既存ファイルや一時領域の削除をテストでも要求しない。
- 本計画の作成は実装承認ではない。実装承認後も、許可された作業ツリー内の指定ソース・テスト・文書への作成/編集と合成テストのみ。ローカルcommitは別途明示許可があった場合だけ。無断checkout/worktree作成/stash/reset/cleanなし。
- テストはモックとメモリ上のfixtureのみ。`python3 -B`を使用。外部通信・実quota操作・実データへの書込みなし。ツール自身の出力退避などは観測できた範囲で申告。
- 既存 common-mk symlink・SSOTを保つ。リポジトリのAGENTS.md、DOTFILES_COMMON_RULES.mdを実行前に読み、未確認の規則が衝突すれば該当操作をHOLD。
- 新規ファイルに秘密・Session本文・実際のHost絶対パス（例示以外）を記録しない。診断は浅いメタデータのみ。結果はローカルstdout/stderr。
- 使用率75%以上をWARNING、90%以上をCRITICALとして報告するが、使用率単独ではHOLDしない。必要量（安全余裕込み）、現在の残量、quota、inode、readonly、必須観測の完全性を独立した実行ゲートにする。CRITICALでも全ゲート成立ならWARN（条件付き開始可能）。未知・不足・実エラーは従来どおりHOLD。
- UNKNOWN/UNSUPPORTED/ERRORをゼロ・無制限・ALLOWに変換しない。観測範囲外を安全と保証しない。

## Review Focus

- 失敗したquota照会や欠損valid bitを無制限と扱わない（Task 1, 2）。
- mount境界・symlink・namespace差異・UID差異で別filesystem/別主体を誤診断しない（Task 1）。
- 75/90境界の健康状態と実行ゲート、予約領域、安全余裕、soft/hard、ゼロ上限、inode枯渇を正しく区別する（Task 1, 2）。
- 複数pathで同一quotaを二重計上しない。Task必要量不明ならALLOWを出さない（Task 2）。
- CLIの診断成功とPreflight許可を混同せず、Makeから危険なsetupを呼ばない（Task 3）。

## 仕様・判定契約

### 実測根拠（2026-12-15、別時点の観測を含む）

- `/tmp` tmpfs: 約30.4 GiB、1,048,576 inode、usrquota。容量31%、inode約66%（先行調査）。
- UID 1000のUser Block quota: used 9,990,758,400 bytes (9.305 GiB)、soft/hardとも24.325 GiB（丸め表示）、38.25%。inode使用588,622、soft/hardとも0、valid=0x3f。
- `/dev/shm`: UID 1000の使用44 KiB、独立した同値quota、inode使用13。別filesystemとして扱う。
- `/`・HOME ext4: 95%、約48 GiB空き（先行調査および実装前確認）。quota適用状況不明。旧v0.2の使用率単独HOLDにより実装は未着手のまま停止（HEAD 74dda0646efdd4de4cb4ec85995cf489dae1cf2c）。v0.3はこの一律停止条件のみを改訂し、残量・quota等の安全ゲートは維持する。
- 過去のsystemdログはUID 1000に24.3Gを設定した事実を示す。障害時のquota超過自体は未確定。
- systemd-tmpfilesの既存清掃は/tmp 10日、/var/tmp 30日。Agent固有保護は未確認。設定変更なし。
- Python ctypes + quotactl_fd の非root照会はHostで成功済み。実装後CLIの実機受入とは区別する。

### CLI

```
python3 -B _scripts/maintenance/tempctl.py status [--path DIR ...] [--json]
python3 -B _scripts/maintenance/tempctl.py doctor [--path DIR ...] [--json]
python3 -B _scripts/maintenance/tempctl.py preflight --path DIR [--path DIR ...] --required-bytes N --required-inodes N [--json]
```

- status/doctorのpath未指定時: `/tmp`, `/dev/shm`, `/var/tmp`, HOME (展開値), cwd, 設定されているTMPDIR。重複文字列は除去。存在しないpathを作らない。空のHOME/TMPDIRは無視し、相対TMPDIRはcwd基準。preflightは対象pathと必要量を明示必須。Nは10進の正整数（0、負数、NaN、欠落は拒否）。
- `--required-bytes/inodes` はTaskの最大見積消費量とTask終了後に残す安全余裕の合計（単位bytes/inode）。呼出側が両者を明示的に見積もって合算し、報告に内訳を残す。CLIは合計値を要求量として比較する（別のreserve引数や予約機能は追加しない）。各対象に全量を要求するため同じfilesystem/UIDの余力を加算しない。異なる予算が必要なmountは個別にpreflightし、全結果を確認する。同一filesystem/quotaを共有する複数の書込先は合計需要を用いる。各pathへの配分を最適化する機能はない。見積・安全余裕が不明なら実行しない。
- 対象は既存ディレクトリのみ。新規出力先の場合は実際に作成する既存親を指定し、異なるmountに作らない前提。symlinkは解決後の実対象を表示し、観測を同じFDに結び付ける。観測中のidentity不整合はUNKNOWN。
- 実UIDと実効UIDが異なる場合、root・別ユーザーの書込み主体、別namespace、setuid、コンテナ等の代理診断はサポートしない。診断主体とTask主体・mount namespaceが同じ場合だけ判断を利用する。外部Taskの全pathの把握は利用者の責任。
- 観測時点の容量ゲートであり、実書込み可否、ACL、MAC、tmpfsのメモリ圧、将来の競合・容量予約を保証しない。Read-only mountはHOLD。Write Probeは提供しない。

### データ契約（単位はbytes / inode、表示のみGiB）

`Observation`: dict。`path, resolved_path, mount_id, mount_namespace, fs_type, uid, observed_at, filesystem, quota, errors`。

`filesystem`: `state, total_bytes, used_bytes, available_bytes, total_inodes, used_inodes, available_inodes, readonly`。失敗/未観測値はnull。`used_bytes=(f_blocks-f_bfree)*f_frsize`, `available_bytes=f_bavail*f_frsize`。df互換の容量使用率は used/(used+available)（予約領域を通常ユーザーの空きに含めない）。inodeは used=f_files-f_ffree, available=f_favail。inodeも used/(used+available) を使用。0分母、矛盾値、計測不能はUNKNOWN。正確な整数比較で75/90を判定し、表示丸めで判定しない。

`quota`: `user, group, project` の各状態。userは `state, uid, valid_mask, used_bytes, block_soft_limit_bytes, block_hard_limit_bytes, used_inodes, inode_soft_limit, inode_hard_limit, block_grace_expiry, inode_grace_expiry, errno, reason`。0上限はvalid bitがある場合だけ無制限、欠損はnull。`AVAILABLE` は必須使用量・limit fieldsの有効性が揃う場合のみ（grace欠損は別途UNKNOWNとし、必要時HOLD）。

状態は `AVAILABLE / NOT_APPLICABLE / UNKNOWN / UNSUPPORTED / ERROR`。Group/ProjectはMVPの完全観測対象外で、適用されない根拠がある場合のみNOT_APPLICABLE。根拠がない場合はUNKNOWN/UNSUPPORTED。tmpfsのgroup無効は同一mountの実効super optionsと対象kernelの仕様（quota/grpquotaなし）を根拠にできる。projectの非対応は対象kernel実装の確認が必要（文書の省略だけでは不可）。根拠のないerrno分類、ext4のmount option不在のみでのNOT_APPLICABLEは禁止。`quotactl_fd` の対象をtmpfsに限定し、ext4等はfilesystem診断を維持しつつquotaをUNSUPPORTED/UNKNOWNとする。これにより現行MVPでext4を含む全体PreflightがHOLDすることは既知の制約である。

### Preflight

`evaluate(observations: list[dict], required_bytes: int, required_inodes: int, now: int) -> dict` は純粋関数。戻り値 `decision: ALLOW|WARN|HOLD, exit_code: int, reasons: list[dict]`。reasonsは `path, code, metric` を含む。対象なし・必須入力不正は拒否する。

各pathに対してfilesystem block/inode残量、75/90%閾値、readonly、User quotaおよび適用が否定されていないGroup/Project quotaを評価する。観測されたquotaの有効な非ゼロsoft/hardのうち小さい方を保守的な上限とし、猶予を利用した超過を許可しない。現在値が上限以上、または残量が要求量未満ならHOLD。quotaの有効な両上限が0ならその種類の上限制約なし。grace時刻は報告し、猶予を根拠にALLOWしない。

**v0.3の健康状態と実行ゲート:** 各有効な容量・inode・quota使用率を75%未満=NORMAL、75%以上90%未満=WARNING、90%以上=CRITICALと評価する。WARNING/CRITICALはそれぞれ理由コード `USAGE_WARNING` / `USAGE_CRITICAL` とmetric/pathで区別し、status/doctorの人間向け表示にも反映する。preflightでは使用率単独でHOLDにしない。filesystem残量（通常ユーザー利用可能分）、inode残数、適用される各quota残量がそれぞれ必要量（消費見積＋安全余裕）以上で、readonlyでなく、必須観測が成立している場合に限り、NORMALのみならALLOW、WARNINGまたはCRITICALがあればWARN（exit 10、条件付き開始可能）。現在値が有効上限以上、必要量不足、readonly、必須値のUNKNOWN/UNSUPPORTED/ERRORは従来のHOLD理由・終了コードを維持する。境界は整数比較、必要量と残量が等しい場合は容量条件成立（安全余裕は要求量に含む）。健康状態がCRITICALでもHOLDの理由が別に存在すればHOLD。全pathの最悪値を採用。理由は全て保持し、順序はpath入力順・metric固定順。

例: root使用率95%、利用可能48 GiB、Task消費1 GiB＋安全余裕20 GiB=21 GiBの場合、容量条件のみ成立。inode・quota・readonly等も成立すればWARN、quota適用状況が不明ならHOLD_UNKNOWN。これは例示であり現時点の実機許可ではない。v0.3はext4 quota未対応を免除しない。

Exit: 0=ALLOW（status/doctorは正常に診断を生成、許可ではない）、10=WARN、20=HOLD_CAPACITY、21=HOLD_INODE、22=HOLD_QUOTA、23=HOLD_UNKNOWN、40=INVALID_INPUT、50=INTERNAL_ERROR。複数HOLD優先順: INTERNAL_ERROR > INVALID_INPUT > HOLD_UNKNOWN > HOLD_QUOTA > HOLD_INODE > HOLD_CAPACITY。readonlyは20。status/doctorの部分観測でも診断生成自体は0、JSONのcoverage/stateを必ず確認する。argparseのエラーは40に統一する。

JSON envelope: `schema_version: 1, command, coverage: COMPLETE|PARTIAL, observations: list, preflight: dict|null, write_probe: NOT_PERFORMED`。preflightだけ判定値を持つ。JSON stdoutは1 documentのみ、診断の補足はstderr。予期した観測失敗はtracebackでなく構造化し、予期しない内部失敗は50。診断でsecretや環境変数全体を出力しない。

## File Map

| Path | Change / responsibility |
|---|---|
| `_scripts/maintenance/tempctl.py` | NEW: observation, pure policy, CLI |
| `_tests/temp-storage-test.py` | NEW: unittest/mock合成テスト |
| `_mk/temp-storage.mk` | NEW: 明示的な診断・テストtargetのみ |
| `Makefile` | MODIFY: includeと既存testへの安全な追加のみ |
| `_docs/TEMPORARY_STORAGE_RUNBOOK.md` | NEW: 使用法・制約・復旧手順 |

## Execution Preflight (only after authorization)

- [ ] `git rev-parse --show-toplevel`, `git remote get-url origin`, `git branch --show-current`, `git rev-parse HEAD`, `git --no-optional-locks status --porcelain=v1 --untracked-files=normal` で対象・基準・既存変更を記録。Human Ownerが指定したbranch/HEAD/作業範囲と一致しない場合は停止。以前のpromptにはmaster *1の表示があり、cleanとは仮定しない。
- [ ] AGENTS.md、DOTFILES_COMMON_RULES.md、Makefile、関連テストを読む。SSOT/symlinkを保持。既存変更・未追跡を上書きしない。今回の編集範囲と競合するならHOLD。
- [ ] `df -hT . /tmp`、`df -i . /tmp` と既存の読み取り専用quota照会で、実際の作業先・実効TMPDIR・その他書込先を同じUID/namespaceで確認。v0.3に従い使用率90%以上はCRITICAL報告のみで、単独停止条件にしない。開始前にTask消費見積と安全余裕を各filesystem/quotaに対して明示し、残量・inode・readonly・quotaの必須条件をすべて確認する。本小規模実装の暫定予算候補はroot側消費1 GiB＋安全余裕20 GiB、tmpfs側消費1 GiB＋安全余裕1 GiB、各側inode消費10,000＋安全余裕10,000。実際の書込先や並列負荷に応じて保守的に増やし、同一制限を共有する需要は合算する。48 GiBの先行値を現在値とみなさない。必須quotaの適用有無・残量が確認不能（特にext4）の場合はHOLD_UNKNOWNのままOwnerへ戻す。実装前の既存観測手段で根拠が得られない場合は別の承認済み開発環境を選択可能。容量回収や設定変更、無断の例外で突破しない。WARNでの開始時は見積・余裕・観測値を報告し、各Taskの書込み前に再確認し、実エラーや必要残量不足で停止する。
- [ ] Python 3.10+を確認。新規インストールは禁止。検証のコマンドと影響を確認し、既存のsetup/cleanや実ファイル削除を含むテストは実行しない。

## Task 1: Read-only storage and quota observation

**Files:** Create `_scripts/maintenance/tempctl.py`, `_tests/temp-storage-test.py`.

**Interfaces:** Produces `decode_quota(raw: Dqblk, uid: int) -> dict`, `query_user_quota(fd: int, uid: int, fs_type: str) -> dict`, `filesystem_metrics(vfs: os.statvfs_result) -> dict`, `observe(path: str) -> dict`. `Dqblk` fields use the exact ABI below. Pure functions return the contract above; expected OS errors are represented as states. `observe` performs read-only FD operations only. Tests import module by exact file location with importlib, no import-time I/O (except definitions/imports).

- [ ] **Step 1 — RED:** write unittest cases in `ObservationTests` with mocked OS/ctypes. Assertions:
  - `test_quota_valid_mask_and_units`: raw valid=0x3f, curspace=9990758400, hard=soft=1024, curinodes=588622, inode limits=0 => used_bytes=9990758400, hard/soft=1048576 bytes, inode limits=0. This intentionally synthetic limit tests unit conversion, not the real Host limit.
  - `test_missing_valid_bits`: valid=0x02 => used_bytes retained, limit fields null, state not AVAILABLE; valid=0x3f and zero limits => AVAILABLE, zero preserved.
  - `test_quota_errors`: ENOSYS/EOPNOTSUPP -> UNSUPPORTED; EPERM/EACCES/ESRCH/EINVAL -> UNKNOWN; EIO -> ERROR; errno retained. No error implies unlimited quota.
  - `test_abi_guard`: non-Linux, non-x86_64, non-LP64 => no syscall invoked. `test_syscall_contract`: syscall number 443, QCMD 0x80000700, UID, FD, output buffer; no quota mutation call.
  - `test_capacity_reserved_blocks`: f_blocks=100, f_bfree=20, f_bavail=10, f_frsize=4096 -> used=327680, available=40960, total=409600. `test_inode_metrics`: f_files=100, f_ffree=30, f_favail=25 -> used=70, available=25. Missing/zero/contradictory denominators not normal.
  - `test_mount_identity_and_symlink`: use fake mountinfo, fdinfo mnt_id, resolved path; same FD for statvfs/quota, mount mismatch => UNKNOWN, FD closed on error. `test_missing_path`: no creation/fallback to arbitrary parent. `test_uid_mismatch`: no false ALLOW-capable observation. `test_group_project_unknown`: mount flags lacking applicability evidence do not mean unlimited.
- [ ] **Step 2 — Verify RED:** `python3 -B _tests/temp-storage-test.py ObservationTests -v` fails on missing module/interface/behavior. Record why; infrastructure failure is not a valid RED.
- [ ] **Step 3 — Implement:** ABI x86_64 LP64: syscall 443; Q_GETQUOTA=0x800007, USRQUOTA=0, QCMD=(op<<8)|type. ctypes structure 8 uint64 fields in order bhardlimit,bsoftlimit,curspace,ihardlimit,isoftlimit,curinodes,btime,itime; uint32 valid at offset 64; sizeof 72; reject incompatible ABI including pointer/long size, native byte order. Bits 1=block limits, 2=space, 4=inode limits, 8=inodes, 16=block grace, 32=inode grace. Use `CDLL(None,use_errno=True)` and exact typed syscall arguments. Q_GETQUOTA only. `O_PATH|O_DIRECTORY|O_CLOEXEC`, `fstatvfs(fd)` (on supported Linux), `/proc/self/fdinfo/<fd>` mnt_id and `/proc/self/mountinfo` exact match; use FD identity and readlink on fd to show effective path, decode mountinfo escapes, avoid relying on path prefixes or st_dev alone. Record `/proc/self/ns/mnt` identity. Handle failures, close FD in finally. No scans, no root, no fallback write. For tmpfs group/project applicability document evidence or keep UNKNOWN. Do not invent current observations for ext4.
- [ ] **Step 4 — Verify GREEN:** same command; all ObservationTests pass. Run only in-memory mock tests.
- [ ] **Step 5 — Local checkpoint:** `git diff --check` and targeted diff review. Record result. No commit unless explicitly authorized; if authorized, stage only the two named paths and commit only those paths (Japanese conventional message `feat: 一時ストレージ診断を追加`).

## Task 2: Pure preflight policy and CLI

**Files:** Modify `_scripts/maintenance/tempctl.py`, `_tests/temp-storage-test.py`.

**Interfaces:** Consumes `observe(path: str) -> dict`; produces `evaluate(observations: list[dict], required_bytes: int, required_inodes: int, now: int) -> dict`, `default_paths() -> list[str]`, `main(argv: list[str] | None = None) -> int`. `main` has injectable/mockable observation function via module patching. Contract above is authoritative.

- [ ] **Step 1 — RED:** `PolicyTests` and `CliTests` with in-memory observations (all required quota types AVAILABLE or documented NOT_APPLICABLE unless testing unknown). Assertions:
  - `test_threshold_boundaries`: exact 74/75/89/90 of 100 => ALLOW/WARN/WARN/WARN; sufficient budgets; 75/89 reason USAGE_WARNING, 90 reason USAGE_CRITICAL. Repeat for filesystem inode and finite quota with sufficient headroom. `test_reserved_capacity`: used=80 available=10 -> 88.89% WARN if quota and requested capacity permit.
  - `test_budget_and_inode_exhaustion`: required equals remaining succeeds if under warning thresholds; required>remaining => HOLD; inode zero => HOLD even with ample bytes. `test_quota_soft_hard_and_grace`: used=70, soft=80, hard=100, required=11 => HOLD_QUOTA even grace active; used=80 with positive demand HOLD; expired grace cannot allow. `test_zero_limits`: both valid zero means no quota cap, not filesystem unlimited.
  - `test_unknown_required_quota`: partial valid mask, EPERM, ESRCH, Group/Project UNKNOWN, ext4 UNSUPPORTED => HOLD_UNKNOWN. `test_readonly_and_missing_observation`: readonly => HOLD_CAPACITY; missing required observation => HOLD_UNKNOWN. `test_same_filesystem_no_double_count`: same underlying quota, remaining=100, Task total demand=150 => HOLD, not 200 available. `test_independent_mounts`: /tmp and /dev/shm not aggregated; both evaluated. `test_multiple_failures`: quota+capacity+unknown => 23, all reasons retained in order. `test_root_95`: synthetic 95% and 48 GiB available, 1 GiB demand + 20 GiB reserve = 21 GiB, sufficient inode and all quota applicability/limits known, writable mount => WARN/10 with USAGE_CRITICAL; same fixture with ext4 quota UNKNOWN/UNSUPPORTED => HOLD_UNKNOWN/23; 20 GiB available against 21 GiB => HOLD_CAPACITY/20; exactly 21 GiB => WARN/10 if other gates pass. `test_critical_quota_and_inode`: 90%+ finite quota or inode usage with sufficient budget => WARN/10; insufficient remaining quota/inode => HOLD_QUOTA/HOLD_INODE; exhausted cap => HOLD even if other metrics normal. `test_critical_readonly`: high usage and readonly => HOLD_CAPACITY. `test_shared_budget`: two paths sharing quota cannot satisfy a combined requirement by summing available values.
  - `test_cli_missing_required_args`: preflight no path/required values or negative/zero => 40. `test_status_partial_is_not_allow`: status with unknown outputs coverage=PARTIAL, preflight=null, exit 0. `test_json_schema`: parse stdout as one JSON, schema_version=1, unknown fields null, write_probe=NOT_PERFORMED, preflight exit matches verdict. `test_default_paths`: mocks HOME/TMPDIR/cwd, includes explicit defaults, dedup, no file creation. `test_explicit_paths_override_defaults`: exact requested list only. `test_no_mutation_commands`: cleanup/probe command invalid; no write calls. `test_internal_error`: unexpected internal exception => 50, no false normal.
- [ ] **Step 2 — Verify RED:** `python3 -B _tests/temp-storage-test.py PolicyTests CliTests -v` fails because interfaces/behavior not implemented.
- [ ] **Step 3 — Implement:** policy as pure integer comparisons; state/error handling and deterministic precedence per contract. `status` and `doctor` use same observations; doctor includes support/limitations in human display and JSON errors/reason. Main uses argparse, JSON strict encoding, text summaries and documented exits. Do not invoke any external command or write files. Use `if __name__ == '__main__': raise SystemExit(main())`. No automatic process termination or wrapper.
- [ ] **Step 4 — Verify GREEN:** `python3 -B _tests/temp-storage-test.py -v` all tests pass. `python3 -B _scripts/maintenance/tempctl.py --help` exits 0; no actual observation needed for help.
- [ ] **Step 5 — Local checkpoint:** targeted diff + `git diff --check`; optional local commit only if explicitly authorized, scoped paths `feat: 一時ストレージの事前判定を追加`.

## Task 3: Make integration and Runbook

**Files:** Create `_mk/temp-storage.mk`, `_docs/TEMPORARY_STORAGE_RUNBOOK.md`; modify `Makefile`, `_tests/temp-storage-test.py`.

**Interfaces:** `temp-status`, `temp-doctor`, `temp-test` Make targets; `temp-preflight` uses required variables `TEMP_PATH`, `TEMP_REQUIRED_BYTES`, `TEMP_REQUIRED_INODES`. No setup/install target. CLI direct invocation is canonical for multi-path and exact exits.

- [ ] **Step 1 — RED:** `IntegrationContractTests` assert the exact include `include _mk/temp-storage.mk`, existing test dependencies retained with `temp-test` appended, targets present, and no dependency from all/install/setup/prepare/sync/clean into new targets. Mocked subprocess for CLI behavior, not actual OS mutations. Add tests for documented input validation and safe Make variable transport: use GNU Make target-specific export of values and double-quoted shell environment references; no direct interpolation into recipes, no eval. For untrusted input use direct CLI, not Make assignments (Make expansion can execute functions). Assert Makefile has no setup, rm, sudo, install recipe in added module. Avoid temp fixtures or actual destructive test suite. Static checks are supplemented by safe `make -n` below.
- [ ] **Step 2 — Verify RED:** `python3 -B _tests/temp-storage-test.py IntegrationContractTests -v` fails due missing module/targets.
- [ ] **Step 3 — Implement:** include new module after memory.mk and append `temp-test` to `test` dependencies without changing existing ones. Mark new targets .PHONY; use `python3 -B` and quoted repo-relative paths, Japanese help comments consistent with existing Makefile. `temp-preflight` requires all three variables and passes `--path "$${TEMP_PATH}" --required-bytes "$${TEMP_REQUIRED_BYTES}" --required-inodes "$${TEMP_REQUIRED_INODES}"`; use target-specific exports, no shell eval, no automatic setup. Do not promise numeric CLI exit from make (GNU Make may normalize failures to 2); use CLI JSON for automation. Runbook in Japanese: actual commands, schema/exit semantics, how to interpret 0/null and limits, example observed /tmp quota and ext4 risk, scope/unknowns, 75/90 health thresholds (CRITICAL alone is not HOLD), demand plus safety reserve in required values, WARN/10 conditional continuation, example root 95% with 48 GiB and 21 GiB budget (quota unknown still HOLD), manual recovery process (stop affected writes, inspect diffs/untracked/zero or partial files, owner-approved capacity recovery, recheck, restore only confirmed damage, retest), no indiscriminate cleanup or automatic retries. Document tmpfs memory pressure, mount namespaces, explicit path coverage, no write probe, existing age-clean risk, read-only status not equivalent to safe recovery. Rollback: no installed state; revert via separately authorized change, no deletion in this task.
- [ ] **Step 4 — Verify GREEN:** `python3 -B _tests/temp-storage-test.py -v`; inspect existing include evaluation and recipes for side effects BEFORE any make invocation, then `make -n temp-status temp-doctor temp-test` and `make -n temp-preflight TEMP_PATH=/tmp TEMP_REQUIRED_BYTES=1048576 TEMP_REQUIRED_INODES=100` in authorized environment. Expected only read-only CLI / synthetic test commands. If common-mk missing or evaluation unsafe, do not repair symlinks or run; mark NOT_RUN with reason. `make test` only if all preexisting tests verified no prohibited writes/deletions/config operations; otherwise report NOT_RUN (not a failure or pass). `git diff --check`, review scope and existing changes.
- [ ] **Step 5 — Local checkpoint:** optional local commit only if explicitly authorized, named paths only (`feat: 一時ストレージ診断の運用手順を追加`). Otherwise leave changes in approved working tree; no GitHub write.

## Completion / Stop Conditions

Completion: three tasks implemented in approved workspace; required synthetic tests pass; scope diff checked; CLI/Runbook usable; Make dry-run verified or explicit limitation. No requirement to reproduce historic EDQUOT or pass actual Host preflight. No independent review by default. A single self-check is enough for the implementation report; unresolved defects with real risk prevent unsafe operations, unrelated findings are backlog.

Stop: insufficient capacity or safety reserve/inode/quota, mandatory observation unknown, EDQUOT/ENOSPC (usage 90% alone is not a stop), unknown authorization/identity, conflicting edits, unsafe commands, required privileges, test failure requiring out-of-scope changes. Preserve existing work, report actual state; do not clean, reset, relocate, modify system or auto-start corrective/review tasks.

## Execution Report Contract

```yaml
task: TEMPORARY_STORAGE_MVP_IMPLEMENTATION
issue: yohi/dotfiles-system#31
architecture: C_HYBRID
design_version: '0.3'
overall_result: UNKNOWN # COMPLETED_LOCAL / COMPLETED_WITH_LIMITATIONS / BLOCKED / PARTIAL
checkpoint: HUMAN_OWNER_PUBLICATION_OR_USAGE_DECISION
identity:
  repository: UNKNOWN
  branch: UNKNOWN
  starting_head: UNKNOWN
  final_head: UNKNOWN
  existing_changes_preserved: UNKNOWN
validation:
  synthetic_observation_tests: NOT_RUN
  synthetic_policy_cli_tests: NOT_RUN
  integration_contract_tests: NOT_RUN
  make_dry_run: NOT_RUN
  existing_regression_tests: NOT_RUN
  diff_check: NOT_RUN
  actual_host_acceptance: NOT_RUN
results:
  quota_diagnostics: UNKNOWN
  preflight: UNKNOWN
  runbook: UNKNOWN
  residual_risks: []
side_effects:
  local_source_changes: UNKNOWN
  local_commit: false
  github_write: false
  host_installation: false
  host_configuration_changed: false
  cleanup_execution: false
  files_deleted: false
  privilege_escalation: false
  external_dependency_added: false
  additional_daemons: 0
stop_here: true
next_task_started: false
```

Replace placeholders with actual results; never claim existing unrelated changes preserved without evidence. Test count and commands, observed failures, unexecuted checks and reasons, unapproved operations, exact changed paths and owner options must be reported. A working CLI is not evidence of incident recovery or production acceptance.

## Sources / implementation references

- Issue #31: https://github.com/yohi/dotfiles-system/issues/31
- Existing Makefile: https://github.com/yohi/dotfiles-system/blob/master/Makefile
- Existing repository conventions: https://github.com/yohi/dotfiles-system/blob/master/AGENTS.md
- Linux quota syscall: https://man7.org/linux/man-pages/man2/quotactl_fd.2.html
- Linux Q_GETQUOTA: https://www.man7.org/linux/man-pages/man2/q_getquota.2const.html
- Linux 7.0 tmpfs: https://docs.kernel.org/7.0/filesystems/tmpfs.html

## Plan handoff / review

Policy v0.3 is approved for this limited plan amendment; implementation remains not executed and requires separate authorization. Planning self-check: observation/ABI -> Task 1; policy/CLI -> Task 2; integration/Runbook -> Task 3; excluded lifecycle/cleanup/timers/install preserved. Native execution is recommended for one small tightly coupled module, with one bounded final self-check and Human Owner checkpoint. Independent review only with explicit necessity and Owner approval. Local repository HEAD, common rules file content, actual workspace capacity and platform behavior must be confirmed by executor. The Owner authorized this plan-only update on the existing feature branch. No further remote publication by the implementation worker is authorized.
