# BUG 回報工具 — AI 外掛安裝說明

讓你的 Claude 直接操作內網 BUG 回報工具：

- **企劃**：「幫我回報一個 BUG，截圖在剪貼簿」→ AI 先查有沒有重複、整理成草稿給你確認，你說 OK 才送出；也可以問「我回報的單哪些修好了」，確認後幫你標驗收。
- **程式**：「列出 client 的待修」→ AI 認領、看截圖／log／影片、修完改成已修並寫明改了什麼。跨 client／server 的單，做完自己那邊會留言交接給另一邊。

## 安裝前先確認

1. **BUG 回報伺服器有開**：瀏覽器打開 `http://192.168.165.78:8100` 看得到網頁。打不開就先問架伺服器的人（網址可能換過）。
2. **你在網頁上用的名字**：右上角顯示的那個。外掛要填**一模一樣**的名字，不然「我的單」會對不起來。

## Claude Desktop（企劃建議用這個）

1. 到 [Releases](https://github.com/jijia-Huang/BugReport/releases) 下載最新的 `bugreport.mcpb`，**雙擊**它（或：設定 → 擴充功能 → 把檔案拖進去）。
2. 安裝畫面會問兩個欄位：
   - **BUG 回報伺服器網址**：預設 `http://192.168.165.78:8100`，通常不用改
   - **你的名字**：填網頁上的名字
3. 開一個新對話，輸入「BUG 工具連得上嗎？」—— AI 會呼叫 `overview`，回你伺服器、你的名字、有哪些專案和分類。

> Claude Desktop 的對話視窗**看不了影片**。單子上有影片時，AI 會請你描述影片內容，或請程式用 Claude Code 看。

## Claude Code（程式建議用這個）

需要電腦上有 Node.js 18 以上（`node --version` 確認）。

```
/plugin marketplace add jijia-Huang/BugReport
/plugin install bugreport@jijia-bugreport
/plugin
```

最後一個指令打開外掛管理，在 `bugreport` 底下設定**伺服器網址**和**你的名字**，然後重開 Claude Code。

測試：問「BUG 工具連得上嗎？」。

## 常見問題

| 狀況 | 原因／處理 |
|---|---|
| 「連不到 BUG 回報伺服器」 | 伺服器那台沒開、服務沒跑，或網址換了。先用瀏覽器開網址確認 |
| 「還沒設定你的名字」 | 外掛設定裡的名字沒填。Desktop：設定 → 擴充功能 → BUG 回報工具；Claude Code：`/plugin` |
| `overview` 說「目前沒有任何單記在 X 名下」 | 外掛裡的名字和網頁上的不一樣，改成一樣 |
| 截圖帶不上去 | 對話視窗裡貼的圖 AI 看得到，但傳不進外掛。請先 Win+Shift+S 截圖（留在剪貼簿），再叫 AI「用剪貼簿的截圖送單」；或給它檔案路徑 |
| 認領時說「衝突」 | 別人已經在修這筆，AI 會換下一筆 |

## 外掛能做的事

| 工具 | 做什麼 |
|---|---|
| `overview` | 檢查連線、你的名字、專案與分類、你名下的單數 |
| `search_bugs` | 查單（查重、看我回報的、依分類／狀態／負責人篩） |
| `get_bug` | 看一筆的完整內容，截圖直接顯示、log 直接附內容 |
| `download_attachment` | 把影片或大檔下載到本機 |
| `create_bug` | 送新單（AI 一定先給你看草稿） |
| `add_comment` | 留言、補附件 |
| `my_work` | 程式的待辦：新單＋自己認領中的 |
| `claim_bug` / `release_bug` | 認領／放棄認領 |
| `set_status` | 改狀態（一定要寫原因） |
| `set_categories` / `create_category` | 改分類／新增分類 |

刻意**沒有**的：刪除任何東西、改專案、分類改名或刪除 —— 這些請到網頁上做。

## 維護者

- 伺服器程式：`plugin/server/index.mjs`（Node，零相依）。Claude Code plugin 與 Desktop 擴充套件共用這一份
- 打包 Desktop 擴充套件：`python mcp/build_mcpb.py` → `mcp/dist/bugreport.mcpb`，再上傳到 GitHub Release（`gh release create vX.Y.Z mcp/dist/bugreport.mcpb`）
- 改版時 `plugin/.claude-plugin/plugin.json` 與 `mcpb/manifest.json` 的 `version` 要一起加（打包腳本會檢查）
