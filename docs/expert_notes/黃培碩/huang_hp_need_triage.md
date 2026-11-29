# HP 規範需求篩（2026-11-29）— 不是五十條都要同等背

非買訊。`phone_sync=blocked`。  
使用者問：之前定下的幾十則，**是不是都需要？**  
答：**不用全部同等用力。** 標準卡／盲寫只強制 **CORE**；情境命中才抓 **SUPPORT**；其餘 **MERGE 進 CORE** 或 **ARCHIVE**。

最終目標＝獨立盲寫＋對質。規範太多會害你填卡失焦；太少會漏鐵律。以下是篩完結果。

---

## 結論（先看這）

| 層 | 要不要 | 數量感 | 標準卡怎麼用 |
|---|---|---|---|
| **CORE** | **要，每天／每片** | ~15 | `hp_touch` 至少碰到相關 CORE；缺鐵律／W1／帶／量＝卡不合格 |
| **SUPPORT** | **情境要** | ~12 | 有美股鏈／做頭／通道／假跌破才勾 |
| **MERGE** | **不必獨立背** | ~15 | 併進「勿追／雙分支／落底節奏」三句 |
| **ARCHIVE** | **不需要當現行規則** | ~4 | 已改口／無教學錨／pending 未量化 |

五十條裡：**真正每天要活的 ≈ CORE+當日 SUPPORT，大約十五～二十二條**；不是五十全開。

---

## CORE（必留・標準卡主幹）

| id | 為什麼要 |
|---|---|
| HP-NEST-135-5_24-3 | 巢狀定義；沒它不會定浪 |
| HP-TEACH-14-NO-OVERLAP | 鐵律一 |
| HP-WAVE3-NOT-SHORTEST | 鐵律二 |
| HP-TEACH-LOCK-W1-FIRST | 第1怎麼訂 |
| HP-TEACH-W2-SWEET-TO-W3／HP-RETRACE-052-TO-0618 | W2 甜蜜→W3（可併視為一條尺） |
| HP-TEACH-RETEST-SUB4 | 次4兩用法 |
| HP-TEACH-GIMME-ENTRY-BAND | 臨界必有價帶（含送分題） |
| HP-TEACH-WAKEUP-5UP | 活起來篩選 |
| HP-TEACH-NONCONTIG | 非連續切段 |
| HP-TEACH-SHALLOW-TIL-DONE | 未完淺／完加深 |
| HP-TEACH-VOL-CAUSE＋VOL-33／W3-BLAST／W5-LT-W3／B-WEAK／SUB4-DRY | 量×浪階（可當「量剖面一組」） |
| HP-CHANNEL-CONFIRM | 破軌才確認段落／擴延 |
| HP-PARALLEL-BRANCHES | 雙分支（作業形） |
| HP-KEY-MULTI-EVIDENCE | 大盤多面向＋可脫鉤 |
| HP-ADMIT-RETRACT | 改口紀律（流程 CORE） |

**卡上壓縮口訣（8 格）：** 巢狀｜1–4｜W3｜W1類｜W2帶／次4帶｜量剖面｜雙分支｜多面向。

---

## SUPPORT（情境才要）

| id | 何時才抓 |
|---|---|
| HP-US-TW-PEER-CHAIN／HP-US-TARGET-LINK | 當日有美股／費半／點名鏈 |
| HP-STOCK-DIVERGE／HP-STOCK-335-FINISH | 點名個股 |
| HP-ABC-NOT-5DOWN／HP-MARKET-5TH-DOWN／HP-TSMC-STILL-3-FOOT | 下跌段＋龍頭／大盤是否脫鉤 |
| HP-5TH-EXTEND-RISK／HP-5TH-DONT-PANIC-SELL | 已在第5上或下 |
| HP-FALSE-BREAK-OR-RETEST／HP-RETEST-STAND-BUY-IF-NOT-IMPULSE／HP-FALSE-BREAK-MICRO | 刺椅／假破／非推動下 |
| HP-CORRECT-3-OR-5 | 大拉回要選 3 或 5 段時 |
| HP-5MICRO-UP-BULLISH | 細波五上出生候選（併 wakeup 亦可） |

---

## MERGE（不必當獨立規範背・併句）

這些**方向對**，但和 CORE 重複「勿追／等拉回／別節奏亂」——標準卡用一句 **`no_chase_rule`** 覆蓋即可：

- HP-PRESSURE-NO-CHASE  
- HP-DONT-CHASE-THEN-PULL  
- HP-WAIT-PULLBACK-FULL（刪「全進」→改 observe）  
- HP-REBOUND-DAY-NO-CHASE  
- HP-DIP-NO-CHASE  
- HP-APPETIZER-THEN-BIG  
- HP-PREFER-CHOP  
- HP-CAUTIOUS-OPTIMISM  
- HP-BOTTOM-STILL-PULLBACK（節奏句；技術尺已在次4／W2）  
- HP-HUIMAQIANG-BRANCH → 併 PARALLEL-BRANCHES  
- HP-DONT-KILL-THEN-CHASE → 併調節／節奏  

**合併後口訣：** 強後勿追、等帶才觀察、落底不 V 追、雙分支寫逃殺／回馬槍。

---

## ARCHIVE（現行不需要・保留歷史）

| id | 原因 |
|---|---|
| HP-NO-SECOND-FOOT | 已 retract |
| HP-SECOND-FOOT-NOW | TWII 已 retract；勿當鐵律 |
| HP-7-NEEDS-9 | 無教學錨、n 少；未能量化前不當 CORE |
| HP-RELAY-FLAT-WEAK | `quant_pending`；無尺先不進卡 |

可留在 JSON 當歷史，但 **`need_tier=archive`**，填卡／盲寫預設不碰。

---

## 對「學一百多部片子」的含義

1. 每片 `hp_touch`：**優先標 CORE**；命中才加 SUPPORT。  
2. 不准為了塞滿五十 id 而灌卡。  
3. 新片若只重複 MERGE 類「勿追」→ **不開新 HP**，只打 `no_chase` 勾選。  
4. 唯有 CORE／SUPPORT 上「新數字尺且≥3 集」才升級原則帳。

---

## 已改標準卡

Schema 增：`hp_core_min` 建議清單；`need_tier` 寫入原則帳。  
填卡校驗：至少 1 個 CORE id（教學結構片）或明示 `phase=other` 的流程片例外。


---

## 使用者確認（2026-11-29T16:16:05+08:00 Asia/Taipei）

大盤×台積不一致時：**用預設**——兩邊都寫；鏡射當起點；權值更深／通道未破才升權「大盤脫鉤五段跌」；不准只認一邊。
