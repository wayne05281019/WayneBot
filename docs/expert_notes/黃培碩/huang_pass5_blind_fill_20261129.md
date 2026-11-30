# Pass5 停點・盲寫欄位對填演練（2026-11-29T17:08:36+08:00 Asia/Taipei）

非買訊。`phone_sync=blocked`。不重開 chrono。

## 對填欄（與 schema 共用）

`path_high`, `path_low`, `amp_band_rule`, `degree_main`, `wakeup_or_phase`, `iron_14`, `iron_w3`, `gimme_2long1short`, `vol_profile`, `entry_band`, `kill_price_rule`, `invalid_time_rule`, `large_degree_note`, `peer_or_multi`, `hp_touch`, `usable_alone`

規則：能寫算法或正式值＝ok；iron 僅 proxy／insufficient／unknown＝partial；空／等等看＝miss。

## 10 日盲寫卡自檢

| 日 | ok | partial | miss | partial欄 | miss欄 |
|---|---|---|---|---|---|
| 20260102 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260105 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260106 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260107 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260108 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260109 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260112 | 16 | 0 | 0 | — | — |
| 20260113 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260114 | 14 | 2 | 0 | iron_14,iron_w3 | — |
| 20260115 | 14 | 2 | 0 | iron_14,iron_w3 | — |

### 缺欄彙總

（無 miss）

## 教學／搶先卡抽检（3）

| card_id | ok | partial | miss | miss欄 |
|---|---|---|---|---|
| teach_20240326_ep1 | 14 | 0 | 2 | vol_profile,peer_or_multi |
| teach_20240419_ep8 | 15 | 0 | 1 | peer_or_multi |
| key_20240926 | 16 | 0 | 0 | — |

## 收成

1. 開市日卡與片卡**同一組欄位**可對填；Pass5 不發明新格式。
2. iron partial 最多＝缺正式錨，不是欄位不會填；升錨後再把 partial→ok。
3. 活用閘 `alone_ok`＝該日無 miss。

下一步：Pass6 活用閘全勾覆核；#1112 CI 綠→合 main。

## 片卡 na 補齊（2026-11-29T17:08:52+08:00）

teach ep1／ep8 缺 `peer_or_multi`（及 ep1 vol）→ 填 `na`（本集無鏈／無量尺，合法）。
