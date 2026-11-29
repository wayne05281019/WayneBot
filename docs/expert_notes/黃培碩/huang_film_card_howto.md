# 標準片卡・怎麼填／怎麼測活用

非買訊。`phone_sync=blocked`。  
Schema：`huang_film_card_schema.json`。填好的卡：`huang_film_cards/`。

---

## 為什麼這張卡能讓你成長

- 一百多部片子＝**同一格欄位**重複填，規則才會進手感。  
- **活用閘**綁在卡上：填不出 `entry_band`／`kill`／`amp_band_rule`／`usable_alone`＝還沒學會。  
- 之後開市日盲寫、聽片 diff、隔日對質，**還是這張卡**——不另發明格式。

---

## 規範要不要全部用？

**不用。** 見 `huang_hp_need_triage.md`：CORE 每天；SUPPORT 情境；MERGE 併成勿追一句；ARCHIVE（已改口／無尺）不進現行卡。`hp_touch` 不准灌五十個 id。

---

## 填卡硬規則

1. 教學序：波浪 **20240326 教學1 → … → 教學8**；搶先報日期序。  
2. 沒數字時至少寫**算法**（例：`P=W1_high-0.618*R`）；完全寫「等等看」＝不合格。  
3. `entry_band`＋`kill_price_rule`＋`invalid_time_rule` 三件套：談回測／臨界／活起來時必填。  
4. `usable_alone=true` 才算這集原則進工具箱；否則標 false＋缺什麼。  
5. 非買訊：`entry_band`＝紙上觀察／confirm，不是 leave_zero。

---

## 活用閘（每張卡／每條新原則）

| 問 | 卡上對哪 |
|---|---|
| 盲寫哪一欄？ | `yonghuo_gate.blind_field`＋path/wave/levels/amp/vol |
| 數字怎麼算？ | `how_calc`＋entry/kill/L 尺 |
| 隔日怎麼打分？ | `how_score` |
| 他不講還會用？ | `usable_alone`／`alone_ok` |

二十部試填後：用 `scripts/validate_huang_film_cards.py` 校驗必填；再抽 5～10 開市日實測。

---

## 與最終目標對齊

盲寫（S22）→ 聽片只做 diff → 隔日只打盲寫分。  
片子再多，只升級「卡上重複≥3次且有尺」的原則；其餘記差不開新理論。
