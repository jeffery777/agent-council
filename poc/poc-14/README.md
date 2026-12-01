# PoC-14：向既有 Codex session 投遞

這些程式只供 M1 實驗，不能沿用為正式 adapter。結果與限制見
[PoC-14 報告](../../docs/reports/poc-m1-report.zh-TW.md#poc-14codex-queue-投遞到既有-session)。

本次使用 `codex-cli 0.172.0`。`terminal.py` 固定同一個 Homebrew 執行檔；
`queue_once.py` 另保存每次執行檔的 SHA-256。不同安裝或版本必須重新確認 help、
登入及 daemon 身分，不能直接重用本次紀錄。

## 本機環境與執行前同意

先遵守 M1 計畫第 3 節，取得維護者對寫入位置、模型、回合數與終端機操作的同意。
本次 worktree 必須在持久位置 `<home>/projects/agent-council-worktrees/codex-14-poc-14`。
所有專用資料位於這個 worktree 的 `poc/local/poc-14/`，不進版控；
交付後不刪除、不移動，直到 Claude 對新 head 重審並核對完畢：

- `test-repo/`：從既有 `poc/fixtures/test-repo/` 的 Git 追蹤檔案建立的獨立 repo，
  沒有 remote。使用與既有測試 repo 相同的固定作者、日期及初始 commit。
- `codex-home/`：獨立的官方訂閱登入、設定與 native 狀態。不得複製原有憑證。
- `preflight/`、`schema/`：同安裝的版本、help、結束碼與公開 App Server schema。
- `target.json`：由 Writer 一次性 Python 從已保存的 `ready-discovery` native `thread/list` 唯一被測 thread 取得完整 UUID、工作目錄與紀錄位置；另記來源檔與雜湊，再以 `thread/read` 與 READY 回合核對。
- `deliveries/`、`observations/`：每次投遞與唯讀觀察；另保留準備失敗與各案例的判定。

程式不會自動建立登入環境或重建測試 repo。本次設定指定官方 `openai` provider、
`forced_login_method="chatgpt"`、`cli_auth_credentials_store="file"`、
`gpt-6.1-sol`、effort `medium`、read-only、approval never；關閉 apps、plugins、
hooks 與 memories。API key、access-token 變數及主代理身分不傳入子程序。
CLI 仍會使用作業系統暫存目錄及自己的狀態檔；登入、執行模型與 daemon 控制須在已同意範圍內。

## 程式分工

| 程式 | 功能 |
| --- | --- |
| `terminal.py login\|status\|session\|resume` | 維護者在一般終端機執行；固定使用獨立 home 與測試 repo。resume 讀取已確認的原 UUID。 |
| `queue_once.py` | 單次投遞；以每種狀態的專用目錄拒絕覆寫。分開保存 stdout、stderr、實際結束碼與時間；不因結束碼 0 推定開始工作。 |
| `observe.py` | 透過官方 `app-server proxy` 及其 Unix socket 的 WebSocket 協定，只讀取 thread 清單、狀態與回合。可等待 active，或等待指定 ACK 已完成且 thread 為 idle；不 resume thread 或送出回合。 |
| `busy_once.py` | 等待維護者送出忙碌提示；讀到 active 後只投遞一次，再獨立觀察。 |
| `prepare_unloaded.py` | 已退出的原測試 thread 若仍為 idle，以官方 archive 再 unarchive 保留並還原對話，最後確認 notLoaded。 |
| `no_daemon_once.py` | 核對測試 daemon 的 socket、執行檔、版本與雜湊，停止該 daemon；確認不存在後只投遞一次。`--setup-attempt` 只分開保存準備紀錄，不能重送已嘗試的案例。 |
| `observe_rollout.py` | 對指定被測 rollout 使用 rb 唯讀讀取，保存原始副本與觀察摘要。 |
| `assess.py` | 從明確命名的觀察檔離線產生 assessment.json，保留來源相對位置與雜湊。 |
| `test_queue_once.py` | 不啟動 Codex 的離線失敗紀錄測試。 |

狀態與方法 schema 以本次 CLI 的 `app-server generate-json-schema` 產物為準。
每個新子命令先取得同安裝的 `--help`。觀察程式只使用公開的 initialize、
thread/loaded/list、thread/list、thread/read、thread/turns/list；它不是通用 App Server client。

## 紀錄與限制

```text
python3 -B poc/poc-14/test_queue_once.py
python3 -B poc/poc-14/queue_once.py --help
python3 -B poc/poc-14/observe.py --help
```

`python3 -B poc/poc-14/test_assess.py` 另檢查明確觀察與唯讀副本。
以上離線檢查不使用模型，不能當成 queue 能力證據。其他腳本會改動 native 狀態或使用訂閱用量，
不能當作離線測試執行。socket 連線與 daemon 程序管理可能需要主代理沙箱以外、已獲准的主機執行路徑。

`queue_once.py` 的 `--state-evidence` 指向已核對的本機觀察；檔案存在不代表狀態判定正確或仍然新鮮，
由操作者在投遞前核對。`observation.json` 的送達與開始欄位維持 unknown；實際判定另存
`assessment.json`。本次由 `assess.py` 離線產生，必須明確指定那一次觀察檔，
並保存其相對位置與 SHA-256、queue 的開始與結束時間；依對應訊息與完成回合判定，
不以結束碼推定。idle 與 unloaded 在投遞後執行
`observe.py <label> --thread <UUID> --wait-ack <ACK>`，再以
`assess.py <state> --snapshot observations/<label>/snapshot.json` 產生判定。
busy_once.py 已串接上述兩步，等到原工作完成、ACK 回合完成且 thread 為 idle 才保存 busy-after。

服務不存在時，socket 觀察會失敗並照實保留。另以 `observe_rollout.py` 只對被測的 rollout
使用 `open("rb")` 讀取，不啟動 daemon、不 resume、不提交回合、不讀 DB 或憑證，也不寫入被測紀錄。
它在觀察目錄寫出原始位元組副本與 `rollout-read.json`。no_daemon_once.py 在投遞前保存
`observations/no-daemon-before/`，投遞結束至少 10 秒後保存
`observations/no-daemon-final/`，再由 assess.py 比對接收方輸入、task_started／task_complete
計數與 daemon version 的實際結束碼，產生限於該觀察窗的判定。這是程式讀取產物的判定，
不是模型輸出，也不能單獨替代 Claude 讀取原始證據。

每種狀態只投遞一次。timeout 或中斷代表結果待查，不可盲目再送。原始輸出可能含私人路徑、
session ID 與對話內容，只留在指定的持久 worktree。本次是否送達與開始，依每個 assessment
指向的那一份觀察核對；服務不存在案例只能陳述觀察窗內的結果。

2026-11-30 第一次執行的 worktree 在系統暫存目錄，原始證據、專用測試 repo 與 CODEX_HOME
於 2026-12-01 核對時均已不存在，確切遺失時間及原因未知，沒有經過獨立核對，不作為重跑結論依據。
第一次的 assessment.json 是 Writer 以一次性離線 Python 整理手動產生，舊腳本沒有自動產生它；
產物現在已遺失。最後一則 NO-DAEMON 訊息的狀態也已無法檢查，不能說仍保留為可檢查的待送訊息。
