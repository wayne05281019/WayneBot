# 浪位細拆加深・試算日誌
更新：2026-11-29T16:22:39+08:00 Asia/Taipei

| 日 | phase_guess | retr_R | vol |
|---|---|---|---|
| 20260102 | impulse_push | None | w3_blast |
| 20260105 | impulse_push | None | w3_blast |
| 20260106 | impulse_push | None | w3_blast |
| 20260107 | shallow_pull_or_w2_early | 0.045 | turn_on |
| 20260108 | shallow_pull_or_w2_early | 0.069 | turn_on |
| 20260109 | shallow_pull_or_w2_early | 0.092 | mixed |
| 20260112 | shallow_pull_or_w2_early | 0.004 | mixed |
| 20260113 | impulse_push | None | mixed |
| 20260114 | impulse_push | None | mixed |
| 20260115 | shallow_pull_or_w2_early | 0.051 | mixed |

鐵律14／W3／送分題：缺標註W1高與L1L3L5 → 維持 unknown，下一步補細波錨，不准裝填。


## 錨點併入（2026-11-29T16:33:00+08:00）
從 `huang_days` 併 phase／iron／kill；有「兩長夾一短」口語→gimme候選。填入 10/10 日。

## Pass3 對片升錨（2026-11-29T16:53:00+08:00）

| 日 | trough鎖 | peak鎖 | iron14正式 | iron_w3正式 | 就緒 |
|---|---|---|---|---|---|
| 20260102 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False |
| 20260105 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False |
| 20260106 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |
| 20260107 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |
| 20260108 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |
| 20260109 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |
| 20260112 | True | True | pass | pass | True |
| 20260113 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False |
| 20260114 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |
| 20260115 | True | True | insufficient_no_w4 | insufficient_no_w3 | False |

升正式鐵律閘：oral trough／kill 與 proxy W1低對上 **且** oral peak／confirm 與 proxy W1高對上，且代理鐵律已是 pass／fail。
未過閘＝維持 `*_proxy`／`unknown`，不准裝填。
本輪：trough鎖 10/10；peak鎖 7/10；正式就緒 1/10。
下一步：缺 peak 的日子對當日片子／紙圖點補 W1高口播錨；就緒日寫入正式鐵律並擴 chrono。

## Pass3 升錨 v2（2026-11-29T16:54:39+08:00・TWII級confirm≤0.5%）

| 日 | trough | peak | iron14 | iron_w3 | 就緒 | peak理由 |
|---|---|---|---|---|---|---|
| 20260102 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False | — |
| 20260105 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False | — |
| 20260106 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30617.0, 30672.0] |
| 20260107 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30676.0, 30516.0] |
| 20260108 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30663.0, 30458.0] |
| 20260109 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30500.0, 30663.0] |
| 20260112 | True | True | pass | pass | True | confirm近W1高[30593.0, 30676.0, 30681.0] |
| 20260113 | True | False | unknown_need_oral_w1_high | unknown_need_labeled_swings | False | — |
| 20260114 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30995.0] |
| 20260115 | True | True | insufficient_no_w4 | insufficient_no_w3 | False | confirm近W1高[30994.0] |

## 缺 peak 備註（2026-11-29T16:55:28+08:00）

- 20260102：口播 confirm 曾有 29500，對 proxy W1高 29349.8 差約 0.51%（剛過 0.5% 閘）→ 維持 unknown，對片確認後可升
- 20260105：paper confirm 空；需片子釘 W1高
- 20260113：confirm 有 30973 等，對 proxy W1高 30707 差＞0.5%；oral peak=1720 是台積不當 TWII 峰 → 維持 unknown

## 缺峰口播補 v2（2026-11-29T17:06:56+08:00）

| 日 | 結果 | 細節 |
|---|---|---|
| 20260102 | miss | tx_confirm_only_not_twii_w1 | [29500.0] |
| 20260105 | miss | still_missing_oral_twii_peak | None |
| 20260113 | lock | oral_加權 | 30974.0 | insufficient_no_w4 | insufficient_no_w3 | False |

正式就緒：['20260112']（1/10）；peak鎖 8/10
0102＝期指標掌29500→TX-only不准當TWII W1高；0105無加權高→仍缺；0113加權30974已鎖。
