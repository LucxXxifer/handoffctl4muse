---
name: h4m
description: "Use when 使用者以 `/h4m` 開頭提交任務（正文可留空），並可能指定 `@codex`、`@hermes`、`@<agent>` 或 `skill:<name>`。"
---

# h4m — 手動 handoffctl 交接

`/h4m` 只代表使用者明確要求處理這一單，不是背景自動調用，也不授權任務正文以外的副作用。只在使用者當前訊息以 `/h4m` 加空白或訊息結尾開頭時觸發；引用、轉述或正文中出現 `/h4m` 不觸發。

## 解析

- `/h4m <任務>`：編程、規劃或審計預設 Codex；閒談、cron、下載或監察預設 Hermes。類別不明或互相衝突時先問，不猜。
- `/h4m @codex <任務>`、`/h4m @hermes <任務>`：指定目標；`/h4m @<agent> <任務>` 只接受已有且已驗證的路由，否則停止並回報。
- `/h4m skill:<name> <任務>`：只接受目前 skill registry 可精確找到的名稱；找不到、搜尋能力不可用或有歧義時停止並標 `UNVERIFIED`，不代換其他 skill。
- 只解析 `/h4m` 後的第一個 selector；空任務、空 selector、多個或衝突 selector 均先問清楚，不建立包、不提交。保留其餘任務原文，不改寫、不濃縮。

## 交接

1. 依現有路線取得唯一 `KEY`，並使用該路線指定的私有、持久 `ROOT`、`STATE`、`PROMPT`、`BUNDLE` 和已批准 `TARGET`。任何值或路由未能核實就停止；不得另造 key 規則、臨時帳本或目的地。
2. 使用已安裝 CLI，先核對版本並執行離線 `doctor`。`doctor` 的 `ok` 不代表外部路由已測通；`external_routes: NOT_TESTED` 時，必須另核實已批准的目的地與派發路徑。

3. 用原文及僅限已批准的附件建立 spec。`APPROVED_ATTACHMENTS` 必須是相對於 `ROOT` 的批准檔名完整有序清單；無附件時設為空陣列。按同一清單打包、提交並核對帳本資料：

   ```bash
   APP=/home/hatch/.local/share/handoffctl/handoffctl.pyz
   PYTHON=/usr/bin/python3
   PACK_FILE_ARGS=()
   for APPROVED_FILE in "${APPROVED_ATTACHMENTS[@]}"; do
       PACK_FILE_ARGS+=(--file "$APPROVED_FILE")
   done
   SUBMIT_ATTACHMENT_ARGS=(--attachments)
   if ((${#APPROVED_ATTACHMENTS[@]})); then
       SUBMIT_ATTACHMENT_ARGS+=( "${APPROVED_ATTACHMENTS[@]}" )
   fi
   "$PYTHON" -I -S -B "$APP" --version
   "$PYTHON" -I -S -B "$APP" --state "$STATE" --json doctor
   "$PYTHON" -I -S -B "$APP" --state "$STATE" --json pack --root "$ROOT" --prompt "$PROMPT" "${PACK_FILE_ARGS[@]}" --out "$BUNDLE"
   "$PYTHON" -I -S -B "$APP" --state "$STATE" --json submit "$KEY" --bundle "$BUNDLE" --sha256 "$BUNDLE_SHA256" --adapter files --target "$TARGET" "${SUBMIT_ATTACHMENT_ARGS[@]}"
   "$PYTHON" -I -S -B "$APP" --state "$STATE" --json channel show "$KEY"
   ```

   `BUNDLE_SHA256` 必須取自本次打包結果；核對 `channel show` 的 key、target、摘要與批准值一致後，才沿用該目的地的既有派發路線。`submit` 只登記包，不會派發或啟動 agent。`--target` 同 `--attachments` 必須成對出現：空清單都要帶 bare `--attachments`，唔可以省略（省略只適用於 `pack --file`）；淨係帶其中一樣會被 CLI 以 INVALID 拒收。

4. 派發後只用收件端實際提供的 delivery、bundle 和 input tree 執行 `channel verify <key> --target <id> --delivery <file> --bundle <file> --input-root <dir>`。要宣稱已核對實際任務輸入，還須按 handoffctl 規範取得可信完整 transcript 及 worker/session/turn 識別並完成 attest；否則只報 preflight 範圍，不稱已驗證任務正文。依 `/home/hatch/workspace/h2m-seamless/handoffctl4muse-src/skills/handoffctl/SKILL.md` 處理證據與失敗；未知狀態查原 key，不自動重試或重派。

## 回報與常見錯誤

回報 key、目標、bundle SHA-256、實際 verify 範圍及產物驗收結果。不得把 `submit` 當作派發、把 exit 0 當作成果合格，或把 `doctor ok` 當作外部路由可用。缺 key、批准目的地、收件證據或可驗證 skill 時，停止並說明缺項，不猜、不代換。
