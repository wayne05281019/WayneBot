# 2026 日片本地 ASR 地圖（2026-11-30T19:55:35+08:00）

來源：[盤點一月起片卡來源](agent) 核對；本檔只記路徑與缺洞。

## 可零下載重讀
- 目錄：`data/huang_pei_shuo/{MMDD}_transcript.txt`（約 76 日）
- 一月第一則：`0102_transcript.txt`（已對黃 diff，`deep_status=asr_diff_done`）
- 約 0102→0519 多數有全文；0520–0528 有 mp4 可本機 ASR

## 缺全文
- 3/25–31、5/29、6 月起：跟 `huang_film_index.json` 單日 Drive→ASR→刪 mp4
- absent_open 23 日：無 oral，只能盲寫

## 規則
- 日檔 `film/asr` 粗標不可信；以 film_index＋本地 txt 為準
- 對黃＝讀 transcript 只記 diff；不准改盲寫稿／不准改凍帳 path/amp

## 更新 2026-11-30T20:22:43+08:00
- **0520–0528：** 本機 mp4→faster-whisper 已產出 `*_transcript.txt` 並寫入 asr_diff_done

## 更新 2026-12-02T22:59:52+08:00
- **1130：** Drive 有片（原 absent_open 誤標）→ ASR → `1130_transcript.txt`／oral absorb
