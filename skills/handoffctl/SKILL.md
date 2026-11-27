---
name: handoffctl
description: 當使用者要將已批准的任務原文及附件交給工作端、核對實收內容，或在回覆遺失後查回同一個工作時使用。
---

# 操作 handoffctl

RC19 供私有核驗與已批准現場試行。支援工作身分查回、已批准檔案的實收核對、操作員編排的 checkpoint，以及 `agent-muse-channel` 的目的地和輸入匯出核對。

按本單適用的已批准 execution profile 執行，記錄 launcher、UID／GID、Codex 版本、sandbox、approval、網路能力及可觀察 route。私有試行若獲准使用 root、`danger-full-access` 或 provider 網路，授權只對該試行生效，不作其他任務的預設。provider 請求需要網路，任務原文的工具禁網要求與 worker 實際能力各按證據記錄。採用已測的 120 秒監督時，清理證據限已測 process group，`setsid` 分離工作階段列 `NOT_TESTED`。原生匯出保留 observer-supplied provenance，缺證記 `UNKNOWN` 並查原 key。

1. 從可信來源取得 CLI，先看 `--version` 及 `doctor`。只用同一位操作員控制的持久本機 `--state` 目錄。未指定外部目的地時可先處理本機檔案。
2. 保留使用者的原始檔，`pack` 只列已批准附件。當 relay 說曾轉寫時，索取其實際轉寫檔，以 `compare` 比對。內容不同時讓使用者核對差異，再決定採用哪個版本。
3. 選定工作 key 和 adapter。`probe` 只跑固定本機工作。`files` 使用 `submit`、`checkout` 後，由已獲授權的渠道傳送檔案。跨機交付須從獨立可信渠道取得包的批准摘要。
4. 查單先用同一帳本與 key。VM 重啟後先確認原持久路徑和原帳本，不能用新的空帳本續跑。`status KEY --local` 可在原主機找回實體目錄。重建後須從原掛載或可驗證的備份核對原件，缺件就停止。`CLAIMED` 的固定工作可用 `reconcile KEY` 核對已登記的退出結果，`UNRESOLVED` 時保留原單。`UNKNOWN` 表示缺乏當時的工作端證據。
5. `receipt` 的 `--received-prompt` 取自工作端該次輸入紀錄匯出的實際正文。不得用批准原稿或發送副本代替。`finish` 只記操作員回報的退出碼，工作產物需另外逐項驗收。
6. 核准路由使用 `submit --adapter files --target ID --attachments ...` 和 `channel show`。領取由原帳本所在端以 `channel checkout` 完成。離線收件可用下列 `channel receive`，只備妥未受監看的私有 `run/input/`；`INPUT_PREPARED` 不表示已領取、已啟動、取得原生輸入或證明持久性。附件順序取實收 envelope。`channel verify` 仍在能查原帳本處核對實收目錄；可信觀察端取得同單完整輸入及 worker／session／turn 後，才用 `channel verify --stage attest` 和 `channel finish`。狀態不明時保留現況並查原 key，不自動重試或重派。

以下假設 `APP` 是已核對的 `.pyz`、`STATE` 是原帳本目錄、`KEY` 是要查的工作編號。命令適用於任意工作目錄。

```sh
python3 -I "$APP" --version
python3 -I "$APP" --state "$STATE" --json doctor
python3 -I "$APP" --state "$STATE" --json status "$KEY"
python3 -I "$APP" --state "$STATE" --json verify-probe "$KEY"
```

`verify-probe` 只讀原成功試行的帳本、輸入、收據、監察證據及實際結果，不啟動新工作。缺少資料或不符時停止並保留 `MISMATCH`；`NOT_FOUND` 不表示可以自動補建。

收件不帶 `--state`。`KEY`、`TARGET` 和完整原始 envelope 的 `ENVELOPE_SHA256` 須獨立可信；與檔案只走同一聊天時，不能據此認定來源。`NEW_RUN` 必須不存在，父目錄必須私有且由收件者持有。

```sh
python3 -I -S -B "$APP" channel receive "$KEY" --target "$TARGET" \
  --expected-envelope-sha256 "$ENVELOPE_SHA256" --delivery "$DELIVERY" --bundle "$BUNDLE" --run "$NEW_RUN"
```

完整交付範例及驗收條件見來源包的 [README.md](../../README.md) 及 [docs/ACCEPTANCE.md](../../docs/ACCEPTANCE.md)。
