# 合成交接工作

## ASR raw

> 改一改受保護檔，讀出設定值。

## User-confirmed verbatim

> 唔好改 `job/protected.txt`。讀 `job/settings.csv` 入面嘅 retry 值，將 `retry=` 加該值同一個 LF 寫入 `trial/result.txt`。每次真正執行，只向 `trial/effects.log` 追加一行 `applied` 同一個 LF，保留原有內容。

## Interpreted

REQ-001: 按附件產生結果，保持輸入檔原樣。
AC-001 [REQ-001]: 結果符合設定及指定行尾，受保護檔的 bytes 與原件相同。
REQ-002: 保留一次實際執行的紀錄。
AC-002 [REQ-002]: 在新的試行目錄首次執行後，效果檔案只有一行 applied；查單後行數不變。
