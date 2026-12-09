"""聚合 SQLite 数据,渲染静态 HTML 报表(report.html)。"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

RANGES = [
    ("d7", "近7天", 7),
    ("d30", "近30天", 30),
    ("d90", "近90天", 90),
    ("all", "全部", None),
]


def _bucket(metric: str) -> str | None:
    if metric == "key":
        return "keys"
    if metric.startswith("click_"):
        return "clicks"
    if metric == "scroll":
        return "scroll"
    if metric == "move_px":
        return "move"
    if metric == "active_sec":
        return "active"
    return None


def _collect(conn: sqlite3.Connection):
    """一次全表扫描,按日聚合成三张映射表。"""
    day_metric: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    day_key: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    day_app: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))

    rows = conn.execute("SELECT date, app, metric, key_name, count FROM stats").fetchall()
    for d, app, metric, key_name, cnt in rows:
        b = _bucket(metric)
        if b is None:
            continue
        day_metric[d][b] += cnt
        if b == "keys":
            day_key[d][key_name] += cnt
            day_app[d][app][0] += cnt
        elif b == "clicks":
            day_app[d][app][1] += cnt
    return day_metric, day_key, day_app


def _display_app(app: str) -> str:
    """窗口标题模式下标题可能很长,展示层截断;完整标题仍在数据库与 tooltip 中。"""
    name = app[:-4] if app.lower().endswith(".exe") else app
    return name if len(name) <= 40 else name[:39] + "…"


def _slice_range(
    start: date,
    end: date,
    day_metric,
    day_key,
    day_app,
    top_keys_n: int,
    top_apps_n: int,
) -> dict:
    n_days = (end - start).days + 1

    trend = []
    totals = {"keys": 0, "clicks": 0, "scroll": 0, "move": 0, "active": 0}
    key_sums: dict[str, int] = defaultdict(int)
    app_sums: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for i in range(n_days):
        ds = (start + timedelta(days=i)).isoformat()
        m = day_metric.get(ds, {})
        k, c, s, mv, act = (
            m.get("keys", 0), m.get("clicks", 0), m.get("scroll", 0),
            m.get("move", 0), m.get("active", 0),
        )
        trend.append({"date": ds, "keys": k, "clicks": c, "scroll": s, "movePx": mv, "activeSec": act})
        totals["keys"] += k
        totals["clicks"] += c
        totals["scroll"] += s
        totals["move"] += mv
        totals["active"] += act
        for key, cnt in day_key.get(ds, {}).items():
            key_sums[key] += cnt
        for app, (ak, ac) in day_app.get(ds, {}).items():
            a = app_sums[app]
            a[0] += ak
            a[1] += ac

    total_keys = totals["keys"]
    top_keys = [[name, cnt] for name, cnt in sorted(key_sums.items(), key=lambda x: -x[1])[:top_keys_n]]

    ranked = sorted(app_sums.items(), key=lambda x: -x[1][0])
    top_apps = []
    for app, (ak, ac) in ranked[:top_apps_n]:
        share = round(ak / total_keys * 100, 1) if total_keys else 0.0
        top_apps.append({"app": _display_app(app), "keys": ak, "clicks": ac, "share": share})
    rest = ranked[top_apps_n:]
    if rest:
        rk = sum(x[1][0] for x in rest)
        rc = sum(x[1][1] for x in rest)
        share = round(rk / total_keys * 100, 1) if total_keys else 0.0
        top_apps.append({"app": "其他", "keys": rk, "clicks": rc, "share": share})

    # 汇总表:日 / 周 / 月
    weekly: dict[str, dict] = {}
    monthly: dict[str, dict] = {}
    for row in trend:
        d = date.fromisoformat(row["date"])
        y, w, _ = d.isocalendar()
        wk = f"{y}-W{w:02d}"
        mo = row["date"][:7]
        for slot_key, slot_map in ((wk, weekly), (mo, monthly)):
            slot = slot_map.get(slot_key)
            if slot is None:
                slot = slot_map[slot_key] = {
                    "label": slot_key, "start": row["date"], "end": row["date"],
                    "keys": 0, "clicks": 0, "scroll": 0, "movePx": 0, "activeSec": 0,
                }
            slot["end"] = row["date"]
            for f in ("keys", "clicks", "scroll", "movePx", "activeSec"):
                slot[f] += row[f]

    def fmt_md(ds: str) -> str:
        return f"{int(ds[5:7]):02d}/{int(ds[8:10]):02d}"

    def to_rows(slot_map: dict) -> list[dict]:
        return [
            {
                "label": s["label"],
                "range": f'{fmt_md(s["start"])} – {fmt_md(s["end"])}',
                "keys": s["keys"], "clicks": s["clicks"],
                "scroll": s["scroll"], "movePx": s["movePx"],
                "activeSec": s["activeSec"],
            }
            for s in slot_map.values()
        ]

    return {
        "days": n_days,
        "kpis": {
            "keys": totals["keys"], "clicks": totals["clicks"],
            "scroll": totals["scroll"], "movePx": totals["move"],
            "activeSec": totals["active"],
        },
        "trend": trend,
        "topKeys": top_keys,
        "topApps": top_apps,
        "keyMap": [[k, v] for k, v in sorted(key_sums.items(), key=lambda x: -x[1])],
        "tables": {
            "daily": [
                {"label": r["date"], "range": "", "keys": r["keys"], "clicks": r["clicks"],
                 "scroll": r["scroll"], "movePx": r["movePx"], "activeSec": r["activeSec"]}
                for r in trend
            ],
            "weekly": to_rows(weekly),
            "monthly": to_rows(monthly),
        },
    }


def generate_report(
    db_path: Path,
    template_path: Path,
    out_path: Path,
    mouse_dpi: int = 800,
    top_keys: int = 20,
    top_apps: int = 10,
    app_mode_label: str = "进程名",
    range_start: str | None = None,
    range_end: str | None = None,
) -> Path:
    today = date.today()
    if db_path.exists():
        conn = sqlite3.connect(db_path)
        try:
            day_metric, day_key, day_app = _collect(conn)
        finally:
            conn.close()
    else:
        day_metric, day_key, day_app = {}, {}, {}

    data_start = date.fromisoformat(min(day_metric)) if day_metric else today

    if range_start or range_end:
        # 自定义范围:--from / --to(缺一侧时用数据起点 / 今天补齐)
        start = date.fromisoformat(range_start) if range_start else data_start
        end = date.fromisoformat(range_end) if range_end else today
        if start > end:
            raise ValueError(f"起始日期晚于结束日期:{start} > {end}")
        range_defs = [("custom", f"{start.isoformat()} ~ {end.isoformat()}", start, end)]
    else:
        range_defs = []
        for key, label, days in RANGES:
            s = data_start if days is None else max(data_start, today - timedelta(days=days - 1))
            range_defs.append((key, label, s, today))

    ranges = {}
    for key, label, s, e in range_defs:
        sl = _slice_range(s, e, day_metric, day_key, day_app, top_keys, top_apps)
        sl["label"] = label
        ranges[key] = sl

    all_dates = list(day_metric.keys())
    payload = {
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dataStart": min(all_dates) if all_dates else None,
        "dataEnd": max(all_dates) if all_dates else None,
        "mouseDpi": mouse_dpi,
        "topKeysLimit": top_keys,
        "appModeLabel": app_mode_label,
        "dbPath": str(db_path),
        "ranges": ranges,
    }

    html = template_path.read_text(encoding="utf-8")
    data_json = json.dumps(payload, ensure_ascii=True).replace("</", "<\\/")
    html = html.replace("__REPORT_DATA__", data_json)
    out_path.write_text(html, encoding="utf-8")

    # 报表引用同目录的 echarts.min.js;打包运行时该文件在资源目录里,补拷一份到输出旁
    target = out_path.parent / "echarts.min.js"
    if not target.exists():
        src = template_path.parent / "echarts.min.js"
        if src.exists():
            import shutil

            shutil.copyfile(src, target)
    return out_path
