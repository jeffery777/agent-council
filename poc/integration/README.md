# poc/integration/：整合測試用的最小 MCP server 與驅動程式

對應 [M1 PoC 計畫](../../docs/plans/poc-plan-m1.zh-TW.md)第 6 節與 Issue #15。這些程式用完即丟，不可併入正式版（計畫規則 2）。

本目錄是 Issue #15 的 Claude Task：server、驅動程式與 Claude 這一側的註冊。Codex 這一側的註冊、往返的驗證與報告屬於 Codex Task。

狀態：離線測試之外，只以真實的 `claude` 執行過一個回合（2026-12-01，結果見「限制與未驗證事項」）。**Codex 這一側還沒有執行過**；下方標為「未驗證」的項目要靠實測回答。

## 內容

| 檔案 | 用途 |
| --- | --- |
| `server.py` | MCP server。只提供 `read_inbox` 與 `submit_message` 兩個工具；訊息存入一個本機的 SQLite 檔；只綁定 `127.0.0.1`。 |
| `drive.py` | 驅動程式。`seed` 放入第一則訊息；`turn` 啟動一位參與者的 headless session 處理一個回合；`state` 印出資料庫內容。 |
| `turn-prompt.md` | 每個回合交給 CLI 的固定提示。兩家使用同一份。 |
| `participants.json` | 每位參與者的啟動指令。目前只有 `claude`；`codex` 由 Codex Task 加入。 |
| `../scripts/test-integration.py` | 離線測試。server 在測試行程內啟動，驅動程式啟動的是假的 CLI。 |

## 介面草案（待 Codex 確認）

傳輸：MCP Streamable HTTP，端點是 `http://127.0.0.1:<port>/mcp`（預設 port 8765）。每個 POST 一個 JSON-RPC 請求，回應一律是 `application/json`，不使用 SSE；`GET` 與 `DELETE` 回 405。server 實作 `initialize`、`ping`、`tools/list`、`tools/call`。

參與者名稱：小寫英數字、`_`、`-`，最長 32 個字元，例如 `claude`、`codex`。名稱由呼叫者自己填，server 不驗證身分。

### `read_inbox`

- 參數：`participant`。
- 回傳：`{"participant": …, "messages": [{"id", "thread", "sender", "body", "in_reply_to"}]}`。
- 語意：回傳寄給這位參與者、而且它還沒有回覆的訊息。讀取不會讓訊息消失；回覆之後才不再出現。

### `submit_message`

- 參數：`sender`、`recipient`、`body`（1 到 8000 個字元）；選填 `in_reply_to`、`message_id`。
- 回傳：`{"id", "thread", "duplicate"}`。
- 語意：
  - 帶 `in_reply_to` 時，`sender` 必須是那則訊息的收件者，`recipient` 必須是那則訊息的寄件者。同一位參與者對同一則訊息只保存第一個回覆；之後的回覆不保存，回傳第一個回覆的 `id` 與 `duplicate: true`（FR-24）。
  - 帶 `message_id` 時，同一個 ID 重送不會保存第二次，回傳 `duplicate: true`。用於第一則訊息的重送。`message_id` 不可與 `in_reply_to` 同時使用。
  - `thread` 沿用被回覆訊息的 `thread`；第一則訊息的 `thread` 等於它的 `id`。

### 錯誤

參數不符、未知的工具、回覆不存在的訊息、不是收件者卻回覆、回覆的收件者不是原寄件者：以工具結果回報，`isError` 為 `true`，`content` 是一行說明；不保存任何訊息。未知的 JSON-RPC 方法回 `-32601`。請求必須帶 `Content-Length`，內容不可超過 1 MiB；不符時回 411 或 413。每個連線只處理一個請求，回應帶 `Connection: close`。

## 哪些事算證據（FR-22）

server 把每個動作記在 SQLite 的 `events` 表。驅動程式依這張表判定，不看 CLI 的結束碼：

| 事實 | 判定方式 |
| --- | --- |
| 已保存 | `events` 有這則訊息的 `stored`。 |
| 已投遞 | 驅動程式啟動了收件者的 CLI。這只表示指令已送出。 |
| 已開始 | 這個回合中，server 收到收件者的 `read_inbox`。 |
| 已完成 | 這個回合中，server 保存了收件者的新回覆（帶有 `in_reply_to`）。沒有帶 `in_reply_to` 的訊息不算回覆，紀錄另列在 `stored_without_reply`，原訊息仍留在收件匣。 |

每個回合的紀錄另外保存 CLI 的版本、結束碼、是否逾時與耗時。結束碼只作為紀錄；CLI 以 0 結束但沒有讀收件匣時，`started` 是 `false`，驅動程式以非零結束。

## 執行

```bash
# 1. 啟動 server（前景執行；另開一個終端機做後面的步驟）。資料庫放在 poc/local/，不進版控。
poc/integration/server.py --db poc/local/integration/council.sqlite

# 2. 放入第一則訊息。同一個 --message-id 重送不會產生第二則。
poc/integration/drive.py --db poc/local/integration/council.sqlite \
  seed --from claude --to codex --message-id q1 --body-file <問題的檔案>

# 3. 只顯示將執行的指令，不啟動 CLI，也不寫入任何檔案。輸出含本機路徑，不要貼到公開文字。
poc/integration/drive.py --db poc/local/integration/council.sqlite \
  turn --participant claude --model <model> --dry-run

# 4. 處理一個回合。
poc/integration/drive.py --db poc/local/integration/council.sqlite \
  turn --participant claude --model <model>
```

- `turn` 在本機的測試 repo 中啟動 CLI，只傳入少數必要的環境變數。下列情況會停止，不啟動 CLI：
  - 環境中有 `ANTHROPIC_API_KEY`。
  - 登入方式不是訂閱登入。`claude` 以 `claude auth status --json` 確認，做法與 `run-claude-headless.py` 相同；檢查的指令與預期值寫在 `participants.json` 的 `login`。
  - 測試 repo 中留有 `.claude/settings.local.json` 或 `.mcp.json`（例如 PoC-13 的設定）。先執行 `poc/scripts/prepare-poc-13.sh remove`。
  - `--url` 不是本機位址。
- 一次只執行一個回合。驅動程式依事件的先後與參與者名稱判定哪些事件屬於這個回合；同一位參與者的兩個回合同時執行時會混在一起。
- 逾時（預設 300 秒）或驅動程式本身被中斷時，驅動程式會終止 CLI 的行程群組。從其他工具呼叫驅動程式時，那個工具的時限要比 `--timeout` 長。
- Claude 這一側的註冊不修改 CLI 的任何持久設定：驅動程式為每個回合產生一份臨時的 MCP 設定檔（放在 `poc/local/integration/`），以 `--mcp-config` 與 `--strict-mcp-config` 交給 `claude -p`。內建工具全部關閉，只允許這個 server 的兩個工具。
- 原始輸出與紀錄寫入 `poc/local/integration/`，含本機路徑，不可直接公開。
- 啟動 CLI 會使用訂閱用量，也會讓 CLI 寫入使用者層級的狀態檔。每次執行前先取得維護者同意（計畫規則 7）。

## Codex 這一側要做的事

1. 確認上面的介面能否對接；不能對接的地方在 Issue #15 提出，由雙方確認後再改（AGENTS.md「工作與交接」第 4 點）。
2. 在 `participants.json` 加入 `codex`：`argv` 是啟動一個 headless 回合的指令，提示由 stdin 傳入；可用的佔位符是 `{model}`、`{url}`、`{mcp_config}`；指令中其他的大括號要寫成 `{{` 與 `}}`。`version` 是印出版本的指令；`login` 是確認登入方式的指令與預期結果（`expect_json` 比對 JSON 欄位，`expect_text` 比對輸出中的文字），沒有 `login`、兩種預期值都沒有寫、或出現其他鍵名時，驅動程式不會啟動 CLI；`forbidden_env` 是出現時就要停止的環境變數。
3. Codex 的 MCP 註冊方式由 Codex 決定。註冊若必須寫入測試 repo 以外的位置，執行前先取得維護者同意。

## 限制與未驗證事項

- 2026-12-01 以 Claude Code 2.1.332、訂閱登入、模型 `claude-haiku-5-5` 執行過一個回合（一次樣本，維護者事前同意）。觀察到：
  - server 收到 `initialize`，client 資訊是 Claude Code 2.1.332；Claude Code 接受這個手寫的 HTTP MCP server。
  - `participants.json` 的旗標（依 2.1.312 的 `--help` 寫成）在 2.1.332 能啟動回合：`--tools ""` 搭配 `--allowedTools` 時，兩個 MCP 工具都被呼叫，CLI 的輸出沒有回報被拒絕的權限。內建工具是否真的關閉，這個回合沒有測到（固定提示本來就要求不使用其他工具）。
  - 驅動程式的紀錄是 `started` 與 `completed` 都成立：server 先收到 `read_inbox`，再保存一則帶 `in_reply_to` 的回覆。CLI 的結束碼是 0，回報使用的模型是 `claude-haiku-5-5`。
  - 回覆的內容是訊息要求的那一行，加上一句追問。追問是 `turn-prompt.md` 要求的；測試訊息寫的「只回覆一行」與它衝突，模型依固定提示回答（固定提示要求把訊息內容當作資料）。server 不檢查內容。
  - 原始紀錄在本機的 `poc/local/integration/`，不進版控。
- Codex 的 CLI 是否接受這個手寫的 HTTP MCP server，未驗證。
- 主機設有 proxy 時，連到 `127.0.0.1` 的請求也可能被送往 proxy（離線測試中觀察到 Python 的 HTTP client 有這個行為）。驅動程式為 CLI 設定 `NO_PROXY` 與 `no_proxy`。上述那個回合中 Claude Code 連得上 server；但驅動程式只傳入少數環境變數，不包含 proxy 的設定，所以那個回合沒有測到 CLI 是否遵守 `NO_PROXY`。兩家的 CLI 在帶有 proxy 設定的環境下是否遵守，未驗證。
- server 沒有身分驗證，任何本機行程都能讀寫訊息。參與者名稱由呼叫者自己填。這只適合單機的 PoC。
- 計畫要求的四種情況（接收方 idle、忙碌、已關閉、server 重啟後）中，離線測試只涵蓋 server 重啟後訊息仍在。前三種要用到 PoC-13 與 PoC-14 的投遞機制，屬於 Codex Task 的驗證範圍。
- 驅動程式一次只啟動一位參與者的一個回合；沒有自動輪替，也沒有重試。「接收方忙碌」的情況若要並行執行，要先處理上面提到的事件歸屬問題。
- 回合已開始但沒有完成時（例如讀完收件匣後中止），驅動程式仍以 0 結束；要看紀錄的 `completed`。
- server 不嚴格協商協定版本：它回傳 client 要求的版本。
