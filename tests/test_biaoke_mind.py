# -*- coding: utf-8 -*-
"""飆大課綱：三百語料／一百判斷／三百官方 K。不是 700 顆按鈕。"""
from __future__ import annotations

import pytest

from biaoke_archive import load_bundled_archive
from biaoke_brain import DISCLAIMER, OFFTOPIC, answer_biaoke
from biaoke_desk import format_biaoke_welcome_html
from biaoke_mind import (
    corpus_curriculum,
    follow_up_ask,
    format_methods_html,
    k_curriculum,
    method_body,
    method_curriculum,
    views_for_neuron,
)


def test_neuron_views_reread_without_ask():
    nest = views_for_neuron("nest")
    titles = [t for t, _b in nest]
    assert titles[0] == "9/16晨巢穴"
    assert titles[1] == "9/15夜巢穴"
    assert titles[2] == "真正有用的五件"
    assert "四路對質" in titles
    assert "波浪對大盤" in titles
    assert "右肩／45839" in titles
    assert "他點的日曆／國際局勢" in titles
    assert "9/14 指數末端" in titles
    field = views_for_neuron("field")
    assert field and field[0][0] == "9/15夜產業"
    assert any(t == "個股先看產業趨勢" for t, _b in field)
    assert any(t == "9/14 指數末端" for t, _b in field)
    assert any(t == "洞燭先機" for t, _b in field)
    assert "很少人提" in method_body("洞燭先機")
    assert "1000" in method_body("洞燭先機")
    assert "對不到「台塑四寶」" in method_body("洞燭先機") or "對不到" in method_body("洞燭先機")
    assert "下飄旗" in method_body("9/10 主戰場")
    assert "不透漏" in method_body("9/10 主戰場")
    assert "散熱" in method_body("9/10 主戰場")
    assert "末端" in method_body("9/14 指數末端")
    assert "光學" in method_body("9/14 指數末端")
    assert "聯亞" in method_body("9/14 指數末端")
    assert "航運" in method_body("9/14 指數末端")
    assert "短期炒作" in method_body("9/14 指數末端")
    assert "500" in method_body("右肩／45839")
    assert "價穩量縮" in method_body("量先價行")
    assert "先看量再看價" in method_body("量先價行")
    assert "裸K" in method_body("量先價行")
    assert "死水" in method_body("量先價行")
    assert "防守點" in method_body("量先價行")
    assert "量價結構" in method_body("量先價行")
    assert "量假" in method_body("量先價行")
    five = method_body("真正有用的五件")
    assert "碎形" in five
    assert "關鍵K" in five
    assert "接線" in five
    assert "死水" in five
    night = method_body("9/15夜思考")
    assert "46767" in night
    assert "3363" in night
    assert "5310" in night
    assert "CPO" in night
    dawn = method_body("9/16晨巢穴")
    assert "45398" in dawn
    assert "C-5" in dawn
    assert "頭肩底" in dawn
    assert "10月中" in dawn
    five_x = method_body("五件交叉")
    assert "C-5" in five_x
    assert "45398" in five_x
    assert "三個 9/16" in five_x or "三個9/16" in five_x
    tape = views_for_neuron("tape")
    assert any(t == "真正有用的五件" for t, _b in tape)
    assert any(t == "量先價行" for t, _b in tape)


def test_methods_cover_industry_trend_hold_to_next_year():
    html = format_methods_html("技術分析最有用是什麼")
    assert "產業趨勢" in html
    assert "2026-04-16" in html
    assert "3930" in html
    html2 = answer_biaoke(":memory:", "台光電為何能這麼篤定")
    assert "不是買訊" not in html2
    assert "抱到明年" in html2 or "產業趨勢" in html2
    assert "不猜" not in html2
    assert "現況／量價" not in html2


def test_methods_cover_nanya_1303_not_office_worker_hold():
    html = format_methods_html("南亞為什麼適合上班族長期抱")
    assert "1303" in html
    assert "2408" in html
    assert "217" in html
    assert "對不到" in html
    assert "台塑" in html
    assert "PCB" in html or "AI 材料" in html
    tech = format_methods_html("南亞科他有看好嗎")
    assert "217" not in tech
    html2 = answer_biaoke(":memory:", "南亞怎麼看")
    assert "1303" in html2
    assert "不是買訊" not in html2
    assert "217" in html2


def test_methods_cover_long_hold_f10_and_mediatek():
    html = format_methods_html("F10 長抱跟台光電怎麼分")
    assert "2026-07-24" in html
    assert "勿輕易調節" in html
    assert "奇鋐" in html
    assert "F10" in html
    assert "平台依賴度" in html
    assert "鴻勁" in html
    mtk = format_methods_html("聯發科他有看好嗎")
    assert "2454" in mtk
    assert "IC 設計主線" in mtk
    assert "4/16" in mtk
    assert "不在" in mtk
    assert "尚未納入 F 系列" in mtk
    wave = format_methods_html("台光電抱著波段是不是賺更多")
    assert "勿輕易調節" in wave
    assert "抱著波段賺更多" in wave
    assert "對不到" in wave


def test_sep14_index_end_not_optical_comm():
    html = format_methods_html("Apple股王")
    assert "光學" in html
    assert "光通訊" in html
    assert "降低" in html or "2/3" in html or "降 2/3" in html
    assert "聯亞" in html
    assert "不數" in html
    html2 = format_methods_html("本波指數修正的末端")
    assert "8/14" in html2
    assert "C-1" in html2
    assert "言之過早" in html2
    from biaoke_desk import load_corpus, load_corpus_cache_clear

    load_corpus_cache_clear()
    blob = load_corpus(None)
    hit = next(p for p in blob["posts"] if str(p.get("id") or "") == "184578674")
    assert "重要留言看法分享" in (hit.get("text") or "")
    assert "43500" in (hit.get("text") or "")
    assert "創意" in (hit.get("text") or "")
    html3 = format_methods_html("創意應該是第一檔")
    assert "ASIC" in html3 or "風向球" in html3
    assert "43500" in html3
    assert "頭肩底" in html3
    html4 = format_methods_html("PCB不要亂動")
    assert "大於等於光通訊" in html4 or "漲勢" in html4
    html5 = format_methods_html("大立光算光通訊嗎")
    assert "InP" in html5
    assert "不能算" in html5 or "不算" in html5
    kids = [
        p
        for p in blob["posts"]
        if str(p.get("parent") or "") == "184578674" and p.get("kind") == "reply"
    ]
    assert len(kids) >= 8
    texts = " ".join(str(p.get("text") or "") for p in kids)
    assert "PCB不要亂動" in texts
    assert "富喬再度回到支撐區" in texts
    assert "嚴格不能算光通訊" in texts
    assert "再一次測底" in texts
    assert "短線築底" in texts
    html6 = format_methods_html("感覺夜盤不太妙")
    assert "測底" in html6
    assert "短線築底" in html6
    assert "不是買訊" not in html6


def test_methods_cover_wash_three_days_and_right_shoulder():
    wash = format_methods_html("洗盤跟出貨怎麼分")
    assert "2024-07-08" in wash
    assert "破線翻" in wash
    assert "語料" not in wash
    three = format_methods_html("連三天不破點")
    assert "三日" in three
    assert "公開 1709" in three
    wave = format_methods_html("次級四浪是什麼")
    assert "萬潤" in wave or "廣達" in wave
    hold = format_methods_html("45839 有沒有守住")
    assert "45839" in hold
    assert "右肩" in hold
    assert "語料" not in hold
    html = answer_biaoke(":memory:", "洗盤跟出貨怎麼分")
    assert "不是買訊" not in html
    assert "語料" not in html


def test_methods_cover_unspoken_aux_stack():
    html = format_methods_html("他沒講出來的輔助判斷是什麼")
    assert "有緣人" in html or "100%" in html
    assert "台積電" in html
    assert "某金融商品" in html
    assert "不准寫死" in html
    assert "初步止訊號" in html or "還不到確認" in html


def test_welcome_says_compile_not_menu():
    html = format_biaoke_welcome_html()
    assert "在。" in html
    assert "問一檔" not in html
    assert "彙整" in DISCLAIMER


def test_method_curriculum_is_100_and_answers():
    asks = method_curriculum()
    assert len(asks) >= 100
    assert len(set(asks)) == len(asks)
    for q in asks:
        body = format_methods_html(q)
        assert body, q
        assert "海選" not in body or "不" in body
    html = answer_biaoke(":memory:", "量先價行怎麼看")
    assert "不是買訊" not in html
    assert "爆大量" in html
    html2 = answer_biaoke(":memory:", "大概何時止跌")
    assert "不猜日曆" in html2 or "費半" in html2
    assert "不是買訊" not in html2


def test_corpus_curriculum_has_300_from_1709():
    blob = load_bundled_archive()
    asks = corpus_curriculum(blob.get("posts") or [], limit=300)
    assert len(asks) >= 300
    sample = [a for a in asks if "勤誠" in a or "智原" in a or "散熱" in a]
    assert sample


def test_follow_up_uses_history_per_turn():
    hist = [{"ask": "勤誠", "answer": "庫裡有勤誠"}]
    assert "勤誠" in follow_up_ask("那怎麼看", hist)
    assert "勤誠" in follow_up_ask("所以呢", hist)
    assert follow_up_ask("藝舍-KY", hist) == "藝舍-KY"


def test_twentyseventh_methods_thunder_chenming():
    html = format_methods_html("今天早盤應該是低點")
    assert "雷虎" in html and "晟銘電" in html
    assert "不是日K" in html
    assert "71.3" in html and "70.4" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第二十七段" for t, _b in tape)


def test_twentyeighth_methods_lasertek_pullback():
    html = format_methods_html("剛好止漲回測")
    assert "雷科" in html
    assert "不是日K" in html
    assert "58.1" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第二十八段" for t, _b in tape)


def test_twentyninth_methods_supermicro_chassis():
    html = format_methods_html("收大黑K")
    assert "晟銘電" in html and "迎廣" in html
    assert "不是日K" in html
    assert "70" in html and "103.5" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第二十九段" for t, _b in tape)


def test_thirtieth_methods_ask_who_leads():
    html = format_methods_html("剛公佈的業績")
    assert "晟銘電" in html and "迎廣" in html
    assert "不是日K" in html
    assert "75.8" in html and "100" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十段" for t, _b in tape)


def test_thirtyfirst_methods_tech_ma5():
    html = format_methods_html("單純以技術面來說")
    assert "晟銘電" in html and "迎廣" in html
    assert "不是日K" in html
    assert "76.2" in html and "97.6" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十一段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十一段" for t, _b in hold)


def test_thirtysecond_methods_canon_sehi():
    html = format_methods_html("找拉回上車時機")
    assert "佳能" in html and "協易機" in html
    assert "不是日K" in html
    assert "38.9" in html and "40.25" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十二段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十二段" for t, _b in hold)


def test_thirtythird_methods_lasertek_stage2():
    html = format_methods_html("第三階段型態極限目標價")
    assert "雷科" in html
    assert "不是日K" in html
    assert "截圖約 62" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十三段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十三段" for t, _b in hold)


def test_thirtyfourth_methods_quanta_restore_k():
    html = format_methods_html("還原權值K線")
    assert "廣達" in html
    assert "不是日K" in html
    assert "截圖約 273" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十四段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十四段" for t, _b in hold)


def test_thirtyfifth_methods_thunder_k_structure():
    html = format_methods_html("從K線量價結構")
    assert "雷虎" in html
    assert "不是日K" in html
    assert "截圖約 75" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十五段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十五段" for t, _b in hold)


def test_thirtysixth_methods_thunder_friday_entry():
    html = format_methods_html("挑戰歷史高點85.2")
    assert "雷虎" in html
    assert "不是日K" in html
    assert "截圖約 83.4" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十六段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十六段" for t, _b in hold)


def test_thirtyseventh_methods_lasertek_5ma():
    html = format_methods_html("回測5MA支撐線")
    assert "雷科" in html
    assert "不是日K" in html
    assert "截圖約 61.4" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十七段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十七段" for t, _b in hold)


def test_thirtyeighth_methods_lock_sold():
    html = format_methods_html("這兩檔列入鎖股")
    assert "佳能" in html and "漢科" in html
    assert "不是日K" in html
    assert "截圖約 40.1" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十八段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十八段" for t, _b in hold)


def test_thirtyninth_methods_canon_374():
    html = format_methods_html("早盤在37.4")
    assert "佳能" in html
    assert "不是日K" in html
    assert "截圖約 38.6" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第三十九段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第三十九段" for t, _b in hold)


def test_fortieth_methods_hank_117():
    html = format_methods_html("先掛117-117.5")
    assert "漢科" in html
    assert "不是日K" in html
    assert "截圖約 118" in html
    assert "先買1/3" in html
    assert "先買一半" not in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十段" for t, _b in hold)


def test_fortyfirst_methods_leike_neck_565():
    html = format_methods_html("打到頸線56.5")
    assert "雷科" in html
    assert "不是日K" in html
    assert "截圖約 57.5" in html
    assert "第一次不太可能直接跌破" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十一段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十一段" for t, _b in hold)


def test_fortysecond_methods_index_19650():
    html = format_methods_html("直探19650")
    assert "19650" in html
    assert "加權指數" in html
    assert "不數段" in html
    assert "截圖約 786" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十二段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十二段" for t, _b in hold)


def test_fortythird_methods_gap_neck():
    html = format_methods_html("19500~19650")
    assert "19500~19650" in html
    assert "加權指數" in html
    assert "不數段" in html
    assert "244" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十三段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十三段" for t, _b in hold)


def test_fortyfourth_methods_honso_leike():
    html = format_methods_html("我沒有弘塑")
    assert "弘塑" in html
    assert "不是日K" in html
    assert "截圖約 1110" in html
    assert "也會過前高 64.5" in html
    html2 = format_methods_html("也會過前高64.5")
    assert "雷科" in html2
    assert "64.5" in html2
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十四段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十四段" for t, _b in hold)


def test_fortyfifth_methods_tx_night_19650():
    html = format_methods_html("台指期夜盤")
    assert "最多打到19650" in html
    assert "19844" in html
    assert "不數段" in html
    assert "截圖約 804" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十五段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十五段" for t, _b in hold)


def test_fortysixth_methods_huang_peishuo():
    html = format_methods_html("黃培碩")
    assert "18752-19012" in html
    assert "不數段" in html
    assert "加權" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十六段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十六段" for t, _b in hold)


def test_fortyseventh_methods_old_ai_wistron():
    html = format_methods_html("小時線站上119")
    assert "緯創" in html
    assert "截圖約 115" in html
    assert "不數段" in html
    assert "優先佈局金像電" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十七段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十七段" for t, _b in hold)


def test_fortyeighth_methods_old_ai_confirmed():
    html = format_methods_html("6669我比較看好")
    assert "緯穎" in html
    assert "截圖約 2380" in html
    assert "不是日K" in html
    assert "勤誠" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十八段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十八段" for t, _b in hold)


def test_fortyninth_methods_ennoconn_289():
    html = format_methods_html("站上289以上")
    assert "勤誠" in html
    assert "截圖約 289.5" in html
    assert "不是日K" in html
    assert "過前高323" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第四十九段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第四十九段" for t, _b in hold)


def test_fiftieth_methods_gigalight_intraday():
    html = format_methods_html("行進中上車短線買點")
    assert "光環" in html
    assert "截圖約 50.1" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十段" for t, _b in hold)


def test_fiftyfirst_methods_gigalight_disposed():
    html = format_methods_html("3234被處置")
    assert "光環" in html and "光聖" in html
    assert "截圖約 48.55" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十一段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十一段" for t, _b in hold)


def test_fiftysecond_methods_quanta_hs_not_weekly_chart():
    html = format_methods_html("2382的後勢擔憂")
    assert "廣達" in html
    assert "截圖約 256.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十二段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十二段" for t, _b in hold)


def test_fiftythird_methods_quanta_min_target():
    html = format_methods_html("型態最少滿足價區到了")
    assert "廣達" in html
    assert "截圖約 272.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十三段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十三段" for t, _b in hold)


def test_fiftyfourth_methods_emc_right_shoulder():
    html = format_methods_html("型態大師蔡森")
    assert "台光電" in html
    assert "截圖約 412.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十四段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十四段" for t, _b in hold)


def test_fiftyfifth_methods_alchip_no_bottom_fish():
    html = format_methods_html("跌幅型態滿足價位在2150")
    assert "世芯" in html
    assert "截圖約 2760" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十五段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十五段" for t, _b in hold)


def test_fiftysixth_methods_quanta_early_280():
    html = format_methods_html("鼎天、廣明")
    assert "廣達" in html
    assert "截圖約 274.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十六段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十六段" for t, _b in hold)


def test_fiftyseventh_methods_asus_intraday():
    html = format_methods_html("先買進1/2，明天回測持續買進")
    assert "華碩" in html
    assert "截圖約 478" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十七段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十七段" for t, _b in hold)


def test_fiftyeighth_methods_alchip_switch_asus():
    html = format_methods_html("很不幸完全被我命中")
    assert "世芯" in html
    assert "截圖約 2520" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十八段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十八段" for t, _b in hold)


def test_fiftyninth_methods_leader_intraday():
    html = format_methods_html("6669是領頭羊")
    assert "勤誠" in html and "台光電" in html
    assert "截圖約 275" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第五十九段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第五十九段" for t, _b in hold)


def test_sixtieth_methods_right_shoulder_intraday():
    html = format_methods_html("築底部型態清洗籌碼")
    assert "勤誠" in html and "台光電" in html
    assert "截圖約 275.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十段" for t, _b in hold)


def test_sixtyfirst_methods_asus_neckline_intraday():
    html = format_methods_html("主力作價頸線")
    assert "華碩" in html
    assert "截圖約 471" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十一段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十一段" for t, _b in hold)


def test_sixtysecond_methods_quanta_wiwynn_intraday():
    html = format_methods_html("目前無法完全定位階")
    assert "廣達" in html and "緯穎" in html
    assert "截圖約 274.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十二段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十二段" for t, _b in hold)


def test_sixtythird_methods_quanta_hold_273():
    html = format_methods_html("有效地站穩273")
    assert "廣達" in html
    assert "截圖約 276" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十三段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十三段" for t, _b in hold)


def test_sixtyfourth_methods_quanta_282_290():
    html = format_methods_html("今天收盤有站上290")
    assert "廣達" in html
    assert "截圖約 288" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十四段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十四段" for t, _b in hold)


def test_sixtyfifth_methods_shipping_intraday():
    html = format_methods_html("要賺快錢")
    assert "萬海" in html and "陽明" in html and "長榮" in html
    assert "截圖約 70.4" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十五段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十五段" for t, _b in hold)


def test_sixtysixth_methods_emc_dark_before_dawn():
    html = format_methods_html("最後的黎明前的黑暗")
    assert "台光電" in html
    assert "截圖約 421" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十六段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十六段" for t, _b in hold)


def test_sixtyseventh_methods_asus_false_break():
    html = format_methods_html("現在的價格是假突破")
    assert "華碩" in html and "藍天" in html
    assert "截圖約 501" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十七段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十七段" for t, _b in hold)


def test_sixtyeighth_methods_eps_313_mystery_is_quanta():
    html = format_methods_html("第一季EPS 3.13是一個神秘數字")
    assert "廣達" in html
    assert "截圖約 287" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十八段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十八段" for t, _b in hold)


def test_sixtyninth_methods_asus_far_from_target_hold():
    html = format_methods_html("離目標價還很遠")
    assert "華碩" in html
    assert "截圖約 513" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第六十九段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第六十九段" for t, _b in hold)


def test_seventieth_methods_quanta_attack_cost():
    html = format_methods_html("昨天是做回測甩轎")
    assert "廣達" in html
    assert "截圖約 286.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十段" for t, _b in hold)


def test_seventyfirst_methods_asus_last_entry():
    html = format_methods_html("今天應該是最後上車或加碼的位置")
    assert "華碩" in html
    assert "截圖約 508" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十一段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十一段" for t, _b in hold)
    last = format_methods_html("最後上車")
    assert "不是鴻海日K" in last or "樺漢" in last


def test_seventysecond_methods_emc_three_soldiers():
    html = format_methods_html("連續三根紅K")
    assert "台光電" in html
    assert "截圖約 447.5" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十二段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十二段" for t, _b in hold)


def test_seventythird_methods_index_21100_not_tsmc():
    html = format_methods_html("再測一次昨天低點")
    assert "21100" in html
    assert "台積電" in html
    assert "主文沒點台積電" in html or "不對圖" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十三段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十三段" for t, _b in hold)


def test_seventyfourth_methods_index_wedge_not_tsmc():
    html = format_methods_html("這三個交易日型態應該是下降楔形")
    assert "下降楔形" in html
    assert "截圖約 838" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十四段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十四段" for t, _b in hold)


def test_seventyfifth_methods_quanta_group_intraday():
    html = format_methods_html("廣達集團這兩檔")
    assert "鼎天" in html and "廣達" in html and "廣明" in html
    assert "截圖約 58.3" in html
    assert "不是日K" in html
    tape = views_for_neuron("tape")
    assert any(t == "圖文時間軸第七十五段" for t, _b in tape)
    hold = views_for_neuron("hold")
    assert any(t == "圖文時間軸第七十五段" for t, _b in hold)


def test_offtopic_still_refused():
    assert answer_biaoke(":memory:", "今晚吃什麼") == OFFTOPIC
    assert "買訊" not in OFFTOPIC


def test_compile_mentions_this_brain():
    assert "彙整" in DISCLAIMER


@pytest.mark.production_db
def test_k_curriculum_300_unnamed_on_production_db():
    from tests.conftest import require_production_db

    db = require_production_db()
    import sqlite3

    blob = load_bundled_archive()
    named = []
    for p in blob.get("posts") or []:
        named.extend(p.get("tags") or [])
        named.append(p.get("text") or "")
    conn = sqlite3.connect(db)
    # 末日若只同步到少數檔（殘缺日），MAX(date) 會讓課綱湊不到 300。
    # 改採「最近一個有夠完整宇宙」的交易日。
    day_row = conn.execute(
        """
        SELECT date, COUNT(*) AS n
        FROM daily_quotes
        GROUP BY date
        HAVING n >= 300
        ORDER BY date DESC
        LIMIT 1
        """
    ).fetchone()
    assert day_row is not None, "production daily_quotes 沒有 n>=300 的交易日"
    asof, n_univ = day_row[0], int(day_row[1])
    rows = conn.execute(
        """
        SELECT stock_id, stock_name FROM daily_quotes
        WHERE date=?
        ORDER BY volume DESC
        """,
        (asof,),
    ).fetchall()
    conn.close()
    assert len(rows) >= 300, f"asof={asof} univ={n_univ} rows={len(rows)}"
    cases = k_curriculum(named, rows, limit=300)
    assert len(cases) >= 300
    from biaoke_brain import overlay_stock, volume_first_price, load_bars

    sid, name = cases[0]
    bars = load_bars(db, sid)
    st = volume_first_price(bars)
    html = overlay_stock({"stock_id": sid, "stock_name": name}, st, in_corpus=False)
    assert "資料庫從頭到尾沒點名" in html
    assert "買訊" not in html or "不是" in html

