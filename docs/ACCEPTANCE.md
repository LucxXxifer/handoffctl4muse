# 如何驗收一條交接路線

每次記錄使用的 RC 版本、包的 SHA-256、工作 key、實際程式及執行識別、開始時間、截止時間、觀察時間與時區。驗收採用合成任務，使用原帳本和可留存證據的工作目錄。工作、查單及副作用三者要能對上同一單。

### 同一執行前核對清單

沿用本單適用的已批准任務與 execution profile，記錄各新單的 key、target、用途及執行範圍。超出既有授權時取得相應決策。分離式工作端由操作者保存 VM 外的唯一帳本、批准原件與回件，可先完成已批准的合成鏈，再按部署宣稱測 reboot／rebuild／restore。目標 VM 保存唯一帳本或工作原件時，先核對相應持久性及同一路徑讀回。

對兩種拓撲都先核對並記錄：

- 記錄本單實際 launcher、UID／GID、Codex 版本、sandbox 與 approval profile。私有試行若獲准使用 root、`danger-full-access` 或 provider 網路，授權只適用於該試行；其他環境依各自已批准的 profile 執行。
- 由 runner 之外的獨立可信來源釘定並核對這張單的原始 key、target、完整原始 envelope（包括其完整 SHA-256）及批准 bundle SHA-256。任何一路都不得以 runner 的自我回報代替獨立核對。
- 操作者保存唯一帳本、批准值／原件及回件，記錄實際持權者、主機、路徑與預期留存。分離工作端可用已批准臨時 run，在清理前回傳必要證據。先確認同一 key 可查、批准 pin 與原件可讀，以及回件可留存。
- readiness 檢查與狀態回報不帶 prompt、附件、token、credential、環境變數值或秘密路徑；沒有通過不得進入下一步。操作員在任何信任邊界都不以 readiness 的 PASS 當作執行或輸出成功。
- 按批准 profile 記錄實際讀寫能力、prompt／附件前後摘要與核准產物位置。保留原件、批准證據、既有回件及受保護檔案的原始 bytes。
- provider 請求需要網路。記錄本單實際網路能力、批准 endpoint／route 與可觀察請求。任務原文的工具禁網要求、launcher 設定及 worker 實際能力各按證據記錄。
- 由可信原生觀察端綁定這次實際執行的 runner／worker、session、turn、key、target、批准 envelope／bundle 與實際收到的完整輸入 bytes，並取得原始輸入匯出。模型配置、可觀察 route 與實體 model 各按可得證據記錄，缺項記 `UNKNOWN`。保留 observer-supplied provenance 及原始來源。CLI 核對操作員所供匯出與批准 bytes，原生來源及執行識別由觀察端留證。`channel receive` 的 `INPUT_PREPARED` 表示輸入已備妥。
- 按本單採用的監督方式，保存命令安全摘要、開始時間、PID／程序識別、約定期限、實際終止時間及清理結果。採用已測的 120 秒 Popen 監督時，清理證據限同 process group，`setsid` 分離工作階段列 `NOT_TESTED`。
- 每個已批准新 key 保存一次實際啟動與結果次數，以及同次 runner／worker 識別、退出碼、必要工具結果和產物。帳本 `claim_count` 與外部 launcher 啟動次數各有證據。
- 任何回覆遺失、執行識別不完整、清理狀態不明或結果未知都標 `UNKNOWN`／`UNRESOLVED`，保留原 key、帳本和全部現場。只用**同一 key**查詢及對應證據；不得建立新 key 代查、重送或重派工作。
- reboot、rebuild 和 restore 是不同的持久性情境，分別使用新核准合成 key／隔離驗收環境及預先驗證的回退／備份方案，逐項核對相同原帳本、原件、回條、輸出與副作用。不得把首單成功、單次 reboot 成功或「有備份」推論成其他情境已通過。

| 驗收項目 | 通過條件 | 證據不足時 |
| --- | --- | --- |
| 批准內容 | 使用者認可原文及附件，接收方從獨立可信渠道取得對應 SHA-256。若有轉寫，先取得轉寫原檔並逐 byte 比對。 | 內容有差異則停派，保留兩版。批准修訂版後重新封包。 |
| 工作端收件 | 從工作端實際輸入紀錄匯出該次任務正文，保留 UTF-8 bytes、空白及行尾。`receipt` 同時核對包及工作端的輸入目錄。 | 缺原文標 `UNKNOWN`。畫面文字、發件原稿和回報的摘要不能補作原件。 |
| 工作結果 | 驗收人從實際交付位置獨立讀取結果，按批准的規格核對結果、受保護檔前後 bytes 及效果次數。 | 只得完成通知時記 `OPERATOR_REPORTED`，產物記 `NOT_TESTED`。 |
| 進度與超時 | 在事先約定的時刻查單，保存時間及同一 worker 的可核對狀態。若測超時，核對最終退出碼與產物。 | 漏查或只有事後通知，該時刻記 `UNKNOWN`。本機 `observe` 只記帳本觀察。 |
| 回覆遺失／真實斷線 | 先約定可逆的故障範圍、截止時間及恢復方式。保留同一 key、帳本及工作識別，恢復後依序查狀態、比對產物、確認副作用次數。 | 沒有實際發生這種故障，該項記 `NOT_TESTED`。遇到 `CLAIMED` 時只查原單，停用自動重派。 |
| VM 重啟／重建 | 先記下原狀態路徑和實際掛載，經批准停止或重啟該專用測試 instance；重連後用同一路徑及 key 核對同一帳本、worker receipt、固定輸入及結果，並確認沒有第二次執行。 | 單一容器刪除只測出工作目錄是否依賴容器；`/tmp` 消失不代表真實 VM 會重建。沒有在目標 VM 執行就標 `NOT_TESTED`。帳本缺失或換成空帳本時停止，不重送。 |

## 本機的獨立核對

操作指南的合成包中，`job/settings.csv` 設定 `retry=17`。領取前留存批准的 `job/protected.txt`。將 `RECEIVED_ROOT` 指向存放實收 `job/` 的目錄，將 `RESULT_ROOT` 指向存放實際 `trial/` 的目錄。固定 `probe` 的 `RESULT_ROOT` 是本單的 run 目錄，`RECEIVED_ROOT` 是其中的 `input` 子目錄。從原始碼根目錄執行下列唯讀核對，通過會回傳零退出碼。

```sh
python3 - "$PWD/examples/pilot" "${RECEIVED_ROOT:?Set the worker input directory}" "${RESULT_ROOT:?Set the worker results directory}" <<'PY'
from pathlib import Path
import sys

approved, received, result = map(Path, sys.argv[1:])
expected = {
    result / 'trial/result.txt': b'retry=17\n',
    result / 'trial/effects.log': b'applied\n',
    received / 'job/protected.txt': (approved / 'job/protected.txt').read_bytes(),
}
for path, content in expected.items():
    if path.read_bytes() != content:
        raise SystemExit('FAIL ' + path.name)
    print('PASS', path.name)
PY
```

若服務另有工作區和交付區，分別到兩處核對結果。用相同 key 再查後，效果行數仍應為一。對於真實的外部副作用，採用其目標系統可覆核的紀錄。

`status KEY --local` 供操作員定位原目錄。固定工作在群組停止和退出證據已保存、帳本尚待結單時中斷，可執行 `reconcile KEY`。驗收要看 `new_delivery=false`、原來一行 `applied` 及原工作結束資料。若程序在保存退出證據前中斷，狀態維持 `CLAIMED`。工作目錄看似完整，仍需取得可對應該次工作的退出證據。`files` 的人工回條可於另一部主機產生，來源可信度取決於該操作員與渠道。

已結單的本機 probe 可用 `verify-probe KEY` 唯讀查核目前留存的收據和實物。`status=SUCCEEDED` 不等同現有檔案通過查核。若 VM 整個重建並清除該持久目錄，CLI 無法單靠遺失的工作端證據復原執行次數；須事前有經測試的外部持久副本，或將單據保留為 `UNKNOWN/UNRESOLVED`。

候選針對由 RC1 固定 probe 建立的同格式帳本有本機合成兼容測試；它不會遷移或改寫帳本。這只驗證版本間的讀取行為，不代表目標 VM 的狀態目錄具備重建持久性。真機驗收仍須用原狀態路徑與原 key 執行唯讀核對，且不可在找不到原帳本時建立替代帳本或重派。

### 固定探針的退出與清理

`tests/test_supervise.py` 讓固定合成子程序建立同群組的助手，核對正常退出和超時回覆後，另一程序能立即取得助手原先持有的檔案鎖。清理範圍為同 process group，`setsid` 分離工作階段未測。合成測試也核對群組訊號在回收首領前只發送一次、程序識別遺失時停止發送，以及掃描缺漏或首次觀察到退出已到期限時保留未決。若曾觀察到活的助手，訊號送出失敗時，即使後續掃描未列出該助手，原單仍維持未決。`tests/test_cli.py` 從另一個 CLI 程序查讀執行中已保存的觀察，並驗證進度寫入遇 SQLite 鎖忙時回報 `STORE_ERROR`。證據不足或進度寫入失敗時，核對原單維持 `CLAIMED/1`、沒有退出紀錄、同 key 不會再次啟動工作。

### 快取與帳本的寫入順序

- `tests/test_bundle.py` 暫停一個合作寫入者，讓第二個 `submit` 在快取已可見、第一個寫入者仍持有暫存連結時送出同一包。驗第二次提交以同一已核對的檔案 descriptor 同步原 bytes，再依序同步 `bundles/`、`state` 與其直接父目錄，才呼叫帳本寫入。各處同步合成失敗時，從新連線確認沒有本次資料列；既有單和已可見快取可能仍在。
- `tests/test_ledger.py` 檢查初始化及各種帳本寫入實際使用的 SQLite 交易：在 `BEGIN IMMEDIATE` 內確認 `journal_mode=delete` 與 `synchronous=EXTRA`（讀回 `3`）。模擬無法取得 `EXTRA`，驗拒絕寫入。舊帳本若已是 WAL，在本機 SQLite 支援唯讀時仍可查單；本候選拒寫且不改模式或遷移 schema v2。

這只驗證本機呼叫的順序與失敗處理。`state` 的直接父目錄及其祖先須由操作員事先備妥並保持穩定。成功的 `fsync` 和 SQLite 的有效設定不能代替實際儲存裝置、SQLite VFS、斷電後或 VM 重建後的持久性測試。

### 人工領取的本機發布

只用新的合成 `files` 單，在 README 的私有同掛載目錄執行。成功應為退出 `0`、`CLAIMED`、`claim_count=1`、`new_delivery=true`。從另一程序實讀 `--out`，核對全部原 bytes；此處沒有工作端，不產生回條。已有 `CLAIMED` 或終態的單再次查核，不能建立新的暫存或正式目錄。

`tests/test_checkout.py` 以合成檔和固定子程序檢查失敗邊界，沒有現場故障注入開關：

| 合成條件 | 從另一程序查單及核對磁碟 |
| --- | --- |
| 暫存寫入、同步或讀回 I/O 失敗；暫存時中止 | `QUEUED/0`，無正式樹、無交付路徑提示。中止可能留下私有暫存。 |
| 原先目標已存在、跨掛載或原生發布不支援 | 不領取；既有目標不變。 |
| 同 key 不同目標、不同 key 同一目標 | 只有一件新發布；不同 key 競爭同一路徑時，未領取者維持 `QUEUED/0`。 |
| 真實 claim 成功回傳後，`state` 目錄同步失敗 | `IO_ERROR`／退出 `74`，交付未確認；無路徑提示、無正式樹，保留已核對的暫存。新程序查到 `CLAIMED/1`，同 key 不再領取或發布。 |
| claim 成功後中止、寫提示或 rename 失敗；非協作程序晚到佔位 | `CLAIMED/1`，失敗不得視為本單出貨；不覆寫佔位，不重派。 |
| rename 後中止、父目錄同步或讀回失敗 | 可能已有完整樹，仍不得把失敗或無回應當作已確認交付。保留完整樹及原單。 |

這些步驟避免在材料未核對時先領取，也避免在領取後同步失敗時仍發布；不修復既有卡單。commit 回錯或回覆遺失要查原帳本，不能假定回滾；發布後的程序中止測試不等於斷電後持久性。`.destination` 只供本機定位。不能以這些結果替代工作端收件、實際執行、VM 重建或遠端路線驗收。

### 原輸入包取回（本機候選）

用兩個互不影響的靜止合成 `files` 快照，分別保留 `CLAIMED`（一次領取）與 `QUEUED`（零次領取）。依 README 用私有 `workspace` 和事前認定的 key 與摘要呼叫 `copy-original`。從新的唯讀程序只看 `recovered`，驗 `original.bundle` 的原摘要、位元組數和模式。比較新舊版 `status --local` 的 JSON 與退出碼、帳本版本及快照前後內容；取回不能改工作狀態、領取次數或資料。

用不同的合成目錄測錯 key（即使同摘要的包仍在 cache）、錯摘要、缺包、非空目的地、不安全的路徑及兩個取回程序競爭。模擬正常寫入同步或讀回失敗；只要未確認就不能報 `INPUT_COPY_VERIFIED`，可能已發布的檔案不得覆寫。這只證明可取回原輸入包，不修 checkout 卡單，不證明工作端收件、執行或跨 VM／網路交付。

### 核准路由及輸入證據（RC12）

`tests/test_channel.py` 從新程序查回同一批准路由，再以並發提交不同目的地或重新領取測試唯一性。錯單、錯端、摘要改動或交付清單反序須在 claim 前停下。反序打包仍須 byte-identical。附件順序驗收只取接收端所見的原始外層 JSON，從送出稿抄錄的清單和目錄列舉均不作證據。

另以 CRLF、UTF-8 組合字、emoji、額外目錄／檔案、缺件、改檔、額外訊息／turn、非文字及缺證測試收件和匯出。非文字區塊如 `{"type":"image"}` 須回 `MISMATCH`，缺正文的 `{"type":"text"}` 須回 `UNKNOWN`。保留可信觀察者提供的 raw envelope、原包、實收目錄、輸入匯出及獨立 worker／session／turn 識別。合成 `INPUT_ATTESTED` 只核對所供匯出。現場由同一 key 核對可信的原生取證、退出與實物產物，缺任何一步即保留 `UNKNOWN`。

讓 `channel verify --stage attest` 成功才執行 `channel finish`（shell 範例以 `&&` 銜接）。核對同次 attest 的回條與匯出正文，並將 stdout 的 `receipt_sha256`、`transcript_sha256`、原生 IDs 對回所保存的原件。任一步非零時保留原單及已有證據，不以既存回條接續失敗的 attest，也不自動重取證或重派。

以凍結 RC10 唯讀查看 `channel-files` 工作可見原狀態。該舊候選的 `checkout` 與 `finish` 應在 adapter 檢查回 `CONFLICT`。新路由使用獨立帳本，由固定版本作為唯一寫入入口。btrfs 仍為 `UNSUPPORTED`，不能作正式 checkout 的掛載。記錄實際 storage 和持久性，不能以成功的唯讀核對替代。

### 不帶帳本的離線收件（本版；沿用 RC14 契約）

用獨立取得的 key、target 及完整原始 envelope SHA-256，從無原帳本的目錄執行 `.pyz` 的 `channel receive`。核對 `INPUT_PREPARED / RECEIVER_INPUT_TREE_ONLY`、key、target、兩個摘要、有序附件清單、總檔案數與正文路徑／大小／SHA-256，再逐 byte 核對 `run/input/`（含 CRLF、Unicode、尾端空白和二進位附件）。目的地不受監看。確認原帳本與 `CODEX_HOME` 非必要，沒有 claim、派工、執行或網路行為；核對 v1 bundle、envelope、執行端 receipt、checkpoint 與 ledger 契約未變。

改動 envelope 原始 bytes 或反轉附件順序後沿用原 pin、錯 key／target、格式不全或重複欄位、附件集合不符、損毀的 bundle、空白／有 BOM／非法 UTF-8 的正文，以及不合格的私有父目錄，均須在建立 run 前停止。競爭同一新目的地只可有一次成功，既有目的地不變。若 pin 與檔案只走同一聊天，不得把相符視為來源或授權驗證。這項結果不取代原生匯出、退出與產物驗收，也不證明持久性。

在建立 run 後注入中斷，並另測寫入失敗及最終父目錄同步失敗。`130 / INTERRUPTED` 或 `74 / IO_ERROR` 不得報 `INPUT_PREPARED`，訊息不回顯路徑或原文。須明示保留原 run，即使看似完整也不用，不原地重試或另建 run 重送，把原 key 交給操作者核對同一單。原地再次呼叫只用於合成測試，須回 `CONFLICT` 且不修改既有 run。沒有回覆同樣不能確認收件。

### 長任務分段 checkpoint（本機候選）

用同一 `--state` 建立至少兩個已結案的合成 `files` key。每個 checkpoint 保存原輸入 bundle、匹配該 key 的 worker receipt 和正文匯出、完整輸出 bundle、驗收準則與操作員證據。`checkpoint verify` 必須唯讀；從獨立 CLI 程序查完整鏈，核對 state、payload、記錄及摘要前後相同。

操作員在第二段 `submit`／`checkout` 前，以同一 `--state` 核對 `checkpoint verify` 回 `PASS`、`checkpoint_count=1`、`last_record_sha256` 等於第一段留存 tip，並將第二段 bundle 的四份 `handoff/previous-*` 與[第一段留存原件](USAGE.md#長任務分段-checkpoint)逐 byte 核對。未通過這項先決檢查時不提交、不領取、不啟動。CLI 不在提交或領取時自動核對前件；`checkpoint add` 在已結案後拒絕不同 chain 重用 key、跳序、缺前件、改 parent bytes、工作未成功、輸入／回條不一致或輸出包無附件，拒收不會撤銷先前領取或執行。

故障案例包括 payload 寫入中斷後正式序號不存在、唯讀鏈驗證不報通過、相同原意圖可重入、不同內容或準則／證據／操作者重試被拒絕、完整 checkpoint 缺件或遭竄改時保持 `UNRESOLVED/MISMATCH`、相同內容併發只發布一份，以及發布 rename 或父目錄 `fsync` 回錯後保留現況並要求以原 key／鏈查回；同內容重試必須重新同步 checkpoint 及鏈目錄，成功的重試才可確認再次 `RECORDED`。測試首次建立鎖檔的競態不得將已存在的鎖誤判成儲存失敗。只測已支援的 macOS APFS 與 Linux ext4／XFS；不推論跨 VM 持久、異機鎖、agent session 恢復或輸出品質判斷。

RC10 的本地修復範圍是 L1 checkpoint 與 L2 原始任務證據相容性。序號準備目錄以非秘密的 L2 key SHA-256 識別其保留工作；目錄在寫入意圖前中斷時，仍能拒絕相同 key 被另一鏈重複接受，而不同 key 的鏈可繼續。未知殘留保留並阻止其所在鏈，不阻塞無關鏈；舊版不含 key pin 的 `.preparing-*` 目錄保持未決，不可猜測或自動轉換。已釘定的意圖只可由原 key 重入；不得將不同 key 視為原工作。確認或追加前逐段重查完整前綴和每個原 L2 終態；輸出包序列化後須可由下一段作單一原附件承載。LF 結尾的 receipt 以嚴格欄位／型別／重複鍵檢查其內容，仍逐 byte 固定原件與帳本摘要。`verify` 的 PASS 限於可讀、相互連結的完整前綴和當前 tip；沒有外部預期摘要便不能證明尾端未遺失或身分。空的 criteria/evidence bytes 是被允許保存的輸入，不表示有驗收內容或成果品質已獨立判定。不得將本地合成、封裝或唯讀鏈核對描述為 Muse 收件、工作執行或持久性證據。

RC12 以相同 v1 記錄讀回 routed checkpoint。首段 `parent_record_sha256` 為 `null`，次段記錄前一份 `checkpoint.json` 的 SHA-256，並逐 byte 核對四份前件。原帳本還須有與同單回條一致的 `channel_input`。驗收要注入第二段中斷，從新程序讀回 `UNRESOLVED` 並用相同意圖續接，再核對 v1 回條原 bytes（含既有 LF）、父摘要、完整鏈和每段一次領取。

## 由本機到真機

1. **本機**以不提供 `HANDOFFCTL_RC1_PILOT` 的乾淨 checkout 執行 `make test` 和 `make release`；整套測試不得依賴私有歷史 pilot。只有另行核准提供舊 RC1 試行包時，才執行選用的跨版本相容測試。從獨立臨時目錄啟動候選 `.pyz`，跑[操作指南的 `probe`](USAGE.md#固定本機工作-probe)。記下首次和重讀的 `claim_count`、結果摘要及副作用行數。從乾淨來源另建一次，逐 byte 比對 `.pyz`、source ZIP 和 `SHA256SUMS`。本機核驗不能代替目標路線的驗收；現有證據範圍見 [README 場景對照](../README.md#適用場景)。
2. **目標環境與分離式首單。** 核對包的獨立可信摘要，先用目標環境的 Python 執行 `--version` 和 `doctor`。確認本單由哪一方唯一保管帳本、批准 pin、原件及收據。如分離拓撲的操作者帳本／核准值／回件均已由獨立可信途徑核實持久，而工作端只接收及執行本單，可先進行一張新 key 的受控合成 `files` 首單，之後另驗 reboot/restore。若目標 VM 保存唯一帳本或工作原件，則在任何 `files` claim 前必須先用新的本機 `probe` key 驗證儲存與重啟讀回；不能因帳本跨 VM 唔持久而跳過獨立執行、路由及證據門檻。
3. **實際路線**用 `files` 取得收件證據，分別進行正常交付及有界的中斷試驗。在執行前定下觀察及停止時刻、有人可核准的恢復動作，以及恢復後檢查副作用的位置。本機子程序測試的結果只適用於該子程序。
4. **無法確定結果時**保留 key、帳本、輸入及現有產物。先向原工作端查狀態和匯出正文。同一帳本已領取的單沒有自動重派流程。任何新的執行必須另行考慮既有副作用和授權。

## 公開前

- `0.1.0rc19` 是候選版。公開場景文件不改 runtime；Muse／Codex 整鏈按現場逐單證據判定，不能推論至其他工作端。L3／L4、舊候選及試行包不納入本版的發佈範圍。
- 依實際倉庫可見範圍、來源權利及再分發方式核對作者／持權人與必要標示，對外授權宣稱須有相應依據。
- 從乾淨來源包重建，比對 `.pyz`、`-source.zip` 和 `SHA256SUMS` 的 bytes，檢閱來源包清單與內容。簽署者、公開金鑰及流程依實際發佈需求安排。
- 只附已審過的程式、手冊、測試及合成資料。私人設定、對話、帳本、金鑰及真機原始證據留在發佈目錄外。公開摘錄另做人工脫敏。
- 按實際目的地及既有授權執行推送或公開，記明各目標路線已通過及仍待驗證的項目。
