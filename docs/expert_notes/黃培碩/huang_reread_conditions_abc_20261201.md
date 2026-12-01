# 反覆讀片條件協議（三代理收成）

- as_of：2026-12-01T22:01:14+08:00 Asia/Taipei
- phone_sync：blocked；非買訊；不准改黃金買點
- 來源：[結構鐵律 A](bc-6c9e9bd3-7d07-53b5-808d-e8692ebf0f28)＋[過閘量化 B](bc-2f85b6e6-126e-5705-b7bb-747ebc4b444f)＋[省額度停損 C](bc-aac6e2a0-9aa7-59d9-afba-a39be2da51df)

## 對齊目標差

目標＝每天穩健預判（位階＋雙分支＋數字帶＋夜盤／費半／美股）→獨立實力閘過才上話筒。  
現差＝only-chop 洞、TE／點名鏈缺、個股 amp 弱；片子大多已讀，缺條件化對質與補柱。

## A・讀片結構條件（優先前3）

1. **雙分支強制並列（CHOP↔EXTEND）**
2. **次4兩用法分流**（`impulse_done?`）
3. **擴延判定閘**（兩長夾一短／⑤破同軌）
4. CHANNEL-CONFIRM　5. 鐵律硬閘先於路徑　6. 未完淺／走完加深　7. 出生 vs 完整1–5　8. 殺碼＝重定浪

## B・過閘量化條件（讀片必接官方柱）

| id | 片內抽 | 對質窗 | 過閘 | 只重讀不夠 |
|---|---|---|---|---|
| COND-THRUST-EXTEND-GATE | 強推後是否並列再連推＋結構低 | TWII T→T+1 | n≥20；含連推且同向 | 缺完整 OHLC 不能判；miss 要計數 |
| COND-CHOP-VS-V-REGIME | 長震盪觸發條件 | 大底後5／10日路徑類 | n≥20 事件；regime 對類 | PREFER-CHOP＝條件機率非鐵律 |
| COND-PARALLEL-BRANCH-SCORE | 主腳＋備援＋kill | 隔日 OHLC 主／備／雙 miss | n≥20；至少一腳中 | 無事前盲寫凍結＝不算 |
| COND-BOTTOM-PULLBACK-DEPTH | 壓回數字帶／破不破大底 | 大底後首段低 | n≥20 | 無數字先用官方柱算帶 |
| COND-VOL-CAUSE-PAIR | 量階標籤＋浪階 | 量比＋價向 | n≥20 且 used_in_confront | 有寫沒用＝空窗 |
| COND-SYNC-TE-OR-PROXY-LOCK | 電子／TE／費半鏈 | TE 日K；缺則 IXIC+SOX 分桶 | TE 桶 n≥20 不混 proxy | 庫無 TE 讀片長不出柱 |
| COND-PEER-CHAIN-NAMED-BARS | 點名股方向 | 點名股官方 OHLC±1日 | 每鏈 n≥20 | 缺柱＝空窗 |
| COND-STOCK-PATH-AMP-BAND | path＋amp 數字帶 | 該股隔日收／高低 | 個股軌自己 n≥20 | 大盤準≠個股過閘 |

**B 最可能幫過閘前3：** THRUST-EXTEND → STOCK-PATH-AMP → VOL-CAUSE  
**不該靠讀片硬推：** 缺片23天假樣本、捏造 TE／點名柱、為過閘解除 phone_sync／改買訊

## C・值得再讀／立刻停

值得：對準 only-chop；新證據縫；規則未滿≥3＋尺；檢查表有增量；近窗柱已備。  
停：閘滿灌例句；上輪無交付物；洞變缺柱；邊際零；該做融合／落檔時不准插隊。

## 一輪最小交付物

`episode_id`＋台北日｜`rule_key`｜`ruler`（官方開高低收或量窗）｜`gap→next`（補資料／對柱／停收）

## 分工

A 鎖鐵律與停收；B 過閘替換與再生；C 判還讀不讀，柱洞／閘滿改對柱。

## 下一執行序

1. ONLY_CHOP 日套 A1–A3＋COND-THRUST-EXTEND 對官方柱  
2. 有庫補 TE／點名股；無庫標 missing 分桶  
3. 個股 amp 分軌收樣  
4. 全勾閘才談 phone_sync  

非買訊
