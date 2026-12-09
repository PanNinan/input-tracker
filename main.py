"""input-tracker — 键盘/鼠标输入统计工具。

用法:
    python main.py          # 无参数(如双击 exe)= 按默认配置直接开始记录
    python main.py track    # 开始记录(常驻后台,Ctrl+C 停止并落盘)
    python main.py report   # 生成 report.html 并在浏览器打开

说明:只记录统计量(按键次数、点击、滚轮、移动距离,可按前台进程分组),
不记录任何输入内容。
"""
from __future__ import annotations

import argparse
import sys
import webbrowser
from datetime import date
from pathlib import Path


def _iso_date(s: str) -> str:
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD:{s!r}")


def app_dir() -> Path:
    """可执行文件所在目录(打包后)或源码目录;数据库与报表输出都放这里。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """只读资源目录:PyInstaller 打包后为解包目录(_MEIPASS),开发时为源码目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else Path(__file__).resolve().parent


BASE_DIR = app_dir()
RESOURCE_DIR = resource_dir()
DB_PATH = BASE_DIR / "data" / "stats.db"
TEMPLATE_PATH = RESOURCE_DIR / "template.html"
REPORT_PATH = BASE_DIR / "report.html"

FLUSH_INTERVAL = 10   # 内存缓冲落盘间隔(秒)
MOUSE_DPI = 800       # 用于把移动像素折算成米,请按你鼠标的实际 DPI 修改
TOP_KEYS = 20         # 报表展示的按键 Top N
TOP_APPS = 10         # 报表展示的应用 Top N(其余归入"其他")
IDLE_AFTER = 60       # 距上次键鼠输入超过该秒数视为空闲,不计入活跃时长
AUTO_REPORT_MINUTES = 60   # track 期间每 N 分钟自动重新生成报表;0 = 关闭
DAILY_KEY_GOAL = 20000     # 每日按键目标,达成弹 toast;0 = 关闭
SIT_REMIND_MINUTES = 45    # 连续活跃超过该分钟数提醒起身;0 = 关闭

# 应用归组方式:"process" = 只记进程名(如 chrome.exe,隐私友好,推荐)
#              "title"   = 记前台窗口标题(更细,但标题可能含文档名/网页标题等敏感信息)
APP_MODE = "title"


def _track_report_closures(app_mode: str):
    """track 模式共用的"生成报表 / 打开报表"闭包。

    open_report 在报表还没生成过时会先补生成一次,
    避免浏览器打开不存在的文件报"未找到文件"。
    """
    from reporter import generate_report

    def report_fn():
        generate_report(
            db_path=DB_PATH,
            template_path=TEMPLATE_PATH,
            out_path=REPORT_PATH,
            mouse_dpi=MOUSE_DPI,
            top_keys=TOP_KEYS,
            top_apps=TOP_APPS,
            app_mode_label="窗口标题" if app_mode == "title" else "进程名",
        )

    def open_report():
        import webbrowser

        if not REPORT_PATH.exists():
            print("报表尚不存在,先生成…")
            try:
                report_fn()
            except Exception as e:
                print(f"生成报表失败:{e}")
                return
        webbrowser.open(REPORT_PATH.as_uri())

    return report_fn, open_report


_CONSOLE_HIDDEN = False  # 双击启动后控制台已隐藏(CLI 方式运行保持可见)


def _hide_own_console() -> None:
    """双击启动时隐藏自己的控制台窗口(托盘就绪后由 run_tracker 回调)。

    判据 GetConsoleProcessList:双击(explorer)启动会给冻结版新建一个只挂着
    引导进程+应用进程两个进程的控制台;从终端运行时终端自身也挂在该控制台上,
    数量更多。据此区分,避免误隐藏命令行窗口。
    """
    global _CONSOLE_HIDDEN
    try:
        import ctypes

        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32 = ctypes.WinDLL("user32")
        ids = (wintypes.DWORD * 8)()
        k32.GetConsoleProcessList.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD)
        k32.GetConsoleProcessList.restype = wintypes.DWORD
        u32.GetConsoleWindow.restype = wintypes.HWND
        u32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        n = k32.GetConsoleProcessList(ids, 8)
        limit = 2 if getattr(sys, "frozen", False) else 1
        if n and n <= limit:
            hwnd = u32.GetConsoleWindow()
            if hwnd:
                u32.ShowWindow(hwnd, 0)  # SW_HIDE
                _CONSOLE_HIDDEN = True
    except Exception:
        pass  # 隐藏失败只影响观感,不影响功能


def cmd_track(args: argparse.Namespace, on_tray_ready=None) -> bool:
    from tracker import run_tracker

    report_fn, open_report = _track_report_closures(args.app_mode)
    # 返回 False = 同一数据库已有实例在记录,本次启动被拒
    started = run_tracker(
        db_path=DB_PATH,
        flush_interval=args.interval,
        app_mode=args.app_mode,
        idle_after=args.idle_after,
        daily_goal=args.goal,
        sit_remind_minutes=args.sit,
        auto_report_minutes=args.auto_report,
        report_fn=report_fn,
        open_report=open_report,
        enable_tray=not args.no_tray,
        on_tray_ready=on_tray_ready,
    )
    if not started and not _CONSOLE_HIDDEN:
        _pause()  # 控制台可见时停一下,让拒绝原因看得清
    return started


def cmd_report(args: argparse.Namespace) -> None:
    from reporter import generate_report

    if args.date_from and args.date_to and args.date_from > args.date_to:
        raise SystemExit(f"--from 不能晚于 --to:{args.date_from} > {args.date_to}")

    out = generate_report(
        db_path=DB_PATH,
        template_path=TEMPLATE_PATH,
        out_path=REPORT_PATH,
        mouse_dpi=MOUSE_DPI,
        top_keys=TOP_KEYS,
        top_apps=TOP_APPS,
        app_mode_label="窗口标题" if APP_MODE == "title" else "进程名",
        range_start=args.date_from,
        range_end=args.date_to,
    )
    print(f"报表已生成:{out}")
    if not args.no_open:
        webbrowser.open(out.as_uri())


def _pause(msg: str = "按回车键关闭…") -> None:
    """双击运行时让窗口停住,提示能被看清;stdin 不可用(无控制台/管道)时直接跳过。"""
    if sys.stdin is None:
        return
    try:
        input(msg)
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="键盘/鼠标输入统计工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_track = sub.add_parser("track", help="开始记录输入(常驻后台)")
    p_track.add_argument(
        "--interval", type=int, default=FLUSH_INTERVAL, help="缓冲落盘间隔秒数(默认 10)"
    )
    p_track.add_argument(
        "--app-mode", choices=("process", "title"), default=APP_MODE,
        help="应用归组方式:process=进程名(默认),title=窗口标题",
    )
    p_track.add_argument(
        "--idle-after", type=float, default=IDLE_AFTER,
        help="空闲判定阈值秒数(默认 60)",
    )
    p_track.add_argument(
        "--goal", type=int, default=DAILY_KEY_GOAL,
        help="每日按键目标,达成弹 toast(默认 20000);0 = 关闭",
    )
    p_track.add_argument(
        "--sit", type=float, default=SIT_REMIND_MINUTES,
        help="久坐提醒阈值分钟,连续活跃超阈值弹 toast(默认 45);0 = 关闭",
    )
    p_track.add_argument(
        "--auto-report", type=float, default=AUTO_REPORT_MINUTES,
        help="自动重新生成报表的间隔分钟(默认 60);0 = 关闭",
    )
    p_track.add_argument(
        "--no-tray", action="store_true",
        help="不启动托盘图标",
    )
    p_track.set_defaults(func=cmd_track)

    p_report = sub.add_parser("report", help="生成 HTML 统计报表")
    p_report.add_argument(
        "--no-open", action="store_true", help="生成后不自动打开浏览器"
    )
    p_report.add_argument(
        "--from", dest="date_from", type=_iso_date, metavar="YYYY-MM-DD",
        help="自定义统计范围起始日期(含)",
    )
    p_report.add_argument(
        "--to", dest="date_to", type=_iso_date, metavar="YYYY-MM-DD",
        help="自定义统计范围结束日期(含)",
    )
    p_report.set_defaults(func=cmd_report)

    if len(sys.argv) == 1:
        # 无参数(双击 exe)= 按默认配置直接开始记录;托盘就绪后自动隐藏控制台
        default_args = argparse.Namespace(
            interval=FLUSH_INTERVAL, app_mode=APP_MODE, idle_after=IDLE_AFTER,
            goal=DAILY_KEY_GOAL, sit=SIT_REMIND_MINUTES, auto_report=AUTO_REPORT_MINUTES,
            no_tray=False,
        )
        cmd_track(default_args, on_tray_ready=_hide_own_console)
        return

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
