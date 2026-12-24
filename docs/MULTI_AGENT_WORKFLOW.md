# 多 Agent 通用工作流

此文件定義可搭配 Codex、Antigravity、OpenCode、Claude Code、Cursor、Windsurf、Gemini CLI、Hermes、Aider、WorkBuddy 或其他代理的角色與檔案介面。角色由操作者指定，工具名稱不決定任務權限。

## 責任邊界

- 操作者批准 spec、執行環境、Agent 路由及 gate 命令。
- 規劃者根據已批准的 spec 提交計劃。計劃審查者回報精確結論與問題，不直接改寫計劃。
- 執行者只在獨立 Git worktree 實作，提交候選 commit，並保留可重現的測試輸出。
- Gate 執行已批准的命令，核對 commit ancestry、worktree 狀態與二進位 diff。
- 終審者使用新的審查會話，檢查已批准的 spec、gate 證據和 diff。操作者保留最終接受權。
- 工件雜湊可證明內容與記錄值相符，不能證明簽署者身分，也不能防止同一帳戶同時竄改工件及其記錄。

## 交接工件

建議將控制資料放在目標 repository 外的私人目錄，限制為操作者可讀寫。每個任務以唯一識別碼分目錄。常見工件如下。

| 工件 | 責任 |
| --- | --- |
| `00-control.json` | 外部 sidecar 記錄工作狀態、路由、核准命令及各項摘要 |
| `01-spec.md` | 操作者批准的範圍、限制與驗收條件 |
| `02-plan.md` | 規劃者提交的檔案範圍、介面、測試和回退計劃 |
| `03-plan-audit.md` | 計劃審查結論，開頭包含 `VERDICT: APPROVED` 或 `VERDICT: CHANGES_REQUESTED` |
| `04-gate-report.json` | Gate 的基準、候選 commit、檢查、命令結果和摘要 |
| `04-diff.patch` | 由 Git 產生的候選變更二進位 diff |
| `05-final-audit.md` | 獨立終審結論，開頭包含 `VERDICT: PASS` 或 `VERDICT: FAIL` |

控制檔每次狀態更新應在同一目錄寫暫存檔、同步檔案後原子替換。限制工件目錄權限。雜湊用於發現意外漂移，正式簽章與防止具相同檔案權限的使用者竄改需由其他機制提供。

## 典型執行順序

1. 以新工作識別碼建立外部工件目錄，記錄目標 repository、基準 commit、角色及各 Agent 的介面模式。路由未核實時保持未驗證並拒絕推進。
2. 鎖定 `01-spec.md` 的 SHA-256 和 40 碼基準 commit。之後需求變更應建立新工作識別碼並註明前案取代關係。
3. 登記 `02-plan.md` 摘要，審查者產生計劃 verdict。超過計劃修訂上限時停在升級處理狀態。
4. 操作者明確批准計劃和 gate profile 後，執行者在獨立 worktree 修改並提交候選 commit。不得直接在主要工作目錄實作。
5. Gate 重新核對 spec 摘要、空白的 porcelain status、基準 commit 是候選 commit 的祖先，再依序執行批准的 argv 命令。產生 `04-diff.patch` 和包含其摘要、統計及日誌的報告。
6. 終審者在全新會話檢閱 spec、gate report、diff 和測試輸出。最終 PASS 只適用於完全相同的候選 commit 與 diff 摘要。
7. 操作者核對證據後決定接受。若審查失敗，依核准的返工上限重跑 gate；上限到達時停止並交由人處理。

控制器可用三個獨立熔斷計數，避免一類返工消耗另一類上限：計劃要求修改最多一次、每輪 gate 失敗最多三次、終審 FAIL 後最多重跑兩輪。任一上限觸發即進入人工處理狀態。中止及需求升版應留下原因和前後工作識別碼。

## Agent 角色介面

每個角色登記 `agent_id`、`adapter_mode`、`model_hint`、獨立性等級及已核實狀態。介面模式可採單次 CLI、桌面人工橋接或遠端 VM 通道。審計輸出應是明確檔案，審查 verdict 出現在首五行內。未登記或未核實的路由應 fail closed。

執行者與審查者的工具及供應商資訊應如實記錄。跨供應商等級只適用於使用不同供應商的全新審查會話；桌面人工橋接或本地測試本身不能證明獨立性。未能查證時標註未測。

## 與 `handoffctl` 的選用關聯

`flow_helper.py` 或其他外部 sidecar 負責工作流狀態、批准的 gate profile、Git worktree、候選 commit 和 review 工件。這些資料不得寫進 `handoffctl` 的 `ledger.sqlite3` v2。

需要核對任務原件時，可選擇用現有 `handoffctl` 指令處理 bundle、submit、channel、receipt 和 checkpoint。它不提供 gate、route check 或 review 狀態轉換命令。`handoff_ref` 只作唯讀關聯欄位，sidecar 不應啟動 handoffctl 或變更其帳本。

`handoffctl` 中已領取但結果不明的工作沿用原 key 查回，保留 `CLAIMED` 或 `UNKNOWN`；不得以新 key 重派來繞過不確定狀態。

使用 `checkout` 或 `channel checkout` 時，遵守該指令的本機 POSIX 檔案系統限制，包括私有父目錄、同一掛載、輸出位置在 state 外、路徑不含空白，以及不支援 btrfs。以 CLI 回報為準並核對實際輸出，不把這些限制套用成 sidecar 的假想 handoffctl 功能。

## 驗收與交付

證據包應包含基準與候選 commit、乾淨工作樹輸出、檔名清單、diff 及 gate report、測試命令與結果、路由核實狀態、工具版本和未測項目。私有原件、帳本、完整對話與憑證不得混進公開來源封裝。公開文件需符合 release allowlist 及隱私 marker 檢查，檔案路徑須以一般化範例表示。

本文件規範跨代理協作邊界。Sidecar 的實際 CLI 參數、狀態轉換與測試範圍應以其獨立 repository 文件及測試為準。
