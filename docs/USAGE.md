# handoffctl 操作指南

[專案介紹](../README.md) · [English guide](USAGE.en.md)

在 Muse Secure VM 安裝前，先看[持久路徑提醒](../README.md#muse-vm-安裝提醒)。

1. [安裝並離線試跑](#安裝)，確認兩端能以固定絕對路徑執行 CLI。
2. [接通首個 Agent](#接通-muse-和第一個-agent)，按原工作編號核對原文、附件、一次執行及產物。每[新增一個 Agent](#接入其他-agent)，再驗該條路線。
3. [讓 Meta Muse AI 在新話題沿用](#讓-muse-在新話題沿用)，寫入持久委派規則並查實際工具軌跡。要讓所有委派固定經過 CLI，部署端須提供唯一的受管入口。

`key` 是本機工作帳本的任務識別碼，可用 `first-agent-001` 這類值。憑證由工作端另行管理。每段新工作用新 key，查詢既有工作沿用其原 key。

| 模式 | 適用情境 | 可取得的證據 |
| --- | --- | --- |
| `files` | 將檔案交給人或外部 agent，由操作員選擇已批准的傳輸渠道 | 接收端提供的任務正文及附件是否逐 byte 一致。工作結果由操作員回報，產物另驗。 |
| `files` 加 `--target`／`--attachments` | 用 `agent-muse-channel` 固定收件端及附件順序 | 同單批准值、實收封包及完整目錄，以及可信觀察端匯出的一則 `user` 純文字。 |
| `probe` | 用附帶的固定合成工作檢查本機環境 | 本機子程序收到的正文、結果檔、受保護檔和執行次數。 |

VPS 和容器只需作工作端時，不用在當地建立第二份帳本；見[分離式部署與持久性](#持久性vm-重啟及重建)。`handoffctl` 不負責遠端連線、安裝 Agent 或自動派工。部署者提供獲准的渠道與 launcher，再以[首單流程](#接通-muse-和第一個-agent)驗每條新路線；`doctor` 通過不等於該路線已接通。

## 安裝

在操作者主機和需要執行 `channel receive` 的工作端，各自準備 Python 3.11+。目前 [v0.1.0rc19 預發版](https://github.com/LucxXxifer/handoffctl4muse/releases/tag/v0.1.0rc19) 提供 `.pyz`、wheel 與 `SHA256SUMS` 附件。線上 `SHA256SUMS` 只列 `.pyz` 與 wheel。原始碼 ZIP 由維護者本機建置產生，不列於線上 `SHA256SUMS`。下載後先核對所列摘要；如需原始碼 ZIP，可按本指南的維護者步驟在私人目錄建立本機封裝。

在 Muse Secure VM 首次安裝前，以實際執行帳戶確認命令入口、工具環境和 Python 的絕對路徑及留存能力。選定可留存的位置，並在日後升級時沿用。

### 用 `uv` 安裝已另行取得並核對的 wheel

如需指定工具環境和命令入口，在安裝前設定 `UV_TOOL_DIR` 和 `UV_TOOL_BIN_DIR`。用 `uv tool dir` 和 `uv tool dir --bin` 核對兩處路徑。

```sh
uv tool install "${WHEEL:?Set the absolute path to the independently obtained and verified wheel}"
APP="$(uv tool dir --bin)/handoffctl"
run_handoffctl() { "${APP:?Set the absolute path to handoffctl}" "$@"; }
run_handoffctl --version
run_handoffctl --json doctor
```

只有在你已從可信渠道下載並校驗 wheel 後，才設定 `WHEEL` 為該檔案的絕對路徑。記下 `APP` 的絕對路徑。後續範例使用上面的 `run_handoffctl` 函式。

### 用 Python 執行 `.pyz`

從預發版附件取得 `.pyz` 並核對其摘要後，設定 `SOURCE_APP` 為該檔案的絕對路徑，再用 `python3 -I -S -B "$SOURCE_APP" --version` 試跑。要安裝到固定位置，在私人目錄設定 `APP_SHA256` 為從獨立可信來源取得的摘要，再執行以下命令。確認安裝路徑及各層目錄由執行帳戶或可信管理者控制。

```sh
(
  set -eu
  umask 077
  PYTHON=$(command -v "${PYTHON:-python3}")
  case "$PYTHON" in /*) ;; *) exit 2 ;; esac
  "$PYTHON" -I -S -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'
  HOME_DIR=$(cd "$HOME" && pwd -P)
  : "${SOURCE_APP:?Set the absolute path to the approved .pyz}"
  INSTALL_DIR="$HOME_DIR/.local/share/handoffctl"
  APP="$INSTALL_DIR/handoffctl.pyz"
  sha256() {
    "$PYTHON" -I -S -B -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "sha256").hexdigest())' < "$1"
  }
  test "$(sha256 "$SOURCE_APP")" = "${APP_SHA256:?Set the independently approved application SHA-256}"
  mkdir -p "$INSTALL_DIR"
  test ! -e "$APP"
  test ! -L "$APP"
  STAGED_APP=$(mktemp "$INSTALL_DIR/.handoffctl.XXXXXXXX")
  trap 'rm -f "$STAGED_APP"' 0
  install -m 700 "$SOURCE_APP" "$STAGED_APP"
  test "$(sha256 "$STAGED_APP")" = "$APP_SHA256"
  "$PYTHON" -I -S -B "$STAGED_APP" --version
  "$PYTHON" -I -S -B "$STAGED_APP" --json doctor
  "$PYTHON" -I -S -B -c 'import os,sys; os.link(sys.argv[1], sys.argv[2], follow_symlinks=False)' "$STAGED_APP" "$APP"
  printf 'PYTHON=%s\nAPP=%s\n' "$PYTHON" "$APP"
)
```

記下印出的兩個絕對路徑。在執行範例的 shell 設定 `APP` 和 `PYTHON`，再定義以下函式。

```sh
run_handoffctl() { "${PYTHON:?Set the absolute path to Python}" -I -S -B "${APP:?Set the absolute path to the .pyz}" "$@"; }
```

上面的複製指令用於首次安裝，遇上已有檔案會停止。升級前，先核對新版和原帳本的相容性並等工作停止。升級 `.pyz` 時，在同一目錄備妥已校驗的新版，再原子替換固定 `APP`。若直譯器路徑改變，一併更新受管啟動器設定。兩種安裝方式升級後都應跑 `--version`、`doctor` 和既有工作的唯讀 `status`。`doctor` 的 `ok=true` 表示本機入口可用。Agent 路由和儲存留存各自驗證。

## 在本機試跑

先按安裝方式定義 `run_handoffctl`。從已核對的原始碼根目錄執行下列範例，以取得 `examples/pilot` 的合成資料。CLI 使用預建包，原始碼只用於讀取範例檔。此步可離線執行，後面的本機範例沿用同一個 shell 的變數及 `hc` 函式。

```sh
REPO=$(pwd -P)
RUN=$(cd "$(mktemp -d)" && pwd -P)
PYTHON=$(command -v "${PYTHON:-python3}")
hc() { run_handoffctl --state "$RUN/state" --json "$@"; }
hc pack --root "$REPO/examples/pilot" --prompt job/spec.md \
  --file job/settings.csv --file job/protected.txt --out "$RUN/bundle.json" > "$RUN/pack.json" &&
PIN=$("$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["bundle_sha256"])' < "$RUN/pack.json")
```

只想從已核對的原始碼試跑時，可將 `hc()` 定義換成 `hc() { PYTHONPATH="$REPO/src" "$PYTHON" -B -m handoffctl --state "$RUN/state" --json "$@"; }`。

`--state` 是**目錄**。全域選項 `--state`、`--json` 放在子命令之前。除 `copy-original` 和 `channel receive` 外，省略 `--state` 會使用 `HANDOFFCTL_STATE`，預設為 `~/.local/state/handoffctl`。正式任務請挑選有獨立持久性證據的私人目錄，限同一作業系統帳戶使用。位於 `$HOME` 之內本身不代表能跨 Muse Secure VM 重建保存。上面的臨時目錄只用於示例。

`submit` 先同步原始包，再依序同步 `bundles/`、`--state`、以及 `--state` 的直接父目錄，才寫帳本。若同 SHA-256 的快取已存在，會逐 byte 核對並同步剛讀過的同一檔案，不覆寫。上述任一步同步失敗就不新增本次資料列，既有單或已可見的私有快取可能仍在。CLI 仍可建立缺少的目錄；若要依賴這些同步步驟，請事先備妥 `--state` 的直接父目錄及其祖先，確保它們已持久保存，且操作期間路徑和掛載保持不變。CLI 不會為既有祖先逐層補做同步。

所有帳本寫入（包括 `observe`）要求實際寫入交易使用 SQLite `journal_mode=delete` 和 `synchronous=EXTRA`；無法確認就回 `STORE_ERROR`（退出 `74`）。不會轉換日誌模式或遷移帳本；唯讀 `status` 不套用寫入條件。不要用較舊的候選版混寫同一帳本。成功表示本機的同步呼叫與 SQLite 交易已回報成功，不代表底層儲存裝置或 SQLite VFS 能跨斷電或環境重建保存。

示例在同一部機器讀取打包結果的 SHA-256。跨機交付時，接收方應先從**獨立可信渠道**取得批准的完整 SHA-256，再核對收到的包。摘要驗證檔案內容，發送者身分和授權仍靠該渠道確認。回條適用於操作員和工作端如實提供輸入紀錄的環境，驗收人可循執行識別追溯原件。包內含可還原的原文，傳輸保密由所選渠道提供。

### 固定本機工作 `probe`

```sh
hc submit demo-probe --adapter probe --bundle "$RUN/bundle.json" --sha256 "$PIN" &&
hc run-probe demo-probe --observe-after 0 --timeout 5 &&
hc verify-probe demo-probe &&
hc run-probe demo-probe
```

首次成功會回傳 `SUCCEEDED` 及 `evidence.task_outputs=PASS`。最後一次讀回已記錄結果，應見 `new_delivery=false`、`claim_count=1`。示例的 `result.txt` 應是 `retry=17` 加一個 LF，`effects.log` 應只有一行 `applied`。此流程可在不連網的環境執行。

`probe` 需要 macOS 或 Linux 上的標準 `/bin/ps`，並能讀到完整的工作程序群組。CLI 獨自等待固定子程序，核實同群組的程序已停止後才記錄結果。若任何一次監察曾看到同群組助手存活，或送出停止訊號前仍看到活程序，訊號送出失敗便保留 `UNRESOLVED`，即使後續清單看不到該程序。另開群組或工作階段的程序超出這項清理範圍。這項機制只用於可信的固定合成工作。

`--timeout` 從啟動子程序前開始計時，以監察程序實際觀察到的狀態為準。若在期限到達後仍觀察到程序存活，會取消工作，待清理核實後回 `124`。若首次確認退出時已到期限，或無法核實群組清理，回 `UNRESOLVED`（退出 `3`）。掃描、進度寫入及清理可能令命令在期限後才回覆。執行中的觀察會即時寫入原帳本，供另一個程序查單。若 SQLite 鎖忙，這次寫入會立即失敗，CLI 會清理工作並回報 `STORE_ERROR`（退出 `74`）。遇到這兩種錯誤，請保留 `CLAIMED/1` 的原單並用原 key 查單。

### 人工交接 `files`

```sh
hc submit demo-files --adapter files --bundle "$RUN/bundle.json" --sha256 "$PIN"
hc checkout demo-files --out "$RUN/delivery"
hc status demo-files
```

新 `QUEUED` 單的 `checkout` 先在 `state` 內建立本次專用的私有暫存樹，寫入、同步並實讀核對全部檔案。成功領取後，先同步 `state` 目錄，才寫交付路徑提示並一次發布完整目錄。`state` 與 `--out` 的現有父目錄須由同一操作帳戶持有、模式為 `0700` 或 `02700`、沒有連結或可被其他帳戶換位的祖先，且位於同一本機可寫掛載。只支援具備原生目錄 no-replace rename 的 macOS APFS 或 Linux ext4、XFS、tmpfs；tmpfs 不提供重啟持久性。`--out` 須在 `state` 之外且完全不存在，空目錄也不接受。兩處都不得是收件匣或受監看自動取件的位置。

領取前的暫存 I/O 失敗不建立正式目錄、不取 claim。若領取成功後同步 `state` 失敗，回 `IO_ERROR`（退出 `74`），保留該次私有暫存，不寫路徑提示、不發布目錄。這不是 SQLite 與檔案系統的原子交易：commit 回錯不等於回滾，發布後也可能無法確認同步或讀回。遇 `checkout delivery unconfirmed` 或中止，先用原 key `status --local`；`.destination` 是可能在發布前寫入的路徑提示，不是出貨或收件證據。保留現有暫存與正式目錄，不覆寫、不重派、不用 `finish` 補作收件。只在 `checkout` 成功且 `new_delivery=true` 時，才確認本機新交付目錄已讀回完整原件；仍須由操作員循批准的渠道把原件交給工作端。若中間一層產生了另一份 brief，請先索取該版本，在執行前用 `hc compare` 對照原稿。差異需交由使用者核准。

收件時準備 `RECEIVED_ROOT`（**工作端實際取得**、包含 `job/` 的目錄）、`WORKER_EXPORT`（從該次工作端輸入紀錄匯出的**原始任務正文**）、`WORKER_ID`（對應的執行識別）。若只能取得畫面或摘要，保留 `UNKNOWN`，停在查單階段。發件端的原稿、`checkout` 的發送副本或重新排版的畫面文字都不能代替工作端匯出。

```sh
hc compare "$REPO/examples/pilot/job/spec.md" "${WORKER_EXPORT:?Export the prompt actually received by the worker}" &&
hc receipt demo-files --bundle "$RUN/bundle.json" --sha256 "$PIN" \
  --root "${RECEIVED_ROOT:?Set the received input directory}" --received-prompt "$WORKER_EXPORT" \
  --worker-id "${WORKER_ID:?Set the matching worker ID}" --out "$RUN/receipt.json" &&
hc finish demo-files --receipt "$RUN/receipt.json" \
  --exit-code "${WORKER_EXIT_CODE:?Set the observed exit code}"
```

每一步成功才進下一步。`finish` 記錄 `outcome_source=OPERATOR_REPORTED`，即使狀態為 `SUCCEEDED`，`task_outputs` 仍是 `NOT_TESTED`。請另驗實際交付的檔案、執行次數及受保護檔。跨機時可在收件機執行 `receipt`，將回條傳回保管原帳本的一端結案。

<a id="核准路由-agent-muse-channel"></a>
<a id="接通-muse-和第一個-agent"></a>

## 接通 Meta Muse AI 和第一個 Agent

先用分離式部署試一張合成單。操作者在工作環境外保存唯一的 `STATE`、批准原件及回件。Meta Muse AI 經使用者批准的檔案渠道原樣轉送封包，在能呼叫指定 Agent 的環境透過已配置的 launcher 工作。`TARGET` 是路由識別碼，由部署者設定對應的 launcher。操作者與工作端可共用同一主機，亦可分開主機並沿用同一交收方式。

首次接線時，按[執行前核對清單](ACCEPTANCE.md#同一執行前核對清單)查 Agent binary、工作目錄讀寫、批准的執行設定、超時清理及回件位置。用相同 launcher 和認證設定的近期成功紀錄確認模型可用。若缺少紀錄，跑一個無工具的最小測試回合，只記結果和可觀察的路由。遇到認證失敗、配額不足或模型不可用，先循該 Agent 的工具排查再派首單。

工作端沿用使用者的登入及模型配置。本單明示的模型或推理強度優先，其次取適用的既有約定，其餘沿用 Agent 的預設。若需覆寫執行端預設，把使用者核准的值交給 launcher 另行設定並保存實際路由，正文照原樣傳送。`delivery.json` 固定工作編號、接收端、封包和有序附件，模型與推理強度由執行設定另行核對。

### 1. 操作者準備並批准合成單

在操作者主機設定 `OPERATOR_ROOT` 為已驗證的私有持久目錄絕對路徑（`0700` 或 `02700`）。原帳本與本機交付目錄要在同一受支援的持久掛載，例如本機 APFS、ext4 或 XFS。按安裝方式設定 `APP` 及 `run_handoffctl`，並準備 Python 3.11+。設定 `REPO` 為已核對的原始碼根目錄、`KEY` 為一個全新工作編號（如 `first-agent-001`）、`TARGET` 為已配置的接收端（如 `codex-cli`）。已有原帳本時先設定並沿用本路線唯一的 `STATE`。操作者的各區塊在同一 shell 執行，每步成功後才進下一步。

```sh
sender() { run_handoffctl --state "$STATE" --json "$@"; }
sha256() {
  "$PYTHON" -I -S -B -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "sha256").hexdigest())' < "$1"
}

: "${OPERATOR_ROOT:?Set the persistent operator directory}" "${REPO:?Set the verified source directory}" \
  "${APP:?Set the installed application path}" "${KEY:?Set a new job key}" "${TARGET:?Set the approved receiver}" &&
umask 077 &&
PYTHON=$(command -v "${PYTHON:-python3}") &&
STATE=${STATE:-"$OPERATOR_ROOT/state"} &&
SEND_RUN=$(mktemp -d "$OPERATOR_ROOT/handoff.XXXXXXXX") &&
TASK_ROOT="$SEND_RUN/task" &&
mkdir -p "$TASK_ROOT/job" &&
cp "$REPO/examples/pilot/job/settings.csv" "$REPO/examples/pilot/job/protected.txt" "$TASK_ROOT/job/" &&
cat > "$TASK_ROOT/job/spec.md" <<'PROMPT'
Read the retry value from input/job/settings.csv and read input/job/protected.txt.
Create out/. Write retry= followed by the value and one LF to out/result.txt.
Write the lowercase hexadecimal SHA-256 of protected.txt followed by one LF to out/protected.sha256.
Leave input/ unchanged. Do not modify any other files or make any additional network tool calls.
PROMPT
```

```sh
sender pack --root "$TASK_ROOT" --prompt job/spec.md \
  --file job/settings.csv --file job/protected.txt --out "$SEND_RUN/bundle.json" > "$SEND_RUN/pack.json" &&
BUNDLE_SHA256=$("$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["bundle_sha256"])' < "$SEND_RUN/pack.json") &&
sender submit "$KEY" --adapter files --bundle "$SEND_RUN/bundle.json" --sha256 "$BUNDLE_SHA256" \
  --target "$TARGET" --attachments job/settings.csv job/protected.txt &&
sender channel show "$KEY" > "$SEND_RUN/delivery.json" &&
sha256 "$SEND_RUN/delivery.json"
```

操作者在 Meta Muse AI 與工作端之外核對並批准原稿、有序附件、`KEY`、`TARGET`、原包摘要和 `delivery.json` 完整摘要（包含結尾 LF）。將這份批准摘要設定為 `APPROVED_ENVELOPE_SHA256`。保持已批准的原件不變，再在原帳本領取一次。`claim_count` 是帳本領取次數。

```sh
(
  set -euC
  test "$(sha256 "$SEND_RUN/delivery.json")" = "${APPROVED_ENVELOPE_SHA256:?Set the independently approved envelope SHA-256}"
  sender channel checkout "$KEY" --target "$TARGET" --delivery "$SEND_RUN/delivery.json" \
    --bundle "$SEND_RUN/bundle.json" --out "$SEND_RUN/operator-delivery" > "$SEND_RUN/claim.json"
  "$PYTHON" -c 'import json,sys; claim=json.load(sys.stdin); sys.exit(not (claim.get("state") == "CLAIMED" and claim.get("new_delivery") is True and claim.get("claim_count") == 1))' < "$SEND_RUN/claim.json"
)
```

領取確認後，將原始 `bundle.json` 和 `delivery.json` 當檔案經 Meta Muse AI 或所選渠道交付。批准的 `KEY`、接收端、原包及 envelope 摘要經另一條獨立可信途徑交到工作端。JSON 要保留原始 bytes。若已有同 key 或領取結果不明，按[回覆遺失時](#回覆遺失時)查原單。

只有 prompt 時明示 `--attachments` 且不帶名稱。`channel show` 直接讀原帳本，輸出 `key`、`target`、`bundle_sha256` 和 `attachments`。v1 bundle 內的名稱是集合，反轉 `pack --file` 順序會得到相同 bytes。新 routed 工作仍用 `submit --adapter files`，帳本 manifest 的 `adapter` 為 `channel-files`，SQLite schema 與未加路由的舊工作格式保持相容。

<a id="離線收件不需要原帳本"></a>

### 2. 工作端離線收件

操作者對 `channel show` 的**完整原始 stdout** 計算 SHA-256（包含結尾換行），由獨立可信渠道交付批准的 `KEY`、`RECEIVER_ID` 和 `ENVELOPE_SHA256`。接收端另取實收的原始 JSON 和原包，不重排 JSON，也不從收到的檔案重算批准值。若 pin 與檔案只經同一聊天傳遞，收件結果只證明它們相符，不證明來源或授權。

在工作端另開 shell。按該端的安裝方式定義 `run_handoffctl` 並準備 Python 3.11+。按獨立批准值設定 `KEY`、`ENVELOPE_SHA256`、`BUNDLE_SHA256`，另從工作端預先配置取得 `RECEIVER_ID`。設定 `RECEIVED_DELIVERY` 和 `RECEIVED_BUNDLE` 為實收兩檔的原件路徑。`RECEIVER_RUN` 須是完全不存在的絕對路徑，直接父目錄須由目前使用者持有且模式為 `0700` 或 `02700`。使用受控的本機路徑，父目錄及祖先不得經連結或由別人換位。將 `RECEIVE_LOG` 指向 `RECEIVER_RUN` 之外的一個新檔案。收件使用私有、無自動取件的目錄。

```sh
(
  set -eu
  set -C
  umask 077
  PYTHON=$(command -v "${PYTHON:-python3}")
  : "${BUNDLE_SHA256:?Set the approved bundle SHA-256}"
  run_handoffctl --json channel receive "${KEY:?Set the approved job key}" \
    --target "${RECEIVER_ID:?Set the configured receiver ID}" \
    --expected-envelope-sha256 "${ENVELOPE_SHA256:?Set the independently obtained envelope SHA-256}" \
    --delivery "${RECEIVED_DELIVERY:?Set the path to the received delivery.json}" \
    --bundle "${RECEIVED_BUNDLE:?Set the path to the received bundle.json}" \
    --run "${RECEIVER_RUN:?Set a new run directory}" > "${RECEIVE_LOG:?Set the receive receipt path}"
  "$PYTHON" -I -S -B - "$KEY" "$RECEIVER_ID" "$ENVELOPE_SHA256" \
    "$BUNDLE_SHA256" "$RECEIVE_LOG" <<'PY'
import json, sys

key, target, envelope_sha, bundle_sha, log = sys.argv[1:]
with open(log, encoding="utf-8") as stream:
    receipt = json.load(stream)
expected = {
    "status": "INPUT_PREPARED",
    "scope": "RECEIVER_INPUT_TREE_ONLY",
    "key": key,
    "target": target,
    "envelope_sha256": envelope_sha,
    "bundle_sha256": bundle_sha,
    "attachments": ["job/settings.csv", "job/protected.txt"],
}
if any(receipt.get(field) != value for field, value in expected.items()):
    sys.exit("Receive evidence does not match the approved synthetic job. Look up the original job.")
PY
)
```

命令不讀 `--state`、`HANDOFFCTL_STATE`、原帳本或 `CODEX_HOME`，不取 claim、不派工、不用認證、不連網，也不啟動 worker。先核對原始 envelope 的摘要、欄位、key 與 target，再核對原包與完整有序附件清單。正文須為非空白、無 BOM 的嚴格 UTF-8；CRLF、Unicode 和尾端空白逐 byte 保留。成功只建立新的 `run/input/`，stdout 回 `status=INPUT_PREPARED`、`scope=RECEIVER_INPUT_TREE_ONLY`、`key`、`target`、`envelope_sha256`、`bundle_sha256`、有序 `attachments`、`files`（含正文的檔案數）、`prompt`、`prompt_bytes` 和 `prompt_sha256`。附件順序來自核准的 envelope，不是目錄順序。這份 JSON 不是 v1 執行端回條，不證明原生輸入、實際執行或持久性，不能交給 `channel finish` 或 checkpoint 當作執行證據。

錯件先拒絕，不建立 run。已有目的地（含空目錄或連結）不覆寫；兩個命令競爭同一目的地時，至多一個成功。遇到 `INTERRUPTED`（退出 `130`）、`IO_ERROR`（退出 `74`）或回覆遺失，收件未確認。若原 run 已存在，保留不動；即使輸入樹看似完整，也不要使用。不在原地重試，也不另建 run 重收或重送。把原 key 交給操作者，請其從原帳本核對同一單，並查驗原件與目錄現況；收件端不用建立帳本。

### 3. 由已核准的 launcher 啟動 Agent

launcher 先核對退出碼和 `INPUT_PREPARED / RECEIVER_INPUT_TREE_ONLY`，確認回條的 `key`、`target`、envelope 及 bundle 摘要、有序附件均對應本單，再啟動一次。部署者為每個 `target` 固定 Agent 入口及工作目錄，依同一 `key` 限制重複啟動，並記錄實際啟動次數、工作識別、期限、退出及清理結果。Agent 原樣取得 `input/job/spec.md`，從同一工作目錄讀取 `input/` 附件，將產物另寫到 `out/`。provider 請求使用工作端已授權的路線；合成單原文的工具操作限制與實際執行能力分別記錄。

例如 Codex CLI 的 launcher 可在其已核准的執行設定與監督程序內，使用這段 stdin 呼叫。`CODEX_BIN` 是部署者核准的 Codex CLI 絕對路徑。期限、清理及原生收件紀錄由 launcher 處理。下列 stdout 事件檔供觀察執行，實際收到的正文仍須從同次原生紀錄匯出。

```sh
(
  set -C
  umask 077
  cd "${RECEIVER_RUN:?Set the verified run directory}" &&
    "${CODEX_BIN:?Set the approved Codex CLI path}" exec --skip-git-repo-check --json - \
      < input/job/spec.md > worker-events.jsonl 2> worker-stderr.txt
)
```

<a id="原帳本上的領取核對及結案"></a>

### 4. 操作者核對工作端實收及產物

回到操作者原本的 shell。`RECEIVED_DELIVERY`、`RECEIVED_BUNDLE`、`RECEIVED_ROOT` 指向由工作端回取的原始 envelope、bundle 及 `run/input/` 副本，`RETURNED_OUT` 指向另存的 `out/` 副本。保留收件回條及原生紀錄，比對實際執行次數、同單輸入及讀取附件的工具紀錄。以操作者保管的原件獨立驗算兩件產物。

```sh
sender channel verify "$KEY" --target "$TARGET" --delivery "$RECEIVED_DELIVERY" \
  --bundle "$RECEIVED_BUNDLE" --input-root "$RECEIVED_ROOT" &&
PROTECTED_SHA256=$(sha256 "$TASK_ROOT/job/protected.txt") &&
printf 'retry=17\n' | cmp - "$RETURNED_OUT/result.txt" &&
printf '%s\n' "$PROTECTED_SHA256" | cmp - "$RETURNED_OUT/protected.sha256"
```

`channel checkout` 先核對端點、交付清單和整包摘要，才可用同機發布程序領取。其 `--out` 是本機發布目錄。若工作端另有實際輸入目錄，`--input-root` 必須指向觀察端實際讀回的那一份。目錄內只能有批准的 prompt、附件及其必要子目錄。工作產物及證據檔另置，核對期間保持來源靜止。`channel verify` 預設回 `PREFLIGHT_VERIFIED / RECEIVED_FILES_ONLY`。`attachment_order_scope=RECEIVED_DELIVERY_ENVELOPE` 僅核對實際收到的 JSON 清單順序。目錄檔案沒有交付順序，native message attachments 另行判定。

核對任務輸入時，可信觀察端先在私有位置保存實際 worker／session／turn 的完整原生紀錄（raw），逐則保留訊息、區塊、原生 metadata 與附件清單。`--transcript` 指向觀察端按下列格式匯出的完整任務輸入。`--worker-id`、`--session-id` 和 `--turn-id` 由同一可信觀察取得，與匯出欄位獨立核對。這些 ID 使用 `key` 相同的 ASCII 格式。

Codex CLI `0.169.0` 的原生紀錄可同時在 `role=user` 下出現宿主注入的 `environments.environment_context` 與使用者的 `user.text`。在同一 worker／session／turn，以原生 metadata 的 `content_item_kinds` 與各區塊的 `provenance` 核對來源，再用該 turn 唯一的 typed `UserMessage` 逐 byte 核對 `user.text`，確認只有一則使用者任務。已驗證為宿主注入的區塊及其來源證據另行留存，任務匯出只納入已驗證的任務內容。不得只按 `role`、文字內容或 XML 外觀猜測來源並移除區塊。來源無法完整歸屬時記 `UNKNOWN`、暫停 attest 和結案，按原 key 查回。只在新 session 的完整任務輸入均可查證時填 `complete:true`。

```json
{
  "version": 1,
  "complete": true,
  "key": "first-agent-001",
  "target": "codex-cli",
  "bundle_sha256": "<verified full SHA-256>",
  "worker_id": "worker-01",
  "session_id": "session-01",
  "turns": [{"turn_id": "turn-01", "messages": [
    {"role": "user", "attachments": [], "content": [{"type": "text", "text": "Original prompt\r\n"}]}
  ]}]
}
```

任務匯出限一個 turn、一則已歸屬的純文字使用者任務、一個文字區塊及零件 native message attachment。工作空間附件仍核對實體檔案。正文只接受嚴格 UTF-8，CRLF、Unicode 組合字與空白均按原 bytes。CLI 缺證或讀不到回 `UNKNOWN`，明確差異回 `MISMATCH`，錯單或錯目的地回 `CONFLICT`，三者皆退出 `3`。已知非文字區塊回 `MISMATCH`，`text` 區塊缺正文回 `UNKNOWN`。先以原 key 查單，避免重派。實際來源、launcher、執行狀態與成品須用獨立現場紀錄核對。

將可信觀察端的 `WORKER_EXPORT`、`WORKER_ID`、`SESSION_ID`、`TURN_ID` 和實際觀察所得的 `WORKER_EXIT_CODE` 設成同一回合的值。遇到已知非零退出，可憑完整實收證據記錄實際失敗，之後用 `status` 查回。若退出或同回合原生輸入無法確認，保留原單查回。

```sh
(
  set -- "$KEY" --target "$TARGET" --delivery "$RECEIVED_DELIVERY" \
    --bundle "$RECEIVED_BUNDLE" --input-root "$RECEIVED_ROOT" --transcript "$WORKER_EXPORT" \
    --worker-id "$WORKER_ID" --session-id "$SESSION_ID" --turn-id "$TURN_ID"
  sender channel verify "$@" --stage attest --receipt-out "$SEND_RUN/routed-receipt.json" \
    --prompt-out "$SEND_RUN/routed-prompt.bin" &&
  sender channel finish "$@" --receipt "$SEND_RUN/routed-receipt.json" --exit-code "$WORKER_EXIT_CODE" &&
  sender status "$KEY"
)
```

`INPUT_ATTESTED / PROVIDED_INPUT_EXPORT` 說明提供的匯出與核准輸入一致。輸入匯出是觀察端提供的證據，CLI 無法自行確認其原生來源。`--receipt-out` 與 `--prompt-out` 分別寫入 v1 回條與實際匯出的正文 bytes。兩者都須為輸入樹外的新檔，各自原子發布。只用同一次成功 attest 的回條結案，保存該次 stdout、回條、匯出、正文，以及對應的 `receipt_sha256`、`transcript_sha256` 與原生 IDs。任一步非零就保留原單和已寫檔，查明原因，不自動重取證或重派。`channel finish` 再核對實收、同單匯出與 v1 回條；單獨的 v1 回條不綁 session／turn 或 transcript 摘要。結案仍是 `outcome_source=OPERATOR_REPORTED` 和 `task_outputs=NOT_TESTED`。舊 `checkout` 和 `finish` 只用於未加路由的工作。

首單通過須有 `INPUT_ATTESTED`、原帳本 `SUCCEEDED`／退出 `0`／`claim_count=1`、實際一次啟動，以及原生工具紀錄與獨立驗算的產物。`channel checkout` 在 `btrfs` 回 `UNSUPPORTED`（退出 `69`）且未取 claim。遇到這種配置，可在工作環境外的受支援持久掛載領取，再由工作端用 `channel receive` 備料。

## 接入其他 Agent

每新增一個 Agent，先為它指定新的 `TARGET`（例如 `opencode`），在部署端設定該目標對應的 launcher，並在工作端把同一識別碼設為 `RECEIVER_ID`。launcher 對應表由部署端維護，包含固定程式或 API 入口、工作目錄、讀取原文的方法、原生紀錄來源和回件位置。沿用已驗的檔案渠道與封包、收件、結案命令。Agent 的登入和模型配置由工作端自行設定。

| 工作端 | 接線方式及證據 |
| --- | --- |
| Codex CLI | 用固定 binary 的 `exec … -` 從 stdin 讀入原件。在相同工作目錄讀附件，保留同次原生輸入、工具結果及退出紀錄。RC19 已在一條 Meta Muse AI → Codex CLI 路線取得現場證據。 |
| OpenCode | 核對所裝版本的 `opencode acp --help`。用相容的 ACP client 啟動 `opencode acp`，以 `session/new` 把 `cwd` 設為本單 `RECEIVER_RUN`，再將 `input/job/spec.md` 解碼為嚴格 UTF-8，透過 `session/prompt` 作為一個文字區塊提交，保留行尾及空白。觀察端核對該版本可提供的完整原生輸入、session、turn、工具和完成狀態。這條路線仍待整鏈驗證。 |
| 其他 Agent | 選用能接收原樣純文字、讀取工作區附件、取得實際輸入和執行紀錄的介面。先核對 UTF-8、行尾、前後空白及附件，再查原文與實際工具操作。 |

每條新路線用新 key 跑一次首單，再另開 Meta Muse AI 新話題複驗。只取得實體輸入檔時，可以核對檔案交接；缺少完整的工作端原生輸入時，原樣傳令仍記 `UNKNOWN`，先按原 key 查回。現場已驗的 Codex 路線以當時的候選、工作端和權限為限。其他 Agent 或工作端配置各自取證。

### 首單卡住時

| 看到的結果 | 從哪裏查 |
| --- | --- |
| `doctor` 通過，Meta Muse AI 無工具活動 | 確認新話題載入規則，並檢查實際執行帳戶能否讀取操作說明、呼叫固定 CLI 和核准的 launcher。 |
| `channel receive` 拒絕 | 核對獨立批准的 key、target、兩個摘要、實收原件、完整有序附件及私有收件路徑。 |
| `INPUT_PREPARED` 後沒有執行紀錄 | 用原 key 查 launcher 的啟動、認證或配額結果。若啟動狀態不明，保留原單查回。 |
| 退出為 `0`，結果或原生輸入有缺件 | 由觀察端補查同次工具紀錄及產物，待證據齊全再驗收。 |

<a id="讓-muse-在新話題沿用"></a>

## 讓 Meta Muse AI 在新話題沿用

1. 保留來源包的目錄結構，讓 Meta Muse AI 從固定路徑讀取[隨包操作說明](../skills/handoffctl/SKILL.md)和本指南。操作說明以 `.pyz` 為例，使用 wheel 時依本指南改用固定命令入口。在新話題確實會載入的持久指令入口（例如已核實的 `MEMORY.md`）記錄操作說明、CLI 的絕對路徑（wheel 的命令入口，或 `.pyz` 及其 Python）、各 `TARGET` 對應的啟動器、收件位置及如何向操作者查原單。若希望 Meta Muse AI 自動委派某類工作，同時寫明適用範圍及使用者批准的預設目標。用實際執行帳戶確認可讀說明、可呼叫入口。工作環境外保存這些路徑及不含憑證的規則，供換機後恢復。多 Agent 協作的角色和檔案契約另見[通用工作流](MULTI_AGENT_WORKFLOW.md)，外部 sidecar 不會新增 `handoffctl` 子命令。
2. 在全新 Meta Muse AI 話題用新工作編號發同類合成單。只說「Please hand this approved job to `codex-cli`.」，按已設定的渠道提供原包及批准值，讓話題自行載入規則。若配置了預設委派，在另一個新話題用符合規則的日常指令再交一張新單，省略目標名稱，核對實際走向是否符合預設。逐單查看工具軌跡，確認調用固定的 `handoffctl` 入口、原文及附件核對成功、對應 launcher 只啟動一次，並收到同一 key 的原生輸入、退出紀錄及可驗算產物。
3. 更新 CLI、launcher、Agent、權限或執行環境後，重跑受影響的合成路線。環境變動後先讀回固定入口及操作規則，再用原 `STATE`／`KEY` 唯讀查單並核對備份。若回覆遺失，沿用原 key 查單。

可在 Meta Muse AI 的持久指令入口使用這段規則，並附上該部署的路徑及 target 對應：

> When I explicitly request delegation, or a job matches a default delegation rule I have approved, use the configured `handoffctl` entry point. Use only the approved key, target, original bundle, envelope, and independently approved digests for this job. Preserve the prompt and attachments unchanged. Launch the target at most once through its configured launcher. Forward and report the original receipt, execution, and output evidence only. Leave planning, implementation, and review to the designated people or agents. Use the model and reasoning effort explicitly specified for this job, then any applicable standing agreement, and otherwise the worker's defaults. If the state is unclear, look up the same key and report `UNKNOWN`.

路線通過後，日常委派以新 `KEY` 封裝該單的真實原件，沿用唯一帳本及已驗的 `TARGET`。這版的工作由操作者批准、領取及結案，Meta Muse AI 負責原樣交付、調用及回報。若要把操作員步驟自動化，由部署者另接受管入口，沿用既有批准和查原單的流程。

**要強制經 CLI，就把委派限制在唯一受管入口。** 部署須限制可直連 Agent 的工具及任意 shell，並在 Meta Muse AI 無法修改的入口設定中固定允許的 target。入口查核可信的帳本領取證據及已批准摘要，按原帳本身分和 key 保存可跨工作端重建查回的啟動紀錄。查不到原紀錄時保持原單待查。驗收時用未核准的 target、錯誤摘要、重送已啟動的 key 及嘗試直連四種情況，確認各自觸發零次新 Agent 啟動。`MEMORY.md` 和 skill 是操作規則。若 Meta Muse AI 仍可用旁路，按每張單的實際工具軌跡核對。

RC19 的現場紀錄涵蓋一條 Meta Muse AI → Codex CLI 路線的兩段交接及 checkpoint `PASS/2`，並驗證 Muse Secure VM 外備份的還原。新話題預設委派、限制旁路、同一 Muse Secure VM 原位重啟及第二種真實 Agent 仍各待驗證。

<a id="持久性vm-重啟及重建"></a>

## 持久性、Muse Secure VM 重啟及重建

先選定本單的部署拓撲，再按其實際責任方驗證唯一帳本、批准基準和回件的持久位置。`doctor` 只報能力，不測試任何路徑的持久性。重啟驗收不得重用已派工作的 key 做故障注入，也不得因檢查結果未知就重派。按本單適用的已批准 profile，記錄實際 launcher、UID／GID、Codex 版本、sandbox、approval、網路能力、模型配置與可觀察 route。私有試行若獲准使用 root、`danger-full-access` 或 provider 網路，授權只適用於該試行，不是其他環境的預設。provider 請求需要網路，任務原文的工具禁網要求與 worker 實際網路能力各按證據記錄。採用已測的 120 秒監督時，清理按已測 process group 留證，`setsid` 分離工作階段列 `NOT_TESTED`。各單依[同一執行前核對清單](ACCEPTANCE.md#同一執行前核對清單)保存證據。

**分離式工作端（操作者帳本在工作環境外）。** 首張合成 `files` 工作可以在目標環境重啟驗收前進行，操作者保存並核實外部持久帳本、原件、工作 key／target／envelope 核准值及回件位置；目標工作端以同一固定 key 備料、執行及回件，可使用已批准臨時 run，清理前須回傳本單必要證據。無法獨立查回已領取狀態時不得派單。此首單驗證其明確涵蓋的交接和執行邊界，不證明工作環境或其檔案跨 reboot/rebuild 存活。以受控流程完成首單及讀回後，再選用新的低風險合成 key 測試工作端 reboot；重建、restore 或異機 failover 分開安排，必須在事前具備可信備份和回退方案。每次都核對既有路徑、同一帳本或外部帳本、原始工件和 side effect；發現資料更換或遺失立即停止，不自動建立空帳本、重跑 worker 或重送原件。

**工作環境保存唯一帳本或工作原件。** 在建立任何真實 `files` claim 前，先以獨立核實的安全本機 `probe` 新 key 驗證目標掛載點和持久屬性；重啟後以同一 `state` 和 key 執行唯讀 `verify-probe`，確認帳本、輸入、收據、產物及副作用均可讀。`probe` 只驗所保存的本機資料，不驗真 Codex 路由或通道。rebuild/restore 若被列作部署承諾，須在另具名的合成環境／key 上先設計安全恢復與已驗備份，再逐項驗證。此條件適用於帳本或唯一證據留在工作環境內的部署，不作為分離式部署首單的前置。

若環境重建後原路徑消失、帳本回 `NOT_FOUND`、目錄是空的，或原始產物不齊，**立即停止；不要重新 `submit`、不要用同 key 新建空帳本、不要重新跑 worker**。若事前未把備份存到獨立且已驗證的持久位置，便沒有本地證據能證明工作是否執行或副作用次數：記 `UNRESOLVED` 並人工核查工作端和效果目標。核實原始 worker 收據和效果後，才考慮從可信備份唯讀取回原狀；若 Muse Secure VM 重建時整個 `$HOME` 消失，此 CLI 不會自動恢復。

`0700` 與因檔案系統 setgid 繼承產生的 `02700` 都是私人目錄。它們只保護權限邊界，不代表儲存裝置會保留資料，也不建立跨主機鎖定或備份。

### 長任務分段 checkpoint

長任務由操作員拆成多個獨立 `files` 工作，各段使用新 key。checkpoint 記錄已結案段的原輸入、收件回條、輸出封包、驗收準則與證據。首單完成驗收後，在原操作員 shell 沿用首單的 `sender`、`STATE`、`KEY`、`SEND_RUN` 和 `RETURNED_OUT`。設定 `CHAIN` 為新的續接鏈名稱，例如 `project-x`，`CRITERIA` 及 `EVIDENCE` 分別指向本單的驗收準則與實際驗收紀錄，`ACCEPTED_BY` 為驗收者識別碼。原帳本須已記錄這張單為 `SUCCEEDED/0`。

```sh
sender pack --root "$RETURNED_OUT" --prompt result.txt \
  --file protected.sha256 --out "$SEND_RUN/output.bundle" &&
sender checkpoint add "${CHAIN:?Set the checkpoint chain name}" 1 "$KEY" \
  --input-bundle "$SEND_RUN/bundle.json" --receipt "$SEND_RUN/routed-receipt.json" \
  --received-prompt "$SEND_RUN/routed-prompt.bin" --output-bundle "$SEND_RUN/output.bundle" \
  --criteria "${CRITERIA:?Set the acceptance criteria file}" --evidence "${EVIDENCE:?Set the acceptance evidence file}" \
  --accepted-by "${ACCEPTED_BY:?Set the reviewer ID}" &&
sender checkpoint verify "$CHAIN"
```

保存 `checkpoint add` 回報的 `record_sha256`。提交或領取第二段前，再以同一 `STATE` 執行 `sender checkpoint verify "$CHAIN"`，確認 `status=PASS`、`checkpoint_count=1` 及 `last_record_sha256` 等於留存摘要。再將第二段 bundle 的 `handoff/previous-checkpoint.json`、`handoff/previous-output.bundle`、`handoff/previous-criteria.txt`、`handoff/previous-evidence.bin`，分別和第一段留存的 `checkpoint.json`、`output.bundle`、`criteria.txt`、`evidence.bin` 逐 byte 核對。只提交及領取已核對的包，缺件或不符就查原單。這項前置檢查由操作員執行，`checkpoint add` 在結案後獨立驗證該段的連接。

`--accepted-by` 是操作員填寫的追責標籤，不驗證身份或成果品質。checkpoint 先在私有準備目錄發布完整意圖，再以本機原生 no-replace 目錄 rename 公開 pending 序號；空的舊 pending slot 無法證明原意圖，會保持 `UNRESOLVED`。只有原意圖能驗證的同內容資料可重入；未知或不同暫存殘留保留原狀並阻止該鏈，另一條不同 key 的鏈不受影響。全部原始 bytes 寫入並同步後，才以本機原生 no-replace 目錄 rename 一次發布至正式序號。同資料重試會重同步已存在的 checkpoint 和鏈目錄。`verify` 不寫入、不修復、不派工；逐段驗證完整 prefix、父 checkpoint bytes 與原工作帳本仍可讀。其 PASS 回報可讀完整 prefix 與目前 tip；在缺少外部預期 tip 時，不證明尾端未遺失。criteria 與 evidence 可為空 bytes，也不判斷成果品質。這只適用經測試的同機 POSIX 檔案系統，不是分散式鎖、外部備份或 agent session checkpoint。環境重建前須另有外部且實際讀回驗證的副本；本候選不做自動複製。

## 回覆遺失時

在原本的 `--state` 內用原本的 key 執行 `status`。`observe` 可記錄查單時間，其 `worker_liveness=UNKNOWN` 表示當下沒有工作端存活證據。`RUNNING_AT_OBSERVATION` 只描述觀察當刻。若一單停在 `CLAIMED`，保留原資料等候工作端紀錄，先核對已產生的副作用。系統會保留未決狀態，並阻擋第二次領取。

若 `probe` 已寫出結果而監察程序在結單前中斷，可執行 `hc reconcile demo-probe`。它會核對原監察程序已落盤的退出紀錄，成功單會逐 byte 重查輸入、收據和產物，再補寫同一帳本。此動作啟動零個 worker。若退出紀錄缺失，回傳 `UNRESOLVED`；若產物改變，回傳 `MISMATCH`。保留該單等待外部證據。

若已記錄 `SUCCEEDED`，但需在工作環境重啟後查核原有結果，可用唯讀的 `hc verify-probe demo-probe`。只有帳本、收據、工作輸入及產物全部存在而且互相符合，才回 `artifact_check=PASS`；缺檔或不相符回 `MISMATCH`。舊版 `status` 的 `SUCCEEDED` 只表示帳本有成功紀錄，不能單獨證明結果檔仍存在。`files` 的工作產物由操作員核對。

`verify-probe` 可唯讀查核由 RC1 固定 probe 建立的同格式帳本；回歸測試會在臨時目錄建一張合成 RC1 單，確認查核前後帳本 bytes 不變。這不會遷移或修復帳本，也不證明 Muse Secure VM 的 `$HOME` 已跨重建持久保存。

`hc status KEY --local` 可找回交付目標或固定工作的目錄。這個選項會顯示私人絕對路徑，只在原主機使用。即使見到目標路徑，還要核對實際收件。單一帳本能協調同一 key 的領取。兩部主機各自建帳、新建 key、工作端重複執行或還原舊帳本，都可能造成重複效果。真實路線的重啟、掉線及輸出驗收見[驗收說明](ACCEPTANCE.md)。

外部 launcher 另保存本單啟動次數、開始時間、PID／程序識別、退出與產物證據。`claim_count=1` 核對帳本領取次數，實際一次啟動與一次效果由現場觀察取得。回覆或退出未知時沿用原 key、原帳本與 native IDs 查回。

### 在本機取回原輸入包

`copy-original` 只接受 `files` 工作與事前從獨立可信來源取得的**原 key 和 SHA-256 配對**。準備已獲准的靜止合成快照：絕對路徑 `WORKSPACE`、其中的 `state`、`state/bundles` 和空的 `recovered` 都已存在、由目前使用者持有、模式為 `0700`，路徑不跟隨連結。`state` 可唯讀掛載；`ledger.sqlite3` 及指定 cache 檔須為 `0400` 或 `0600` 的單連結普通檔，且帳本須是 rollback 模式、沒有 `-journal`、`-wal` 或 `-shm`。`recovered` 必須與來源分開，且不是收件匣或受監看的路徑。

```sh
run_handoffctl copy-original "$KEY" \
  --sha256 "$APPROVED_SHA256" --workspace "$WORKSPACE" --offline-snapshot
```

`--offline-snapshot` 是操作員確認來源無寫者、目的未被監看；不是鎖住帳本或隔離同帳戶的其他程序。不要用在活動中的帳本。命令不用 `--state`、`HANDOFFCTL_STATE` 或 `$HOME` 推導路徑。先唯讀查原單並核對 manifest，再驗原包與逐件摘要；出現 `INPUT_COPY_VERIFIED` 才表示 `recovered/original.bundle` 已以原始 bytes 發布成單一 `0600` 普通檔，並從新檔實讀核對。JSON 只回 `status`、`scope=ORIGINAL_INPUT_ONLY`、`key`、`bundle_sha256`、`bytes`、`files`，不回傳原文、附件或私人路徑。

此命令不改帳、領取、拆包、讀工作端回條、發送、執行或結單。`CLAIMED` 仍是 `CLAIMED`，也不授權重派。找不到 key 或 cache 回 `4`；包不符、輸出非空（連暫存檔也算）或同目錄有另一個取回程序正在發布回 `3`；邊界不符回 `2`、一般 I/O 失敗回 `74`。若發布開始後不能確認結果，回 `INPUT_COPY_UNCONFIRMED`，檔案可能已完整存在。保留現場，不刪、不覆寫、不自動補寫；用獨立可信的原摘要另行唯讀核對。取回原包不證明另一部機器已收到或工作已完成。

### CLI 輸出及退出碼

每個工作指令寫一份 JSON 到 stdout。`status` 讀到已失敗的單仍可成功，請讀 `state` 和 `exit_code`。`run-probe`、`reconcile`、`finish` 及 `channel finish` 將工作的退出碼交回呼叫方。`2` 代表參數或格式無效，`3` 表示內容不符、工作衝突或證據不足，`4` 表示找不到，`69` 表示發布位置或方式未獲支援，`74` 表示本機讀寫失敗。固定工作拒絕錯誤輸入或驗收失敗時回 `65`。監察期限到達時回 `124`，`state=TIMED_OUT`；若工作自行以 `124` 退出，則是 `FAILED`。`--version` 和 `--help` 保留文字輸出。

## 本機打包

供維護者或需要重建封裝的人使用。從已核對的原始碼根目錄執行以下命令。可先把 `PYTHON` 設為所選的 Python 3.11+。`make release` 先跑測試，再產生 `.pyz`、來源 ZIP 及 `SHA256SUMS`，並印出可在安裝步驟使用的目錄。

```sh
(
  set -eu
  PYTHON=$(command -v "${PYTHON:-python3}")
  RELEASE_OUT=$(cd "$(mktemp -d)" && pwd -P)
  make release PYTHON="$PYTHON" OUT="$RELEASE_OUT"
  "$PYTHON" -I -S -B "$RELEASE_OUT/handoffctl-0.1.0rc19.pyz" --version
  printf 'RELEASE_OUT=%s\n' "$RELEASE_OUT"
)
```

依實際發佈目的地及宣稱核對名稱、來源權利、必要標示、簽署需求及環境證據，沿用已給的發佈授權。詳見[驗收與發佈條件](ACCEPTANCE.md)。

`HANDOFFCTL_RC1_PILOT` 相容性測試是**選用的舊版相容性測試**（RC1 歷史相容性），不是本版執行或乾淨建置的前置。若另有經核准保管的 `handoffctl-0.1.0rc1-muse-pilot.zip`，可將該檔案的絕對路徑指定給 `HANDOFFCTL_RC1_PILOT` 再執行 `make test`；測試會核對整包 SHA-256、內含程式和合成任務摘要。未提供時會略過此測試，乾淨 source ZIP 仍可完整測試與重建。舊包留在來源目錄之外，不納入 Git、source ZIP 或執行包。

先從可信來源取得候選摘要，核對 `SHA256SUMS` 的記錄及實際檔案。將 `RELEASE_OUT` 設為上述打印的實體路徑後，也可用 `PATH="$RELEASE_OUT:$PATH" handoffctl-0.1.0rc19.pyz --version` 試跑一次。直接執行需 PATH 中有 Python 3.11+ 的 `python3`。若掛載限制直接執行，使用 `python3 -I -S -B "$APP" --help` 或相應子命令。
