# ハードウェア適応型OSチューニング 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `setup-system` からマシンスペックに応じた保守的なOSメモリ設定を自動適用する。

**Architecture:** root不要のシェルテストで環境検出・設定選択・操作モードを検証する。専用スクリプトが `/etc/sysctl.d/` の固有ファイルを管理し、`setup-system` が既存zram判定と同様にそれを呼ぶ。

**Tech Stack:** Bash (`set -euo pipefail`)、GNU/Linux sysctl、Make

**Spec:** `docs/superpowers/specs/2026-12-10-hardware-aware-os-tuning-design.md`

## Global Constraints

- Chrome、GNOME、systemd全体の制限、OOM killer挙動は変更しない。
- `drop_caches`、既存swapの無効化、無条件の再起動は行わない。
- zramはこの初回実装で導入・再構成しない。
- 専用設定ファイルのみを所有し、他のsysctl設定を上書き・削除しない。
- root不要のモックテストを用意する。

## Review Focus

- 非Linux環境、必要コマンド欠落、検出失敗 — 安全にスキップし、`setup-system` を阻害しない。
- 既存設定ファイルが別管理者により変更済み — restore時に無断削除しない。
- メモリ値の境界（RAM 8/16/32 GiB）と未知CPU — 決定的な保守プロファイルを選ぶ。
- sysctl適用失敗／部分適用 — 明確な失敗を返し、再実行可能にする。
- zramとNVMe swapの併用 — 既存状態を検出表示するだけで構成を変更しない。

---

### Task 1: 環境判定とプロファイル選択

**Files:**
- Create: `_tests/memory-tuning-test.sh`
- Create: `_scripts/memory-tuning.sh`

**Interfaces:**
- `memory-tuning.sh` は `status|apply|restore` と `--dry-run` を受け付ける。環境変数 `MEMORY_TUNING_ROOT` でsysctl等のルートをテスト用に差し替える。
- RAMは `/proc/meminfo` の `MemTotal`、CPU論理数は `nproc`、swap/zramは `/proc/swaps` または差し替え可能なコマンド出力から検出する。

- [x] **Step 1: プロファイル選択の失敗テストを書く**

`_tests/memory-tuning-test.sh` に一時fixtureを作り、30 GiB/16 CPU環境でのdry-runが予告だけを表示しファイルを作らないこと、未知・不足情報で安全なfallbackを選ぶこと、非Linuxをスキップすることをテストする。境界値8/16/32 GiBも固定する。

- [x] **Step 2: テストが失敗することを確認**

Run: `bash _tests/memory-tuning-test.sh`
Expected: 未実装のため失敗。

- [x] **Step 3: 検出と選択を実装**

`_scripts/memory-tuning.sh` にテスト用ルート差し替えとコマンド差し替えを設け、検出結果と選択プロファイルを表示する。選択するsysctlキー・値は設計書の安全制約に合う最小セットとし、カーネル既定値を確認して実装時に固定する。少なくとも `vm.swappiness` は適用プロファイルに含め、dirty比率等は用途上の根拠がない限り変更しない。

- [x] **Step 4: テストを再実行**

Run: `bash _tests/memory-tuning-test.sh`
Expected: 検出、境界、dry-run、fallbackテストがすべてPASS。

### Task 2: 適用・状態確認・復元

**Files:**
- Modify: `_tests/memory-tuning-test.sh`
- Modify: `_scripts/memory-tuning.sh`

**Interfaces:**
- `apply` はrootを要求し専用の `/etc/sysctl.d/90-dotfiles-memory-tuning.conf` のみを作成し、sysctlを適用・検証する。
- `status` は検出プロファイル、管理ファイル、現在のsysctl値、swap/zram状態を表示する。
- `restore` は管理ファイルがスクリプト所有のままの場合にのみ削除して既定値を再ロードする。内容が改変されていれば停止して保護する。

- [x] **Step 1: apply/status/restoreの失敗テストを書く**

適用値・専用ファイル内容、冪等な再適用、status出力、restore後のファイル除去と既定値復元、管理ファイル改変時の非破壊停止、sysctl失敗時のエラーを確認する。

- [x] **Step 2: 新規テストが失敗することを確認**

Run: `bash _tests/memory-tuning-test.sh`
Expected: 操作モードの未実装ケースが失敗。

- [x] **Step 3: 操作モードを実装**

変更前に対象ファイルが既存ならバックアップし、専用ファイルだけを管理する。適用後の値を読み戻して検証する。テスト時はsysctl実行をmock可能にする。

- [x] **Step 4: テストを再実行**

Run: `bash _tests/memory-tuning-test.sh`
Expected: 全テストPASS。root不要の一時領域のみを変更。

### Task 3: setup-systemへの自動統合

**Files:**
- Modify: `_mk/system.mk:2-11`
- Modify: `Makefile`（テストターゲットが必要な場合のみ）

**Interfaces:**
- `_mk/system.mk` から `sudo _scripts/memory-tuning.sh apply` を呼ぶ。チューニング失敗時は警告を表示して既存セットアップを継続する。

- [x] **Step 1: Make統合の確認手順を用意**

Makeのdry-runまたはshell mockで、自動セットアップがチューニングを一度呼び、失敗を許容することを検証する。

- [x] **Step 2: テストが失敗することを確認**

Run: `make -n setup-system`
Expected: 新スクリプト呼び出しがまだ含まれないことを確認。

- [x] **Step 3: setup-systemへ統合**

既存のzram要件チェックに続けてチューニングを呼び、警告付きで失敗を許容する。既存の一括 `memory-optimize` は変更しない。

- [x] **Step 4: 全体検証**

Run: `bash _tests/memory-tuning-test.sh` および `make -n setup-system`
Expected: テストPASS、dry-runに自動呼び出しが表示される。実ホストには適用しない。
