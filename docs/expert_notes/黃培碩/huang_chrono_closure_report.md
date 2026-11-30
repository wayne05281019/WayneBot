# 黃培碩chrono 結案報告・成長軌跡（進行中稿）

更新：2026-11-29 12:18 Asia/Taipei
非買訊。目標：波浪理論＋驗證；大盤＋個股隔日預估覆盤；資料夠→量化→推演；過閘換編碼。

> **完成定義：** Drive 自 2026-01-02 起開市日全日序關完＋`huang_daily_audit.py` 全綠＋分數板／個股總帳／vnext 齊＋本報告定稿。

## 1. 總覽（截至目前）

- 已對質開市日 n＝**87**（起點 20260102）
- 大盤方向 hit：87/87
- 大盤幅度 hit：82/87
- W20：path 1.00／wave 1.00／amp 1.00／嚴格全中 1.00
- 個股列數：179；path≈0.6368715083798883；amp≈0.4860335195530726
- 閘門狀態：`collecting_n20_plus_stock_needs_lift`

## 2. 每日成長軌跡（對質日）

| 日 | 對質日 | path | wave | amp | levels | 成長／失敗碼 |
|---|---|---|---|---|---|---|
| 20260102 | 20260105 | hit | hit | skew | hit | AMP_UNDERSHOOT_UPSIDE；0105 片尚未讀（下一輪 absorb）；官方柱已證推升續表態。交叉：我高機率方向＝他易漲難跌；我幅度偏保守＝成長點。 |
| 20260105 | 20260106 | hit | hit | hit | hit | BREADTH_NOT_FROZEN；0106片未讀；官方柱續推吻合易漲難跌。幅度帶對上＝AMP課有效。出場學（元金）待對個股柱另軌。 |
| 20260106 | 20260107 | hit | hit | hit | hit | —；0107片未讀；官方柱＝高檔微拉仍持結構，吻合「細微拉回無所謂／選股優先」。 |
| 20260107 | 20260108 | hit | hit | hit | hit | —；0108片未讀；官方柱吻合高檔震盪／休息。 |
| 20260108 | 20260109 | hit | hit | hit | hit | —；0109片已讀：延續高檔震盪＋還有高點；記憶體暫休為個股節奏。 |
| 20260109 | 20260112 | hit | hit | hit | hit | MEMORY_REST_THEN_RESUME；0109口播記憶體暫休＋大盤仍有高點：0112指數溫過、廣度轉強、華邦由-9.9%翻+4.3%＝休整後續表態樣本。 |
| 20260112 | 20260113 | hit | hit | hit | skew | TSMC_GATE_NEXTDAY_BREAK；指數過高＋台積未過＝當日假突破候選；隔日台積一過就要改口，不准把當日閘鎖死到下一日。 |
| 20260113 | 20260114 | hit | hit | hit | hit | W5_END_NEEDS_STRUCTURE；衝高大幅拉回翌日可續強（廣度翻正）；第五波結束判斷要等結構確認，不准當日急殺就鎖死結束。 |
| 20260114 | 20260115 | hit | hit | hit | hit | W5_SLOW_GRIND；第五波出後翌日可溫消化；台積平高未破＝續觀緩步，不准急判結束。 |
| 20260115 | 20260116 | hit | hit | hit | hit | EARNINGS_TSMC_DIR_GATE；法說閘＝隔日台積方向優先於廣度；廣度弱仍可指數強（台積權重）。 |
| 20260116 | 20260119 | hit | hit | hit | hit | GATE_PASS_KEEP_W5；閘過後週末開再續推；選股優先於指數拒高。 |
| 20260119 | 20260120 | hit | hit | hit | hit | FOMO_BREADTH_DIVERGE；FOMO日廣度可弱於指數；預估仍以結構帶為準。 |
| 20260120 | 20260121 | hit | hit | hit | hit | MEMORY_CHOP_INDEX_BAND；記憶體大震日指數可跟弱但仍落在結構帶；出關日另盯個股。 |
| 20260121 | 20260122 | hit | hit | hit | hit | BLACK_BAR_FORK_KEEP_BAND；大黑棒日仍維持雙分支；高機率＝未確認結束＋震盪／反彈帶。 |
| 20260122 | 20260123 | hit | hit | hit | hit | ABSENT_OPEN_CARRY_FORK；absent_open 沿用前窗雙分支＋官方柱即可計分。 |
| 20260123 | 20260126 | hit | hit | hit | hit | W5OF5_WEEKEND_CHOP_BAND；創高末日候選仍用震盪帶；深回支留低機率。 |
| 20260126 | 20260127 | hit | hit | hit | hit | SYNC_HIGH_TSMC_OHLC_KEEP_GRIND；同步創高後仍用盤堅續推帶；台積走低≠結構破。 |
| 20260127 | 20260128 | hit | hit | hit | hit | MEMORY_DIVERGE_INDEX_GRIND；記憶體分歧日指數仍可盤堅續推。 |
| 20260128 | 20260129 | hit | hit | hit | hit | FRENZY_DAY_KEEP_EXTEND_BAND；資金瘋日隔日拉回仍用擴延震盪帶。 |
| 20260129 | 20260130 | hit | hit | miss | hit | POST_FRENZY_D2_WIDEN_FLOOR；瘋狗浪後第二日拉回要加深帶底（或用 deep_pull 作高機率下緣）。 |
| 20260130 | 20260202 | hit | hit | hit | hit | CRITICAL_K_WEEKEND_WIDE_FLOOR；臨界黑棒週末後續拉：高機率下緣必須加寬。 |
| 20260202 | 20260203 | hit | hit | miss | hit | POST_BREAK_BOUNCE_WIDEN_CAP；破線後日若高機率是反彈，上緣也要加寬（約+3%）。 |
| 20260203 | 20260204 | hit | hit | hit | hit | STOCK_REST_USE_CHOP；個股滿足暫休語→隔日用chop中性帶，勿偏空單邊。 |
| 20260204 | 20260205 | hit | hit | hit | hit | CHOP_INTO_NY_KEEP_BAND,MEMORY_SYNC_REST_WIDEN_FLOOR；口播鎖震盪／年前勿追高；隔日官方拉回落帶內。群創／華邦整理命中；南亞科同步整理但拉更深→記憶體連動整理下緣要加寬。 |
| 20260205 | 20260206 | hit | hit | hit | hit | CRITICAL_K_DOWNTILT_CHOP,MEMORY_SYNC_REST_WIDEN_FLOOR；關鍵K後偏下震盪隔日可近乎平盤消化；記憶體同步整理下緣加寬（-9%）續用。 |
| 20260206 | 20260209 | hit | hit | hit | hit | CRITICAL_K_DOWNTILT_CHOP,MEMORY_SYNC_REST_WIDEN_FLOOR；新低下影後反抽加寬上緣成立。2344 週一近漲停對「賣點／整理」期望＝假日跳空例外：rest 期望遇跳空爆漲改記 path miss，不准事後改成追高買訊。 |
| 20260209 | 20260210 | hit | hit | miss | hit | CRITICAL_K_DOWNTILT_CHOP,MEMORY_SYNC_REST_WIDEN_FLOOR；震盪口播下仍可連兩日強攻破帶上緣（33307>33200）→WIDE_CHOP 上緣要再加寬或把「強攻日」低機率帶寫清。path 仍可 hit（震盪／勿追高語不 |
| 20260210 | 20260211 | hit | hit | hit | hit | CRITICAL_K_DOWNTILT_CHOP,MEMORY_SYNC_REST_WIDEN_FLOOR；年前現金偏好是操作姿態，隔日柱仍可續推；上緣加寬課續用。 |
| 20260211 | 20260223 | hit | hit | hit | hit | CRITICAL_K_DOWNTILT_CHOP,MEMORY_SYNC_REST_WIDEN_FLOOR；封關創新高仍口播震盪；假期後對質跳過無TX的0222。 |
| 20260223 | 20260224 | hit | hit | hit | hit | HOLIDAY_TURN_DAY1_ATH_CHOP,MICRO5_DONE_NO_CHASE；開紅創高＋細微五波完成≠主升鎖死；量縮價漲要更省慎選股。 |
| 20260224 | 20260225 | hit | hit | hit | hit | TSMC_CATCHUP_REOPEN_PUSH,ADMIT_WRONG_CONTINUE；台積位階落後補上可改寫大盤細微結束假設。 |
| 20260225 | 20260226 | hit | hit | hit | hit | FAST_RISE_WANT_PULL,NEED_TWO_MORE_PUSH；連漲過快時高機率仍要兩推，但路徑允許淺回消化。 |
| 20260226 | 20260302 | hit | hit | hit | hit | ATH_CHOP_AFTER_7UP,STEEP_BUT_CHOPPY_LOWER_RISK；連漲後高檔震盪休息可對上淺回日；推動段未宣告結束。 |
| 20260302 | 20260303 | hit | hit | hit | hit | GOOD_NEWS_NO_RISE_WARN,GAP_DOWN_RECOVER_REL_STRONG；利多不漲＋ADR錯優先於地緣；拉回日可對淺帶。 |
| 20260303 | 20260304 | hit | hit | hit | hit | WEAK_CLOSE_AFTER_GAP_UP_RALLY,AVOID_DOWN_FIRST_AFTER_TURN；開低拉高若尾弱→修正機率升；轉折後先避下跌。 |
| 20260304 | 20260305 | hit | hit | hit | hit | AVOID_DROP_THEN_OPPORTUNITY,MICRO_END_NOT_ENTRY；大拉回中允許短反彈；細微結束不立刻當買點。 |
| 20260305 | 20260306 | hit | hit | hit | hit | VIOLENT_BOUNCE_NOT_V_LOCK,CHOP_FIRST_AFTER_BOUNCE；暴力反彈後先進震盪；早盤強彈不是買點。 |
| 20260306 | 20260309 | hit | hit | hit | hit | CHOP_THEN_WEEK_SHOWDOWN,SKIP_WEEKEND_CONFRONT；震盪週末後對決可對大跌日；跳過無開市。 |
| 20260309 | 20260310 | hit | hit | hit | hit | CRASH_SUPPORT_SEEK,NO_IMMEDIATE_V_AFTER_CRASH,PICK_BOTTOM_PUSH_STOCKS；崩跌日後高機率帶應含支撐反彈修復；勿把V鎖當高機率。 |
| 20260310 | 20260311 | hit | hit | hit | hit | —；崩跌滿足後高機率帶應容許續彈偏多；勿把純震盪寫太窄。 |
| 20260311 | 20260312 | hit | hit | hit | hit | —；強彈後高機率應寫區間震盪可回檔；勿把續攻當高機率。 |
| 20260312 | 20260313 | hit | hit | hit | hit | —；大整理期高機率帶應加寬含來回；勿預期單邊。 |
| 20260313 | 20260316 | hit | hit | hit | hit | —；週末跳過；長震盪期高機率帶維持加寬。 |
| 20260316 | 20260317 | hit | hit | hit | hit | —；長震盪高機率維持加寬帶；細波點僅參考。 |
| 20260317 | 20260318 | hit | hit | hit | hit | —；橫台高機率帶應含略測上緣；勿把壓回寫成唯一高機率。 |
| 20260318 | 20260319 | hit | hit | hit | hit | —；結算強彈後高機率應含壓回分支；勿把續攻當唯一。 |
| 20260319 | 20260320 | hit | hit | hit | hit | —；財報利多漲不動後高機率偏下震盪；勿當趨勢翻空破底。 |
| 20260320 | 20260323 | hit | hit | hit | hit | —；財報待機後高機率帶應容許續偏下；週末跳過。 |
| 20260323 | 20260324 | hit | hit | hit | hit | —；分叉日高機率帶應含31529上下觀察；勿鎖死C。 |
| 20260324 | 20260325 | hit | hit | hit | hit | —；分叉日高機率維持觀察帶；反彈≠B鎖死。 |
| 20260325 | 20260326 | hit | hit | hit | hit | —；absent_open 沿用前窗雙分支＋官方柱即可計分。 |
| 20260326 | 20260327 | hit | hit | hit | hit | —；absent_open 沿用前窗雙分支＋官方柱即可計分。 |
| 20260327 | 20260330 | hit | hit | hit | hit | —；週末跳過；absent_open 仍計分。 |
| 20260330 | 20260331 | hit | hit | hit | hit | —；absent_open 沿用前窗雙分支＋官方柱即可計分。 |
| 20260331 | 20260401 | hit | hit | hit | hit | —；absent_open 沿用前窗雙分支＋官方柱即可計分。 |
| 20260401 | 20260402 | hit | hit | hit | hit | —；WAIT_PULL_AFTER_GAP：區長首日開太高→隔日拉回帶內＝命中；MEMORY 穿頭破底仍整理。 |
| 20260402 | 20260407 | hit | hit | hit | hit | —；WAIT_PULL_AFTER_GAP 驗證：跳太高翌日深壓回。SKIP_HOLIDAY_CONFRONT→0407。 |
| 20260406 | 20260408 | hit | hit | hit | hit | —；缺片＋假日重柱仍對下一真柱 |
| 20260407 | 20260408 | hit | hit | miss | hit | —；HOLIDAY_REOPEN：假後區長＋大震盪並存 |
| 20260408 | 20260409 | hit | hit | hit | hit | —；AMP_WIDEN_AFTER_MISS：V字C區長上緣加到36000 |
| 20260409 | 20260410 | hit | hit | hit | hit | —；加寬帶續用 |
| 20260410 | 20260413 | hit | hit | hit | hit | —；前高附近雙分支＋週末跳過 |
| 20260413 | 20260414 | hit | hit | hit | hit | —；過高非核心 |
| 20260414 | 20260415 | hit | hit | hit | hit | —；過高非核心 |
| 20260415 | 20260416 | hit | hit | hit | hit | —；過高後續用加寬帶 |
| 20260416 | 20260417 | hit | hit | hit | hit | —；推升口述下隔日淺回仍落帶內 |
| 20260417 | 20260420 | hit | hit | hit | hit | —；推升黑K後週末對質仍落帶 |
| 20260420 | 20260421 | hit | hit | hit | hit | —；假突破語隔日續推仍用加寬帶 |
| 20260421 | 20260422 | hit | hit | hit | hit | —；大級標另帳；隔日續推仍落帶 |
| 20260422 | 20260423 | hit | hit | hit | hit | —；指數創高台積休息；隔日雙分支＋大級上40000／下35579 |
| 20260423 | 20260424 | hit | hit | hit | hit | —；無片開市；沿用前窗雙分支＋大級；對質0424 |
| 20260424 | 20260427 | hit | hit | hit | hit | —；假突破語隔日續創高仍用加寬帶 |
| 20260427 | 20260428 | hit | hit | hit | hit | —；創高後淺回落帶 |
| 20260428 | 20260429 | hit | hit | hit | hit | —；問能推到哪→大級標對質 |
| 20260429 | 20260430 | hit | hit | hit | hit | —；問高點後續拉仍落帶 |
| 20260430 | 20260504 | hit | hit | hit | hit | —；連假後再攻落帶；大級42000仍追 |
| 20260504 | 20260505 | hit | hit | hit | hit | —；連假後再攻；雙分支→0505＋大級43000 |
| 20260505 | 20260506 | hit | hit | hit | hit | —；缺片開市；沿用前窗→0506 |
| 20260506 | 20260507 | hit | hit | hit | hit | —；缺片開市；沿用前窗→0507 |
| 20260507 | 20260508 | hit | hit | hit | hit | —；過高後淺回落帶 |
| 20260508 | 20260511 | hit | hit | hit | hit | —；週末後震盪落帶 |
| 20260511 | 20260512 | hit | hit | hit | hit | —；段落關注下震盪落帶 |
| 20260512 | 20260513 | hit | hit | hit | hit | —；擴延關注；雙分支→0513＋大級 |
| 20260513 | 20260514 | hit | hit | hit | hit | —；震盪後拉回落帶 |
| 20260514 | 20260515 | hit | hit | hit | hit | —；再接落帶 |
| 20260515 | 20260518 | hit | hit | hit | hit | —；週末後震盪 |
| 20260518 | 20260519 | hit | hit | hit | hit | —；週末後續 |

## 3. 規則進化（滾動課）

- `AMP_UNDERSHOOT_UPSIDE` ← 首次／出現於 20260102
- `BREADTH_NOT_FROZEN` ← 首次／出現於 20260105
- `MEMORY_REST_THEN_RESUME` ← 首次／出現於 20260109
- `TSMC_GATE_NEXTDAY_BREAK` ← 首次／出現於 20260112
- `W5_END_NEEDS_STRUCTURE` ← 首次／出現於 20260113
- `W5_SLOW_GRIND` ← 首次／出現於 20260114
- `EARNINGS_TSMC_DIR_GATE` ← 首次／出現於 20260115
- `GATE_PASS_KEEP_W5` ← 首次／出現於 20260116
- `FOMO_BREADTH_DIVERGE` ← 首次／出現於 20260119
- `MEMORY_CHOP_INDEX_BAND` ← 首次／出現於 20260120
- `BLACK_BAR_FORK_KEEP_BAND` ← 首次／出現於 20260121
- `ABSENT_OPEN_CARRY_FORK` ← 首次／出現於 20260122
- `W5OF5_WEEKEND_CHOP_BAND` ← 首次／出現於 20260123
- `SYNC_HIGH_TSMC_OHLC_KEEP_GRIND` ← 首次／出現於 20260126
- `MEMORY_DIVERGE_INDEX_GRIND` ← 首次／出現於 20260127
- `FRENZY_DAY_KEEP_EXTEND_BAND` ← 首次／出現於 20260128
- `POST_FRENZY_D2_WIDEN_FLOOR` ← 首次／出現於 20260129
- `CRITICAL_K_WEEKEND_WIDE_FLOOR` ← 首次／出現於 20260130
- `POST_BREAK_BOUNCE_WIDEN_CAP` ← 首次／出現於 20260202
- `STOCK_REST_USE_CHOP` ← 首次／出現於 20260203
- `CHOP_INTO_NY_KEEP_BAND` ← 首次／出現於 20260204
- `MEMORY_SYNC_REST_WIDEN_FLOOR` ← 首次／出現於 20260204, 20260205, 20260206, 20260209, 20260210, 20260211
- `CRITICAL_K_DOWNTILT_CHOP` ← 首次／出現於 20260205, 20260206, 20260209, 20260210, 20260211
- `HOLIDAY_TURN_DAY1_ATH_CHOP` ← 首次／出現於 20260223
- `MICRO5_DONE_NO_CHASE` ← 首次／出現於 20260223
- `TSMC_CATCHUP_REOPEN_PUSH` ← 首次／出現於 20260224
- `ADMIT_WRONG_CONTINUE` ← 首次／出現於 20260224
- `FAST_RISE_WANT_PULL` ← 首次／出現於 20260225
- `NEED_TWO_MORE_PUSH` ← 首次／出現於 20260225
- `ATH_CHOP_AFTER_7UP` ← 首次／出現於 20260226
- `STEEP_BUT_CHOPPY_LOWER_RISK` ← 首次／出現於 20260226
- `GOOD_NEWS_NO_RISE_WARN` ← 首次／出現於 20260302
- `GAP_DOWN_RECOVER_REL_STRONG` ← 首次／出現於 20260302
- `WEAK_CLOSE_AFTER_GAP_UP_RALLY` ← 首次／出現於 20260303
- `AVOID_DOWN_FIRST_AFTER_TURN` ← 首次／出現於 20260303
- `AVOID_DROP_THEN_OPPORTUNITY` ← 首次／出現於 20260304
- `MICRO_END_NOT_ENTRY` ← 首次／出現於 20260304
- `VIOLENT_BOUNCE_NOT_V_LOCK` ← 首次／出現於 20260305
- `CHOP_FIRST_AFTER_BOUNCE` ← 首次／出現於 20260305
- `CHOP_THEN_WEEK_SHOWDOWN` ← 首次／出現於 20260306
- `SKIP_WEEKEND_CONFRONT` ← 首次／出現於 20260306
- `CRASH_SUPPORT_SEEK` ← 首次／出現於 20260309
- `NO_IMMEDIATE_V_AFTER_CRASH` ← 首次／出現於 20260309
- `PICK_BOTTOM_PUSH_STOCKS` ← 首次／出現於 20260309

## 4. 大盤 vs 個股

- 大盤：方向已穩；幅度課（加寬上下緣／破線後日）已在滾動生效。
- 個股：獨立期望對質中；**不准用大盤命中冒充個股**；目前個股勝率仍需拉升才過閘。
- 每日必含：波浪鐵律驗證、黃金切割＋等幅度、量價（量／20日均）、market_power＋stock_quant、大級浪上／下標（觸及才對質；不進隔日閘）。

## 5. 尚未完成

- 下一待關：20260519
- 待關清單（節錄）：20260519, 20260520, 20260521, 20260522, 20260525, 20260526, 20260527, 20260528, 20260529, 20260601, 20260602, 20260603
- 結案時本檔改「定稿」、補總結句：學到什麼、哪個規則過閘、話筒換了什麼。

## 6. 定稿欄（完成時填）

- 定稿日時（Asia/Taipei）：
- 最終 n／大盤勝率／個股勝率：
- 過閘項目：
- 已換話筒編碼／Render git_sha：
- 再生下一版候選：

