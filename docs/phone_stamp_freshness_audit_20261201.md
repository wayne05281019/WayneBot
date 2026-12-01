# 話筒圖文「查詢當下最新」稽核（2026-12-01）

Asia/Taipei。過期＝Bug。本表供旁線除錯；黃培碩練習軌 `phone_sync=blocked` 不在此改。

## 實例對照（2026-12-01 早上按飆大遠窗）

| 欄 | 圖上（舊） | 應顯示（真數） | 判定 |
|---|---|---|---|
| 費半 | 11/27收盤 9,187 (+4.69% / +412) | 11/30收盤 ≈9,439（vs 11/27 ≈+2.74% / +252；Yahoo ^SOX） | 過期 |
| 台指電子盤 | 11/30盤中 41,334（查詢當下16:00） | 11/30夜收（夜盤已於 05:00 結束；非盤中；價走官方夜盤收／CRefPrice 漲幅） | 假盤中＋舊價 |
| 加權 | 11/30收盤 41,120 (+4.61%) | 11/30收盤 41,119.55（證交所 MI；圖上可） | OK |

根因：飆大 `_fresh_biaoke_far_kit`／活畫失敗 fallback **只核加權 as_of**，可把 11/30 16:00 已畫好的遠窗（當時費半尚未有 11/30 美股收、夜盤仍盤中）在隔晨當現況送出；流水線記憶在庫內費半也停舊日時會雙雙 match。

## 已修（本 PR）

- `teach_stored_kit_fresh_for_phone`：假盤中旗／費半落後 `expected_us_print_session`／tip 不同口 → 不准直送
- 飆大新鮮檔＋fallback 改走上述閘
- tip 過期判定＋流水線／kit 記憶快取同閘
- preflight：費半落後期望日 → Yahoo 併入＋`sox_asof_behind_expected` 硬擋

## 按鍵稽核清單（高風險過期點）

| # | 入口 | 資料來源 | 刷新觸發 | 失敗時沉默沿用舊圖？ | 建議／狀態 |
|---|---|---|---|---|---|
| 1 | 飆大空白→遠窗 | paint far；SOX Yahoo；TX night；TWII 官方 | 按鍵；存檔 20 分直送 | **曾會**（只核 TW asof） | **已修** tip／期望日閘 |
| 2 | 波浪位階→遠／近／超近 | trio pipeline 01–08 | 按鍵；pipe/kit mem TTL | tip 同口可直送；雙舊時曾漏 | **已修** mem／kit 期望日 |
| 3 | 大盤頁環境文＋夜盤一句 | `format_sox_tx_te_night_oneline`；US overnight | 開頁／排程 | 缺真數省略段 | **已修**：費半落後 `expected_us_print_session` 則省略％；走 `refresh_us_for_market_page` |
| 4 | 查股高低卡／介紹圖 | 官方日K＋MIS 盤中疊 | 打代號；paint lock | 逾時可能少圖，不應送舊卡 | 維持；盤中 asof 已有 live 旗 |
| 5 | 海選各桶標題 asof | screen cache／fuse_end | 06:30／按海選 | cache 舊 asof 曾誤 skip | 已有 asof lag reissue；持續盯 |
| 6 | 洞燭先機 | 法人佔比日表 | 按鍵／盤後 | 無日則不畫假％ | OK；不准混飆大 |
| 7 | 資金／產業圖 | 共用標籤快取 | 查股圖下／資金鈕 | 標籤過期只換字 | 標籤統一換 |
| 8 | 興櫃 | emerging_quotes | 按鍵／下午 tick | 缺報價等／明講 | 近期 wait 路徑 |
| 9 | 連買／當沖／隔日沖 | 桶名單＋官方收 enrich | 按鍵／cache ready | 空名單明講 | OK |
| 10 | 勝率買點＋大量圖 | 06:30 名單＋每檔 vol chart | 開市日必寄 | GHA 不算寄；Render 真寄 | 休市 skip 勿擋開市 |
| 11 | AI倉（若仍有圖文） | 假錢對照 | 盤後／按鍵 | 無圖則文字 | 非買訊 |
| 12 | 早報相關 stamp | pipeline_runs／screen | 06:30 | 假 success 曾擋重寄 | 已鎖 skip 規則 |

未修完項：海選 cache 與興櫃報價逾時文案持續回歸即可。大盤頁費半一句已對齊期望美股日（本批）。

## Cursor 軟體問價（同日補）

根因：雲端／本機 agent 讀的 `data/wayne_market.db` ≠ Render 永久碟；例如 2330 本機曾停在 11/26，Cursor 對話會報舊收。

編碼：`agent_quote_truth.heal_stock_official`＋`format_quote_zh`；AGENTS §4 鎖死「先補洞再報價」。話筒圖文閘與 Cursor 問價閘分開入口、同一條「過期＝Bug」。
