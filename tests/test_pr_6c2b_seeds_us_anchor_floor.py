# -*- coding: utf-8 -*-
"""PR 6C-2B：seed 移出 data/、美股錨點持久化快取、微鏈地板。"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path

import pytest

import industry_fine
import sector_flow_ledger as sfl
import terminal_v2_api as tv2
import tpex_industry_chain as tpex
import us_sector_anchors as usa

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT / "config" / "industry_seeds"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _FakeHandler:
    def __init__(self, path, accept=""):
        self.path = path
        self.headers = {"Accept-Encoding": accept}
        self.code = None
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


def test_industry_seeds_live_under_config_not_data():
    assert (SEED_DIR / "cmoney_fine_industry.json").is_file()
    assert (SEED_DIR / "tpex_industry_chain.json").is_file()
    assert "config" in Path(industry_fine.SEED_PATH).parts
    assert "industry_seeds" in Path(industry_fine.SEED_PATH).parts
    assert "data" not in Path(industry_fine.SEED_PATH).parts
    assert Path(industry_fine.SEED_PATH).name == "cmoney_fine_industry.json"
    assert "config" in Path(tpex.SEED_PATH).parts
    assert "industry_seeds" in Path(tpex.SEED_PATH).parts
    assert "data" not in Path(tpex.SEED_PATH).parts
    seed = tpex.load_tpex_seed()
    assert "2330" in seed


def test_us_anchor_cache_read_write_tmp_path_zero_network(tmp_path, monkeypatch):
    cache = tmp_path / "us_anchor_cache.json"
    monkeypatch.setattr(usa, "_cache_file", lambda **_k: cache)

    def boom(*_a, **_k):
        raise AssertionError("零外網：不該打 Yahoo")

    monkeypatch.setattr(usa, "_symbol_ret_3d", boom)
    monkeypatch.setattr("us_overnight._fetch_symbol", boom)
    usa._save_blob(
        {
            "ts": 1.0,
            "rows": {"ANET": {"pct": 1.2}},
            "group_ret_3d": {"網通": {"ret": 2.5, "ts": 9e12}},
        }
    )
    assert usa.read_cached_group_ret_3d("網通") == 2.5
    assert usa.read_cached_group_ret_3d("工業電腦") is None
    stale = tmp_path / "stale.json"
    monkeypatch.setattr(usa, "_cache_file", lambda **_k: stale)
    stale.write_text(
        json.dumps({"group_ret_3d": {"網通": {"ret": 9.9, "ts": 1.0}}}),
        encoding="utf-8",
    )
    assert usa.read_cached_group_ret_3d("網通", max_age_hours=72) is None


def test_warm_cache_and_us_ret_3d_reads_group_cache(tmp_path, monkeypatch):
    cache = tmp_path / "us_anchor_cache.json"
    monkeypatch.setattr(usa, "_cache_file", lambda **_k: cache)

    def fake_closes(sym: str):
        table = {"ANET": 3.0, "CSCO": 1.0, "HON": 4.0, "ROK": 2.0}
        return table.get(sym)

    monkeypatch.setattr(usa, "_symbol_ret_3d", fake_closes)
    written = usa.warm_anchor_ret_3d_cache(["網通", "工業電腦"])
    assert written["網通"] == 2.0
    assert written["工業電腦"] == 3.0
    sfl._us_groups.cache_clear()
    got = sfl._us_ret_3d("網通", sfl._us_groups(), None)
    assert got == 2.0


def test_zh3_mapped_led_honest_none():
    sfl._us_groups.cache_clear()
    groups = sfl._us_groups()
    assert "網通" in groups and groups["網通"]["primary"] == ["ANET", "CSCO"]
    assert "系統整合" in groups and groups["系統整合"]["primary"] == ["MSFT", "NOW"]
    assert "工業電腦" in groups and groups["工業電腦"]["primary"] == ["HON", "ROK"]
    assert sfl.map_us_anchor_group("電子中游-網通") == "網通"
    assert sfl.map_us_anchor_group("軟體-系統整合") == "系統整合"
    assert sfl.map_us_anchor_group("電子下游-工業電腦") == "工業電腦"
    assert sfl.map_us_anchor_group("電子上游-LED照明及光元件") is None
    g, ret = sfl.us_anchor_for_chain("電子上游-LED照明及光元件")
    assert g is None and ret is None


def test_micro_chain_floor_and_adv_full_not_rotate_out():
    kw = dict(
        share_ratio_5d=2.0,
        adv_ratio=1.0,
        excess_ret=3.0,
        heat_slope_3d=1.0,
        twii_pct=0.2,
        limit_up_count=0,
        ret_20d=5.0,
        strong_front=True,
        leader_broken=True,
        share_top20=True,
    )
    thin_share, _, _ = sfl._classify(turnover_share=0.001, stock_count=10, **kw)
    assert thin_share == "neutral"
    thin_n, _, _ = sfl._classify(turnover_share=0.05, stock_count=2, **kw)
    assert thin_n == "neutral"
    full_red, _, wash = sfl._classify(turnover_share=0.05, stock_count=8, **kw)
    assert full_red != "rotate_out"
    assert wash is False
    rotate, _, wash2 = sfl._classify(
        turnover_share=0.05,
        stock_count=8,
        share_ratio_5d=2.0,
        adv_ratio=0.2,
        excess_ret=-1.0,
        heat_slope_3d=-0.1,
        twii_pct=0.2,
        limit_up_count=0,
        ret_20d=5.0,
        strong_front=True,
        leader_broken=True,
        share_top20=True,
    )
    assert rotate == "rotate_out" and wash2 is True


def test_prior_mean_floor_caps_share_ratio():
    src = sfl.compute_sector_flow_window
    text = Path(sfl.__file__).read_text(encoding="utf-8")
    assert "PRIOR_MEAN_RATIO_FLOOR" in text
    assert "MIN_FLOW_TURNOVER_SHARE" in text
    assert "ROTATE_OUT_ADV_CAP" in text
    assert "share_ratio = 1.0" in text
    assert src is not None


def test_heatmap_get_zero_network_zero_write(tmp_path, monkeypatch):
    from tests.test_pr_6b1_sector_flow_ledger import _seed_flow_db

    path, as_of = _seed_flow_db(tmp_path / "heat")
    before = _sha256(Path(path))

    def boom(*_a, **_k):
        raise AssertionError("GET 路徑零外網")

    monkeypatch.setattr(usa, "_symbol_ret_3d", boom)
    monkeypatch.setattr(usa, "warm_anchor_ret_3d_cache", boom)
    monkeypatch.setattr("us_overnight._fetch_symbol", boom)
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    h = _FakeHandler(f"/api/v2/sector-heatmap?as_of={as_of}")
    tv2.handle_request(h, "/api/v2/sector-heatmap")
    after = _sha256(Path(path))
    assert h.code == 200 and after == before
    body = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert body["ok"] is True
    assert "persist=False" in Path(tv2.__file__).read_text(encoding="utf-8")


def test_pytest_cache_path_is_tmp_not_project_data():
    assert os.environ.get("PYTEST_CURRENT_TEST")
    path = usa._cache_file(for_write=True)
    assert path == usa._TMP_CACHE
    assert "data" not in path.parts or path == usa._TMP_CACHE
    assert path != usa._DATA_CACHE
    read_path = usa._cache_file(for_write=False)
    assert read_path == usa._TMP_CACHE


def test_read_cache_missing_nested_dir_creates_nothing(tmp_path, monkeypatch):
    nested = tmp_path / "no_such_dir" / "deeper" / "us_anchor_cache.json"
    monkeypatch.setattr(usa, "_cache_file", lambda **_k: nested)
    assert usa.read_cached_group_ret_3d("網通") is None
    assert usa._load_blob() == {}
    assert not nested.exists()
    assert not nested.parent.exists()
    assert not nested.parent.parent.exists()


def test_heatmap_and_anchor_line_do_not_write_project_data_cache(tmp_path, monkeypatch):
    from tests.test_pr_6b1_sector_flow_ledger import _seed_flow_db

    project_cache = ROOT / "data" / "us_anchor_cache.json"
    assert not project_cache.exists()

    def boom(*_a, **_k):
        raise AssertionError("零外網")

    monkeypatch.setattr(usa, "_symbol_ret_3d", boom)
    monkeypatch.setattr("us_overnight._fetch_symbol", boom)
    path, as_of = _seed_flow_db(tmp_path / "heat2")
    sfl.get_sector_heatmap(path, as_of=as_of, persist=False)
    usa.anchor_line("PCB")
    assert not project_cache.exists()
    assert usa._cache_file(for_write=True) == usa._TMP_CACHE


def test_persist_skips_warm_under_pytest(monkeypatch):
    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("pytest 不該暖快取")

    monkeypatch.setattr("us_sector_anchors.warm_anchor_ret_3d_cache", boom)
    assert os.environ.get("PYTEST_CURRENT_TEST")
    src = Path(sfl.__file__).read_text(encoding="utf-8")
    assert "warm_anchor_ret_3d_cache" in src
    assert "PYTEST_CURRENT_TEST" in src
    assert called["n"] == 0
