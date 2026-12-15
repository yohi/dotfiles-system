# 一時ストレージ診断（明示実行のみ）
.PHONY: temp-status temp-doctor temp-preflight temp-test

temp-status: ## 一時ストレージの状態を表示します
	@python3 -B _scripts/maintenance/tempctl.py status

temp-doctor: ## 一時ストレージ診断と制約を表示します
	@python3 -B _scripts/maintenance/tempctl.py doctor

temp-preflight: export TEMP_PATH = $(TEMP_PATH)
temp-preflight: export TEMP_REQUIRED_BYTES = $(TEMP_REQUIRED_BYTES)
temp-preflight: export TEMP_REQUIRED_INODES = $(TEMP_REQUIRED_INODES)
temp-preflight: ## 指定PathとTask予算で一時ストレージを事前判定します
	@test -n "$${TEMP_PATH}" -a -n "$${TEMP_REQUIRED_BYTES}" -a -n "$${TEMP_REQUIRED_INODES}" || { echo "TEMP_PATH, TEMP_REQUIRED_BYTES, TEMP_REQUIRED_INODES が必要です" >&2; exit 40; }
	@python3 -B _scripts/maintenance/tempctl.py preflight --path "$${TEMP_PATH}" --required-bytes "$${TEMP_REQUIRED_BYTES}" --required-inodes "$${TEMP_REQUIRED_INODES}"

temp-test: ## 一時ストレージ診断の合成テストを実行します
	@python3 -B _tests/temp-storage-test.py -v
