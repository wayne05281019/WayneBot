"""第四輪共用口徑：長黑、右軸短詞、興櫃收盤時刻、價位小數。"""
from datetime import datetime
from zoneinfo import ZoneInfo

from elliott_wave_engine import _px_digits, fmt_px, is_bearish_marubozu
from scenario_forecast_chart import _head_fit, _short_axis_name
from ui_theme import observation_stamp


def test_bearish_marubozu_shared_gate():
    assert is_bearish_marubozu(-1, 1.0, 0.0, -0.03)
    assert is_bearish_marubozu(-1, 0.71, 0.20, -0.04)
    assert is_bearish_marubozu(-1, 0.68, 0.22, -0.088)
    assert not is_bearish_marubozu(1, 0.80, 0.90, 0.06)
    assert not is_bearish_marubozu(-1, 0.40, 0.10, -0.09)


def test_axis_names_keep_ratio_and_date():
    assert _short_axis_name("W5延伸 0.382") == "W5_0.382x"
    assert _short_axis_name("C波延伸 0.618") == "C波 0.618倍"
    assert _short_axis_name("C波_1.00x") == "C波 1.0倍"
    assert _short_axis_name("C波_0.618x重疊") == "C波 0.618倍重疊"
    assert _short_axis_name("爆量壓 (10/05)") == "爆量壓(10/05)"
    assert _short_axis_name("W4回測 0.382") == "W4回測0.382"
    assert _short_axis_name("爆量撐 (10/05)") == "爆量撐(10/05)"
    assert _short_axis_name("大(1)頂") == "大(1)頂"
    assert _short_axis_name("大(2)回測 0.382") == "大(2)0.382"


def test_emerging_clock_and_two_decimals():
    when = datetime(2026, 12, 10, tzinfo=ZoneInfo("Asia/Taipei"))
    assert "15:00 收盤" in observation_stamp(when, closed=True, market="興櫃")
    assert "13:30 收盤" in observation_stamp(when, closed=True, market="上市")
    _px_digits.set(2)
    try:
        assert fmt_px(7.55) == "7.55"
        assert fmt_px(535.98) == "535.98"
    finally:
        _px_digits.set(0)


def test_inset_title_stays_inside_24():
    head = f"【{_head_fit('極早盤貫破失效線並且句子很長很長', 22)}】"
    assert len(head) <= 24
    assert head.startswith("【") and head.endswith("】")
