# 有效樣本不足：漏斗＋補樣槓桿（前500）

- as_of：2026-12-03T01:10:00+08:00
- 庫深：daily_quotes 自 20231201（BIAOKE_QUOTE_BACKFILL_START）；中位約522根，無法憑空變出更早柱
- phone_sync：blocked；非買訊

## 為什麼有效 n 不夠

- 近一年前巨量門檻本來就稀 → 有效事件少是設計不是漏跑
- 去重≥5：vol_hits 遠大於 emitted
- 同檔要同時有低位+高位事件才可比 → 嚴閘幾乎沒樣
- 沉澱 0.65× 過寬 → 幾乎全樣 sediment，分流失效
- 新上市／興櫃短柱 → short fail；有興櫃史未接上市是可補的洞

## 怎麼提高有效樣本

- A. 上市短柱接興櫃官方史（不造假）
- B. 掃窗用滿庫深≈520 根（floor 仍用近窗 year_grade／分位）
- C. 去重敏感性：5／3／1 分軌並記，主結論仍報 dedup5
- D. 沉澱改嚴（對近20日中位）才有對照組
- E. 母體可擴到流動性門檻全市場，但市值前500主敘事與流動池分軌
- F. 要 n≫現況：官方回補 20231201 以前日K（TWSE/TPEx）；現腳本預設起點鎖發文日
- G. 波浪練習：從 biaoke_posts／他點名位再抽 TWII／TX／2330 位，往 n≥20 收

## 尚未取得的數據怎麼補

- 短柱上市：stitch emerging_quotes→daily_quotes（本 audit 已量化）
- 興櫃 short：排程補 emerging_quotes 至≥130 開市日
- 更長歷史：另開官方回補 start<20231201（須明確標來源日；與飆大語料窗分開）
- 指數／台積波浪位：挖公開文點價＋index_daily／2330 官方柱對質
- 不准：均價推成本、未收當收、假柱、改買訊

## 槓桿試算（vs baseline）

| lever | events | Δ | ok檔 | low事件 | 同檔低vs高可比 | TE率 |
|---|---:|---:|---:|---:|---:|---:|
| baseline_y250_dedup5 | 1395 | +0 | 517 | 225 | 57 | 0.3962 |
| stitch_em_y250_dedup5 | 1401 | +6 | 518 | 226 | 57 | 0.3939 |
| full_depth_dedup5 | 1389 | -6 | 518 | 157 | 47 | 0.3744 |
| full_depth_dedup3 | 1532 | +137 | 518 | 166 | 47 | 0.3722 |
| full_depth_dedup1 | 2001 | +606 | 518 | 197 | 50 | 0.3771 |
| full_depth_p85_dedup5 | 13316 | +11921 | 518 | 3443 | 372 | 0.3441 |

- baseline short／缺柱需補：13 檔
- 閘：分軌對質；n≥20 且贏該軌現況才談替換；WAVE／phone_sync 仍 blocked

非買訊
