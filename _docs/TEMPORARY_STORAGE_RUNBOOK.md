# Temporary Storage 診断 Runbook

この文書は、読み取り専用の`tempctl.py`を使ってfilesystem容量、inode、User quotaを確認し、Task開始前の必要量を判定する手順です。診断は観測時点の情報であり、実書込みの成功や将来の空きを保証しません。

## 実行方法

```bash
python3 -B _scripts/maintenance/tempctl.py status
python3 -B _scripts/maintenance/tempctl.py doctor --json
python3 -B _scripts/maintenance/tempctl.py preflight \
  --path /tmp \
  --required-bytes 22548578304 \
  --required-inodes 20000 \
  --json
```

`status`と`doctor`は、Pathを省略すると`/tmp`、`/dev/shm`、`/var/tmp`、`HOME`、現在の作業Path、設定済みの`TMPDIR`を調べます。`--path`を指定すると、指定Pathだけを対象にします。存在しないPathは作成しません。`preflight`ではPathと正の整数の必要量を明示してください。

必要量にはTaskが使う最大見積量と、Task終了後にも残す安全余裕の合計を指定します。例えば消費量1 GiBと安全余裕20 GiBなら、`--required-bytes`には21 GiB（22,548,578,304 bytes）を渡します。inodeも同じ考え方で合算します。見積量や安全余裕が分からない場合は実行を開始しないでください。

異なるfilesystemに別の予算が必要なら、Pathごとに`preflight`を実行し、全ての結果を確認してください。指定した各PathにTask全体の必要量を適用します。同一filesystemや同一quotaを共有するPathの空き容量を足し合わせて使うことはありません。

GNU Makeからは次の明示的Targetも利用できます。

```bash
make temp-status
make temp-doctor
make temp-preflight \
  TEMP_PATH=/tmp \
  TEMP_REQUIRED_BYTES=22548578304 \
  TEMP_REQUIRED_INODES=20000
make temp-test
```

Makeの変数展開を避けるため、信頼できない値をMake変数に渡さず、直接CLIを使ってください。複数Pathや終了値を正確に扱う自動化ではCLIを利用します。GNU Makeは失敗したRecipeの終了値を正規化することがあります。

## 判定と出力の読み方

HealthとExecution Decisionは別の結果です。

| 使用率 | Health | Preflightへの影響 |
|---|---|---|
| 75%未満 | NORMAL | 他の条件が成立すれば`ALLOW` |
| 75%以上90%未満 | WARNING | 他の条件が成立すれば`WARN` |
| 90%以上 | CRITICAL | 単独ではHOLDにせず、他の条件が成立すれば`WARN` |

`USAGE_WARNING`と`USAGE_CRITICAL`はHealthの理由コードです。使用率が高くても必要量、安全余裕、inode、適用されるquota、書込み可能性、必須観測がすべて成立するなら`WARN`で続行可能です。例えばrootが95%使用・空き48 GiBで、必要量がTask消費1 GiBと安全余裕20 GiBの合計21 GiBなら容量ゲートは成立します。ただしext4 quotaが不明なら、全体結果は`HOLD_UNKNOWN`です。

Preflightは全Pathでfilesystemの利用可能容量・inodeとquotaの残量を独立に比較します。残量と必要量が等しい場合は容量条件を満たします。quotaは有効な非ゼロsoft/hard limitの小さい値を使い、猶予期間を容量として数えません。有効な両limitが0の場合だけ、そのquota種別の上限制約なしと扱います。valid bit欠損や照会失敗は無制限とみなしません。read-only filesystemは`HOLD_CAPACITY`です。

JSONはschema version 1の単一文書です。`coverage`が`PARTIAL`の場合、nullや未知状態を安全の証明に使わないでください。`status`と`doctor`は診断生成に成功すれば終了値0ですが、Task開始許可ではありません。`preflight`だけが`ALLOW`、`WARN`、`HOLD`を返します。

| 終了値 | 意味 |
|---:|---|
| 0 | `ALLOW`。`status`/`doctor`では診断生成成功を示すだけです |
| 10 | `WARN`。HealthがWARNING/CRITICALだが各実行ゲートは成立 |
| 20 | `HOLD_CAPACITY`。必要容量不足またはread-only |
| 21 | `HOLD_INODE`。必要inode不足 |
| 22 | `HOLD_QUOTA`。quota上限到達または残量不足 |
| 23 | `HOLD_UNKNOWN`。必須値がUNKNOWN/UNSUPPORTED/ERROR |
| 40 | `INVALID_INPUT`。Pathや必要量が不正・不足 |
| 50 | `INTERNAL_ERROR`。予期しない内部エラー |

複数のHOLDがある場合は`INTERNAL_ERROR`、入力不正、UNKNOWN、QUOTA、INODE、CAPACITYの順で終了値を決めます。理由一覧には各Pathの全理由を残します。

## Quotaと対象範囲

このMVPはLinux x86_64 LP64での読み取り専用`Q_GETQUOTA`によるtmpfs User quota観測を対象とします。Group quotaは有効化されていない根拠がある場合だけ`NOT_APPLICABLE`です。Project quotaは対象kernelのtmpfs実装で非対応と確認できる場合だけ`NOT_APPLICABLE`になります。有効なGroup quotaや適用可能性を確認できないquotaはHOLDになります。

過去の調査例では、`/tmp`のUID 1000 User quotaは約9.3 GiB使用、soft/hardとも約24.3 GiBで、inode上限は0（valid bitあり）でした。これは当時の例であり、現在値や別Hostの値として使わないでください。

ext4 quotaの完全観測はMVP対象外です。mount options、super options、`/proc/fs/ext4/<device>/options`の`noquota`単独では、実効quota非適用を保証できません。そのためext4の実効quota状態を確認できない場合、User・Group・Project quotaは`UNKNOWN`となり、Preflightは`HOLD_UNKNOWN`（終了値23）を返します。

quotaがUNKNOWNでも、`status` / `doctor`によるfilesystem容量・inodeの診断は引き続き利用できます。ただし診断結果はTask実行許可ではありません。HOLDを回避するために安全条件を無効化しないでください。ext4 quota対応の拡張は、別途Human Ownerの判断事項です。

観測できるのは指定されたPathだけです。Taskの書込み先全てを利用者が指定してください。診断とTaskのUIDおよびmount namespaceが異なる場合、setuid、コンテナ、別ユーザーの書込み主体にこの判定を流用しないでください。

## 制約

- 診断は浅いmetadataだけを読み取り、ファイルを作成・変更・削除しません。Write Probeはありません。
- ACL、MAC、権限、inode所有者、tmpfsの実メモリ圧、将来の競合や空き容量予約は判定しません。
- `/tmp`と`/dev/shm`は別filesystemとして扱います。tmpfsの容量上限に達する前にメモリまたはswap圧力が生じる可能性があります。
- 読み取り専用の`status`が正常終了しても、Preflightの`ALLOW`や安全な復旧を意味しません。
- OS標準のsystemd-tmpfilesによる既存の年齢ベース清掃設定はこのツールの管理対象外です。必要なデータまで削除されないよう、Task固有の保持要件を別途確認してください。

## EDQUOT / ENOSPC発生時

1. 影響を受けた書込みTaskを止め、同じ処理を自動再試行しないでください。
2. `git diff`、未追跡ファイル、ゼロ長または一部だけ書かれた出力を確認し、影響範囲を記録してください。
3. 該当Pathを明示して`status`または`doctor`を実行し、capacity、inode、quota、coverageを確認してください。
4. 必要な容量回復はOwnerの承認を得てから行ってください。無差別な一時領域削除やquota・mount設定変更は行わないでください。
5. 回復後に同じPathの診断とPreflightを再実行してください。破損が確認された出力だけをOwner承認の手順で復旧し、その後にTaskを再実行してください。

このRunbookとCLIは復旧を自動化しません。導入済み状態はないため、Rollbackは別途承認された変更として実施し、このTaskではファイルを削除しません。
