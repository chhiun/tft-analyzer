"""Streamlit dashboard for TFT Analyzer.

Usage:
    uv run streamlit run frontend/dashboard.py
"""

import os
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

import altair as alt
import httpx
import pandas as pd
import streamlit as st

API_BASE_URL = os.getenv("TFT_API_URL", "http://127.0.0.1:8001")

st.set_page_config(
    page_title="TFT Analyzer | 聯盟戰棋個人戰績分析",
    page_icon="♟️",
    layout="wide",
)


def _player_url(platform: str, game_name: str, tag_line: str, suffix: str) -> str:
    encoded_name = quote(game_name.strip(), safe="")
    encoded_tag = quote(tag_line.strip(), safe="")
    return f"{API_BASE_URL}/api/players/{platform}/{encoded_name}/{encoded_tag}/{suffix}"


def fetch_summary(
    platform: str, game_name: str, tag_line: str, limit: int
) -> tuple[dict[str, Any] | None, str, float, str | None]:
    url = _player_url(platform, game_name, tag_line, "summary")
    t0 = time.perf_counter()
    try:
        resp = httpx.get(url, params={"limit": limit, "locale": "zh_TW"}, timeout=15.0)
    except httpx.HTTPError as exc:
        return None, "ERROR", 0.0, f"無法連線至後端 API（{API_BASE_URL}）：{exc}"
    elapsed_ms = (time.perf_counter() - t0) * 1000
    cache_status = resp.headers.get("X-Cache", "UNKNOWN")
    if resp.status_code == 404:
        return (
            None,
            cache_status,
            elapsed_ms,
            "資料庫尚無此玩家戰績，請先點擊左側「同步戰績」。",
        )
    if resp.status_code != 200:
        return None, cache_status, elapsed_ms, f"API 錯誤 ({resp.status_code})：{resp.text}"
    return resp.json(), cache_status, elapsed_ms, None


def fetch_matches(
    platform: str, game_name: str, tag_line: str, limit: int
) -> tuple[list[dict[str, Any]], str | None]:
    url = _player_url(platform, game_name, tag_line, "matches")
    try:
        resp = httpx.get(url, params={"limit": limit}, timeout=15.0)
    except httpx.HTTPError as exc:
        return [], f"無法連線至後端 API：{exc}"
    if resp.status_code != 200:
        return [], None
    return resp.json(), None


def render_asset_cards(title: str, items: list[dict[str, Any]]) -> None:
    st.subheader(title)
    if not items:
        st.caption("目前尚無統計資料")
        return
    cols = st.columns(len(items))
    for col, item in zip(cols, items, strict=True):
        with col:
            if item.get("icon_url"):
                st.image(item["icon_url"], width=56)
            st.markdown(f"**{item['name']}**")
            st.caption(f"出場 {item['count']} 次")


# --- Sidebar Controls ---
with st.sidebar:
    st.title("♟️ TFT Analyzer")
    st.caption("聯盟戰棋個人戰績分析儀表板")

    platform = st.selectbox("伺服器", ["tw2", "kr", "jp1", "na1", "euw1", "sg2"], index=0)
    game_name = st.text_input("Riot ID（名稱）", value="Everlasting")
    tag_line = st.text_input("Tag（# 後面）", value="1013")
    limit = st.slider("分析最近場數", min_value=5, max_value=50, value=20, step=5)

    st.divider()
    col_sync, col_dict = st.columns(2)
    with col_sync:
        sync_clicked = st.button("🔄 同步戰績", use_container_width=True, type="primary")
    with col_dict:
        dict_clicked = st.button("📖 更新字典", use_container_width=True)

    if sync_clicked:
        with st.spinner("正在從 Riot API 增量同步最新戰績..."):
            try:
                sync_resp = httpx.post(
                    _player_url(platform, game_name, tag_line, "sync"),
                    params={"count": limit},
                    timeout=30.0,
                )
                if sync_resp.status_code == 200:
                    data = sync_resp.json()
                    st.success(
                        f"同步完成！新增 {data['newly_synced']} 場，"
                        f"跳過已存 {data['skipped_existing']} 場。"
                    )
                else:
                    st.error(f"同步失敗 ({sync_resp.status_code})：{sync_resp.text}")
            except httpx.HTTPError as exc:
                st.error(f"無法連線至後端：{exc}")

    if dict_clicked:
        with st.spinner("正在更新 Riot Data Dragon 繁體中文字典..."):
            try:
                dict_resp = httpx.post(
                    f"{API_BASE_URL}/api/static/sync",
                    params={"locale": "zh_TW"},
                    timeout=30.0,
                )
                if dict_resp.status_code == 200:
                    info = dict_resp.json()
                    st.success(
                        f"字典已更新至 v{info['ddragon_version']}（共 {info['total']} 筆）"
                    )
                else:
                    st.error(f"更新失敗 ({dict_resp.status_code})：{dict_resp.text}")
            except httpx.HTTPError as exc:
                st.error(f"無法連線至後端：{exc}")

    st.divider()
    st.caption(f"後端 API：`{API_BASE_URL}`")
    st.markdown(f"[打開 FastAPI `/docs`]({API_BASE_URL}/docs)")


# --- Main Dashboard ---
st.title(f"♟️ {game_name}#{tag_line} — 聯盟戰棋戰績總覽")

summary, cache_status, elapsed_ms, error_msg = fetch_summary(platform, game_name, tag_line, limit)

if error_msg:
    st.warning(error_msg)
    st.stop()

assert summary is not None

# Status banner highlighting Redis cache HIT vs MISS
if cache_status == "HIT":
    st.caption(
        f"⚡ 資料來源：**Redis 快取命中（X-Cache: HIT）** · "
        f"API 回應耗時 **{elapsed_ms:.1f} ms**"
    )
else:
    st.caption(
        f"🗄️ 資料來源：**PostgreSQL 查詢並寫入快取（X-Cache: {cache_status}）** · "
        f"API 回應耗時 **{elapsed_ms:.1f} ms**"
    )

# KPI Metrics Row
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("分析場數", f"{summary['games_analyzed']} 場")
m2.metric("平均名次", f"#{summary['avg_placement']:.2f}")
m3.metric("前四率（Top 4）", f"{summary['top4_rate'] * 100:.1f}%")
m4.metric("吃雞率（第 1 名）", f"{summary['win_rate'] * 100:.1f}%")
m5.metric("平均等級 / 剩餘金幣", f"Lv.{summary['avg_level']:.1f} / {summary['avg_gold_left']:.1f}G")

st.divider()

# Top Champions & Traits with official icons
left_col, right_col = st.columns(2)
with left_col:
    render_asset_cards("🏆 最常出戰棋子 Top 5", summary.get("top_units", []))
with right_col:
    render_asset_cards("✨ 最常觸發羈絆 Top 5", summary.get("top_active_traits", []))

st.divider()

# Placement Trend Chart & Match History Table
matches, match_err = fetch_matches(platform, game_name, tag_line, limit)
if match_err:
    st.error(match_err)
elif matches:
    st.subheader("📈 近期名次走勢（越靠上名次越好）")

    # Reverse so oldest is on the left and newest is on the right
    chronological = list(reversed(matches))
    chart_rows = []
    for idx, m in enumerate(chronological, start=1):
        dt_str = datetime.fromtimestamp(m["game_datetime"] / 1000).strftime("%m/%d %H:%M")
        chart_rows.append(
            {
                "場次": idx,
                "時間": dt_str,
                "名次": m["placement"],
                "結果": "前四" if m["placement"] <= 4 else "後四",
                "等級": m["level"],
                "剩餘金幣": m["gold_left"],
                "對局編號": m["match_id"],
            }
        )
    chart_df = pd.DataFrame(chart_rows)

    line = (
        alt.Chart(chart_df)
        .mark_line(point=alt.OverlayMarkDef(size=80), strokeWidth=3)
        .encode(
            x=alt.X("場次:O", title="最近對局順序（左舊 → 右新）"),
            y=alt.Y(
                "名次:Q",
                scale=alt.Scale(domain=[8.5, 0.5]),
                axis=alt.Axis(values=[1, 2, 3, 4, 5, 6, 7, 8]),
                title="最終名次",
            ),
            tooltip=["時間", "名次", "等級", "剩餘金幣", "對局編號"],
        )
        .properties(height=300)
    )
    top4_rule = (
        alt.Chart(pd.DataFrame({"y": [4.5]}))
        .mark_rule(strokeDash=[6, 4], color="#22c55e")
        .encode(y="y:Q")
    )
    st.altair_chart(line + top4_rule, use_container_width=True)

    st.subheader("📋 最近對局明細")
    table_rows = [
        {
            "對局時間": datetime.fromtimestamp(m["game_datetime"] / 1000).strftime(
                "%Y-%m-%d %H:%M"
            ),
            "名次": f"#{m['placement']}",
            "賽季": f"Set {m['tft_set_number']}",
            "等級": m["level"],
            "剩餘金幣": m["gold_left"],
            "存活回合": m["last_round"],
            "對玩家總傷害": m["total_damage_to_players"],
            "對局編號": m["match_id"],
        }
        for m in matches
    ]
    st.dataframe(pd.DataFrame(table_rows), use_container_width=True, hide_index=True)
