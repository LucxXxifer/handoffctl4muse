# Handoffctl for Muse (H4M)

[English](README.en.md) · [安裝與操作指南](docs/USAGE.md) · [多 Agent 通用工作流](docs/MULTI_AGENT_WORKFLOW.md) · [預發版標籤與原始碼](https://github.com/LucxXxifer/handoffctl4muse/releases/tag/v0.1.0rc19)

## 這是什麼工具？

**H4M** 是一個核對 Agent 任務交接的命令列工具，指令是 `handoffctl`。當 Meta Muse AI 將任務交給 Codex CLI 或其他 Agent，你可以核對提示詞和附件有沒有原樣送達；如果回覆中斷，也能用原工作編號查回紀錄，從已驗收的成果接續。

<a id="muse-vm-安裝提醒"></a>

> **Muse Secure VM 可能換機。** 首次安裝以 `/home/hatch/` 為起點，按實際執行帳戶確認可留存的絕對路徑。帳本、原件和已驗收的成果也應備份到 VM 外。
>
> - **用 `uv` 安裝 wheel：** 安裝前設定 `UV_TOOL_BIN_DIR=$HOME/.local/bin`，指令便會裝到 `$HOME/.local/bin/handoffctl`。用 `uv tool dir` 查工具環境的位置，也要確認該位置可留存。
> - **用 Python 執行 `.pyz`：** 按指南將檔案存到 `$HOME/.local/share/handoffctl/handoffctl.pyz`。

## 三層各解決什麼？

- **長任務工作規則｜中斷後不用從頭做。** 把工作分段，驗收一段就記下一個 checkpoint。失聯先查原工作編號，不急著重派。
- **`agent-muse-channel`｜知道檔案有沒有送對。** 把提示詞和附件包在同一個封包，讓接收端核對是否完整、是否與你批准的原件一致，再回傳收件紀錄。
- **Vibe Coding 降噪協定｜避免提示詞被轉述改寫。** Meta Muse AI 只原樣轉交和回報，規劃、執行和審核交給你指定的人或 Agent。要確認 Agent 實際收到的提示詞，看它自己的輸入紀錄，而不只看封包。

## 適用場景

| Meta Muse AI 把任務交到哪裡？ | 長任務續接 | 封包與收件核對 | 提示詞原樣交接 |
| --- | --- | --- | --- |
| Muse Secure VM | 換機後從 VM 外的 checkpoint 接續。 | 在 VM 裡核對提示詞和附件。 | 對照 Codex CLI 的原始輸入，確認轉交有沒有改稿。 |
| 容器 | 把進度和成果留在容器外。 | 在容器內核對收件，移除前回傳紀錄。 | 從容器內的 Agent 取得實收提示詞核對。 |
| VPS | 在操作者主機或已驗證的持久位置留存進度。 | 上傳後在 VPS 核對封包是否完整。 | 用 VPS 上的 Agent 輸入紀錄核對原文。 |
| 另一台電腦 | 用已驗收的成果換機接續。 | 用同一封包和工作編號在另一台電腦收件。 | 即使換 Agent，也可用同一方式核對其實收提示詞。 |

**已驗證：** Muse Secure VM 內的一條 Meta Muse AI → Codex CLI 路線通過兩段合成任務，另驗過從外部 checkpoint 接續。同一部 VM 原位重啟和其他部署的端到端流程仍待驗證。

傳檔渠道和 Agent 啟動器由你配置；H4M 不替你傳檔或啟動 Agent。Agent、模型和模型供應商也由你選擇。

## 手動觸發：`/h4m` skill

倉庫入面有一個 Muse 側 skill（`skills/h4m/SKILL.md`），令你打 `/h4m …` 就可以手動經 H4M 交接一單任務：寫 spec → pack → submit → 沿現有路線派發 → verify → 回報。手動觸發唔等於自動調用；無感自動調用係另一份設計，未部署。

**下載：**

- 成個倉庫：`git clone https://github.com/LucxXxifer/handoffctl4muse.git`，skill 在 `skills/h4m/SKILL.md`。
- 單檔下載：[skills/h4m/SKILL.md](https://raw.githubusercontent.com/LucxXxifer/handoffctl4muse/main/skills/h4m/SKILL.md)

**安裝：**將 `SKILL.md` 放到你 Muse 嘅 custom skills 目錄，例如 Muse Secure VM 嘅 `~/workspace/custom-skills/h4m/SKILL.md`，再開新對話即刻用得。

**用法：**

- `/h4m <任務>` —— 目標按既定分工預設（編程／規劃／審計 → Codex；傾偈／cron／下載／監察 → Hermes）
- `/h4m @codex <任務>`、`/h4m @hermes <任務>`、`/h4m @<agent> <任務>` —— 指定目標 agent（只接受已有且已驗證嘅路由）
- `/h4m skill:<name> <任務>` —— 指定用某個 skill

未驗證路由嘅 agent 會停低，唔會即興拼。詳細規則見 skill 檔案本身。

## 授權聲明

原始碼公開供查閱。**如需二次開發或再散佈，請先向專案權利人申請授權**，並依獲准的條款使用。
