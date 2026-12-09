"""系统托盘图标(pystray):打开报表 / 立即刷新 / 退出,tooltip 显示今日计数。

pystray 在 Windows 上允许在任意线程运行消息循环,这里跑在后台守护线程;
退出走"菜单 → 退出":icon.stop() + on_exit(由 tracker 传入的 stop 事件)。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path


def make_icon_image():
    """64x64 托盘图标:蓝底圆角 + 3x3 键帽白点。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, 62, 62], radius=14, fill=(37, 125, 224, 255))
    for r in range(3):
        for c in range(3):
            x, y = 12 + c * 16, 12 + r * 16
            d.rounded_rectangle([x, y, x + 10, y + 10], radius=3, fill=(255, 255, 255, 255))
    return img


def today_counts(db_path: Path) -> tuple[int, int]:
    """今日按键 / 点击总数(只读连接,配合 WAL 可与写入并发)。"""
    today = datetime.now().strftime("%Y-%m-%d")
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN metric = 'key' THEN count END), 0), "
            "COALESCE(SUM(CASE WHEN metric LIKE 'click_%' THEN count END), 0) "
            "FROM stats WHERE date = ?",
            (today,),
        ).fetchone()
        return int(row[0] or 0), int(row[1] or 0)
    finally:
        conn.close()


def start_tray(db_path, report_fn=None, open_report=None, on_exit=None):
    """启动托盘(立即返回 Icon 对象;消息循环在后台线程)。"""
    import pystray
    from pystray import Menu, MenuItem

    def refresh_tooltip(icon=None) -> str:
        try:
            k, c = today_counts(db_path)
            title = f"input-tracker · 今日按键 {k} · 点击 {c}"
        except Exception:
            title = "input-tracker"
        if icon is not None:
            try:
                icon.title = title
            except Exception:
                pass
        return title

    def do_open(icon, item):
        if open_report:
            try:
                open_report()
            except Exception:
                pass

    def do_generate_open(icon, item):
        """重新生成报表并自动打开浏览器;生成失败时仍尝试打开现有报表。"""
        if report_fn:
            try:
                report_fn()
            except Exception:
                pass
        if open_report:
            try:
                open_report()
            except Exception:
                pass
        refresh_tooltip(icon)

    def do_exit(icon, item):
        icon.stop()
        if on_exit:
            try:
                on_exit()
            except Exception:
                pass

    icon = pystray.Icon(
        "input-tracker",
        make_icon_image(),
        refresh_tooltip(),
        Menu(
            MenuItem("打开报表", do_open, default=True),      # 双击 = 打开当前报表
            MenuItem("生成报表并打开", do_generate_open),     # 重新生成 + 自动打开浏览器
            MenuItem("退出", do_exit),
        ),
    )

    def tooltip_loop():
        while True:
            time.sleep(60)
            refresh_tooltip(icon)

    threading.Thread(target=tooltip_loop, daemon=True).start()
    threading.Thread(target=icon.run, daemon=True).start()
    return icon
