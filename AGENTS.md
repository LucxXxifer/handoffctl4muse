# 專案約定

- `src/handoffctl/` 維護 L1／L2 的原封包、單機帳本、交付、分段 checkpoint、固定合成工作及 L5 的路由與收件核對。L3／L4 不納入本版。`0.1.0rc19` 是候選版，現場驗收按逐單證據判定。以 Python 3.11+ 標準庫維護，面向本機 POSIX 檔案系統。
- `agent-muse-channel` 的目標與附件順序一併存於同一原帳本 manifest，bundle、receipt 和 checkpoint 沿用 v1。順序的觀察值只取實收 envelope。可信觀察端負責取得完整輸入匯出和執行識別，CLI 限於核對所供證據。
- `channel receive` 使用獨立定錨的原始 envelope，只備妥不受監看的私有 `run/input/`。不開啟原帳本、不派工，也不產生執行端 v1 回條；錯件不得建立 run，已存在的 run 不重用。
- 修改 CLI 請同步核對 `tests/test_cli.py` 的 stdout、退出碼、重送及 `UNKNOWN` 語義。新功能不得令未決的已領取工作自行再執行。
- 測試使用私人臨時目錄與合成資料。先跑相關測試，再跑 `make test`。調整發佈清單後，從新目錄執行 `make release OUT=…` 並核對實際內容。
- `examples/` 只放合成的固定試行資料。真機證據、私有設定、完整對話及帳本置於候選來源目錄外。
- 更新文件時，清楚說明哪個程序看見哪些 bytes、哪一方回報結果，以及哪些結果已由產物驗證。沿用使用者已批准的 root／non-root、sandbox、approval 與網路 profile。provider 請求需要網路，任務禁網要求與實際能力各按證據記錄，清理宣稱限已測 process group，`setsid` 未測。保留 observer-supplied provenance 與 `UNKNOWN` 原單查回語義。發佈按實際目的地、既有授權及宣稱核對，見 [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)。
- Multi-agent review state belongs in an external workflow sidecar. Do not add planning, gate, route, or review states to `ledger.sqlite3` schema v2. See [docs/MULTI_AGENT_WORKFLOW.md](docs/MULTI_AGENT_WORKFLOW.md) for the agent-agnostic boundary and optional handoff evidence.
