"""橫式夜空玻璃只換色，不改價與量。"""
import matplotlib

matplotlib.use("Agg", force=True)
import matplotlib.pyplot as plt

from ink_chart_theme import apply_lookup_slate, apply_night_glass


def test_night_glass_canvas_and_keeps_candle_color():
    fig, ax = plt.subplots()
    fig.set_facecolor("#0F172A")
    ax.set_facecolor("#0F172A")
    line = ax.plot([1, 2], [10.0, 12.5], color="#e53935")[0]
    ax.text(1, 10, "收 12.5", color="#1f2933")
    apply_night_glass(fig)
    assert fig.get_facecolor()[0] < 0.08
    assert ax.get_facecolor()[0] < 0.08
    assert line.get_color() != "#0b0f17"
    assert ax.texts[0].get_text() == "收 12.5"
    plt.close(fig)


def test_slate_skin_stays_on_portrait_path():
    fig, ax = plt.subplots()
    ax.set_facecolor("#ffffff")
    apply_lookup_slate(fig)
    r, g, b, _a = fig.get_facecolor()
    assert abs(r - 15 / 255) < 0.02 and abs(b - 42 / 255) < 0.04
    plt.close(fig)
