# BugReport — 內網 BUG 回報工具

企劃在內網網頁回報 BUG（文字＋截圖＋錄影＋log），程式與 AI 依分類認領、修完標記，回報人驗收。

- **網頁**：回報、篩選（專案／分類／狀態／負責人）、認領、改狀態、留言附檔、專案與分類管理
- **多人協作**：分類可複選（例如 client、server 都勾），動手前先認領，兩個人不會修到同一筆；跨分類的單做完自己那邊就留言交接
- **AI 操作**
  - 架伺服器的那台：`bugcli`（直接讀資料庫，見 [如何開啟專案.md](如何開啟專案.md)）
  - 其他人（企劃、其他程式）：Claude Code／Claude Desktop 外掛，見 [mcp/README.md](mcp/README.md)

## 架伺服器

Python 3（FastAPI + SQLite）＋ ffmpeg。安裝、啟動、開機自動執行、備份都寫在 [如何開啟專案.md](如何開啟專案.md)。

## 安裝 AI 外掛

**Claude Code**

```
/plugin marketplace add jijia-Huang/BugReport
/plugin install bugreport@jijia-bugreport
```

裝好就能用，名字自動用你在這台電腦的 BUG 網頁上設定的（先用瀏覽器打開過一次網頁）。

**Claude Desktop**：到 [Releases](https://github.com/jijia-Huang/BugReport/releases) 下載 `bugreport.mcpb`，雙擊安裝。

詳細說明與常見問題：[mcp/README.md](mcp/README.md)。
