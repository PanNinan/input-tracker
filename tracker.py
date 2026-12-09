"""键盘/鼠标事件监听、内存缓冲与 SQLite 落盘。

只记录统计量:按键次数(按 键名 × 前台应用 分组)、鼠标点击、滚轮格数、
移动像素距离,以及通过空闲检测累计的活跃时长(active_sec)。
前台应用按 app_mode 配置取"进程名"或"窗口标题"
(窗口标题模式下超长标题截断到 120 字符)。不记录输入内容,数据只写本地 SQLite。
"""
from __future__ import annotations

import ctypes
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from ctypes import wintypes

from pynput import keyboard, mouse

user32 = ctypes.windll.user32
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # use_last_error: 供单实例检测读取错误码
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 显式声明签名,保证 64 位下句柄/参数宽度正确
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
)

# ---- 单实例保护(按数据库文件区分:同一 stats.db 只允许一个记录进程)----
import hashlib

ERROR_ALREADY_EXISTS = 183
_MUTEX_PREFIX = r"Global\input-tracker-"
kernel32.CreateMutexW.argtypes = (wintypes.LPCWSTR, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.CreateMutexW.restype = wintypes.HANDLE

_mutex_handle = None


def acquire_single_instance(db_path) -> bool:
    """命名互斥量做单实例保护;进程退出(包括被强杀)时系统自动释放。"""
    global _mutex_handle
    name = _MUTEX_PREFIX + hashlib.sha1(
        str(Path(db_path).resolve()).encode("utf-8")
    ).hexdigest()[:12]
    _mutex_handle = kernel32.CreateMutexW(None, False, name)
    if not _mutex_handle:
        return False
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


# ---- 空闲检测 ----
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


user32.GetLastInputInfo.argtypes = (ctypes.POINTER(LASTINPUTINFO),)
user32.GetLastInputInfo.restype = wintypes.BOOL
kernel32.GetTickCount.restype = wintypes.DWORD

POLL_INTERVAL = 5.0  # 空闲状态采样间隔(秒)


def idle_seconds() -> float:
    """距上次键鼠输入的秒数(Win32 GetLastInputInfo;键鼠移动都会刷新)。"""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def _process_name(pid: int) -> str:
    """按 PID 取进程可执行文件名(只取文件名,不读窗口标题)。"""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return "unknown"
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value) or "unknown"
    finally:
        kernel32.CloseHandle(handle)
    return "unknown"


class AppResolver:
    """前台应用标识解析(进程名或窗口标题),带缓存,避免每个按键都查一次系统。"""

    MAX_TITLE_LEN = 120  # 窗口标题截断长度,防止超长标题撑爆数据库

    def __init__(self, mode: str = "process") -> None:
        if mode not in ("process", "title"):
            raise ValueError(f"未知 app_mode: {mode!r}(可选 process / title)")
        self.mode = mode
        self._hwnd_pid: dict[int, int] = {}
        self._pid_name: dict[int, str] = {}
        self.last_app = "unknown"

    def _process_of(self, hwnd) -> str:
        pid = self._hwnd_pid.get(hwnd)
        if pid is None:
            tmp = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(tmp))
            pid = tmp.value
            if len(self._hwnd_pid) > 4096:  # 防止句柄缓存无限增长
                self._hwnd_pid.clear()
            self._hwnd_pid[hwnd] = pid
        name = self._pid_name.get(pid)
        if name is None:
            name = _process_name(pid)
            self._pid_name[pid] = name
        return name

    def _title_of(self, hwnd) -> str:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()[: self.MAX_TITLE_LEN]

    def foreground(self) -> str:
        try:
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return self.last_app
            if self.mode == "title":
                # 无标题窗口退回进程名,避免出现空分组
                app = self._title_of(hwnd) or self._process_of(hwnd)
            else:
                app = self._process_of(hwnd)
            self.last_app = app
            return app
        except Exception:
            return self.last_app


class EventBuffer:
    """线程安全的事件计数缓冲,定时批量落库。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str, str, str], float] = {}

    def add(self, date: str, app: str, metric: str, key_name: str = "", count: float = 1) -> None:
        with self._lock:
            k = (date, app, metric, key_name)
            self._data[k] = self._data.get(k, 0) + count

    def drain(self) -> dict[tuple[str, str, str, str], int]:
        with self._lock:
            data, self._data = self._data, {}
            return data


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False:轮询线程(目标检查)与主线程(落盘)共用连接,
    # 由 run_tracker 里的 db_lock 串行化,SQLite C 层自身也按 serialized 模式加锁。
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")      # 读写不互斥,track 运行中也能安全生成报表
    conn.execute("PRAGMA synchronous=NORMAL")    # WAL 下的合理平衡,掉电最多丢最近事务
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stats (
            date     TEXT NOT NULL,          -- 本地日期 YYYY-MM-DD
            app      TEXT NOT NULL,          -- 前台进程名,如 chrome.exe
            metric   TEXT NOT NULL,          -- key / click_left / click_right / click_middle / scroll / move_px
            key_name TEXT NOT NULL DEFAULT '',
            count    INTEGER NOT NULL,
            PRIMARY KEY (date, app, metric, key_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def _today_keys(conn: sqlite3.Connection, day: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(count), 0) FROM stats WHERE date = ? AND metric = 'key'", (day,)
    ).fetchone()
    return int(row[0] or 0)


def _notify(title: str, msg: str) -> None:
    """Windows toast(winotify);库不可用时降级为控制台输出。"""
    try:
        from winotify import Notification, audio

        toast = Notification(app_id="input-tracker", title=title, msg=msg)
        toast.set_audio(audio.Default, False)
        toast.show()
    except Exception:
        print(f"[提示] {title}: {msg}")


def flush(conn: sqlite3.Connection, data: dict[tuple[str, str, str, str], int]) -> None:
    if not data:
        return
    conn.executemany(
        """
        INSERT INTO stats (date, app, metric, key_name, count)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(date, app, metric, key_name)
        DO UPDATE SET count = count + excluded.count
        """,
        [(d, a, m, k, c) for (d, a, m, k), c in data.items()],
    )
    conn.commit()


def _key_label(key) -> str:
    """把 pynput 的按键对象规范化为可读键名。"""
    if isinstance(key, keyboard.Key):
        return key.name  # space / enter / backspace / shift ...
    if isinstance(key, keyboard.KeyCode):
        ch = key.char
        if ch and ch.isprintable():
            return ch.lower()
        vk = key.vk
        if vk is not None:
            if 1 <= vk <= 26:  # Ctrl+字母 会产生控制字符
                return "ctrl+" + chr(ord("a") + vk - 1)
            return f"vk{vk}"
    return "unknown"


def run_tracker(
    db_path: Path,
    flush_interval: int = 10,
    app_mode: str = "process",
    idle_after: float = 60.0,
    daily_goal: int = 0,
    sit_remind_minutes: float = 0.0,
    auto_report_minutes: float = 0.0,
    report_fn=None,
    open_report=None,
    enable_tray: bool = True,
    on_tray_ready=None,
) -> bool:
    """运行常驻记录循环,直到 Ctrl+C / 托盘退出。

    返回 False 表示同一数据库已有实例在记录,本次启动被拒绝;
    返回 True 表示正常启动并正常结束。
    on_tray_ready:托盘成功启动后的回调(双击模式用它隐藏控制台);
    托盘启动失败时不回调,窗口保持可见以便看到错误、Ctrl+C 退出。
    """
    db_path = Path(db_path)  # 容忍调用方传字符串路径
    if not acquire_single_instance(db_path):
        print("检测到另一个 input-tracker 正在记录同一数据库,本次启动取消。")
        return False

    conn = init_db(db_path)
    buf = EventBuffer()
    resolver = AppResolver(app_mode)
    db_lock = threading.Lock()  # 主线程落盘与轮询线程查 meta 共用一把锁

    def today() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    goal_state = {"date": None, "keys": 0, "fired": False}

    def on_press(key) -> None:
        try:
            buf.add(today(), resolver.foreground(), "key", _key_label(key))
            goal_state["keys"] += 1  # 今日按键粗略计数(目标提示用)
        except Exception:
            pass  # 单条事件失败不影响监听

    mouse_state = {"x": None, "y": None}

    def on_move(x, y) -> None:
        lx, ly = mouse_state["x"], mouse_state["y"]
        mouse_state["x"], mouse_state["y"] = x, y
        if lx is None:
            return
        dist = ((x - lx) ** 2 + (y - ly) ** 2) ** 0.5
        if dist >= 1:
            buf.add(today(), resolver.last_app, "move_px", count=int(dist))

    def on_click(x, y, button, pressed) -> None:
        if pressed:
            buf.add(today(), resolver.foreground(), f"click_{button.name}")

    def on_scroll(x, y, dx, dy) -> None:
        if dy:
            buf.add(today(), resolver.foreground(), "scroll", count=abs(int(dy)))

    # 空闲检测:每 5 秒采样一次,活跃(距上次输入 < idle_after 秒)则累计 active_sec。
    # 阈值内的宽限意味着"读屏不碰键"的短暂停顿仍算活跃;睡眠期间采样线程也被挂起,不会误计。
    stop = threading.Event()
    sit = {"sec": 0.0, "fired": False}

    def idle_poll() -> None:
        last = time.monotonic()
        while not stop.wait(POLL_INTERVAL):
            try:
                now = time.monotonic()
                elapsed = min(now - last, 60.0)  # 系统挂起/卡顿后的补偿上限
                last = now
                active = idle_seconds() < idle_after

                if active:
                    buf.add(today(), "", "active_sec", count=round(elapsed, 3))

                # 久坐提醒:连续活跃超过阈值提醒一次;一旦出现空闲,重新累计
                if sit_remind_minutes > 0:
                    if active:
                        sit["sec"] += elapsed
                        if sit["sec"] >= sit_remind_minutes * 60 and not sit["fired"]:
                            sit["fired"] = True
                            _notify("🧘 久坐提醒", f"已连续活跃约 {sit_remind_minutes:g} 分钟了,起来活动一下吧。")
                    else:
                        sit["sec"] = 0.0
                        sit["fired"] = False

                # 每日按键目标:跨过阈值时提醒一次(记入 meta,重启不重复提醒)
                with db_lock:
                    t = today()
                    if goal_state["date"] != t:
                        goal_state["date"] = t
                        goal_state["keys"] = _today_keys(conn, t)
                        goal_state["fired"] = get_meta(conn, "goal_toast_date") == t
                    should_fire = (daily_goal > 0 and goal_state["keys"] >= daily_goal
                                   and not goal_state["fired"])
                    if should_fire:
                        goal_state["fired"] = True
                        set_meta(conn, "goal_toast_date", t)
                if should_fire:
                    _notify("🎉 今日按键目标达成", f"今日已输入 {goal_state['keys']} 次(目标 {daily_goal} 次)。")
            except Exception as e:
                print(f"[轮询异常] {e}")  # 保住线程,不让单次失败杀死整个轮询

    kb = keyboard.Listener(on_press=on_press)
    ms = mouse.Listener(on_move=on_move, on_click=on_click, on_scroll=on_scroll)
    poller = threading.Thread(target=idle_poll, daemon=True)
    kb.start()
    ms.start()
    poller.start()

    # 托盘图标(可选)
    tray_icon = None
    if enable_tray:
        try:
            from tray import start_tray

            tray_icon = start_tray(
                db_path=db_path, report_fn=report_fn, open_report=open_report, on_exit=stop.set,
            )
            print("托盘图标已启动。")
            if on_tray_ready:
                try:
                    on_tray_ready()
                except Exception:
                    pass
        except Exception as e:
            tray_icon = None
            print(f"托盘启动失败,继续无托盘运行:{e}")

    print(f"记录中… 数据写入 {db_path}(空闲阈值 {idle_after:g} 秒)")
    if daily_goal > 0:
        print(f"每日按键目标:{daily_goal} 次")
    if sit_remind_minutes > 0:
        print(f"久坐提醒:连续活跃 {sit_remind_minutes:g} 分钟")
    print("停止方式:托盘图标菜单 → 退出(命令行运行时也可 Ctrl+C)。")

    last_report = time.monotonic()
    try:
        while not stop.wait(flush_interval):
            with db_lock:
                flush(conn, buf.drain())
            if auto_report_minutes > 0 and time.monotonic() - last_report >= auto_report_minutes * 60:
                last_report = time.monotonic()
                if report_fn:
                    try:
                        report_fn()
                        print(f"报表已自动刷新({datetime.now().strftime('%H:%M')})")
                    except Exception as e:
                        print(f"报表自动刷新失败:{e}")
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        with db_lock:
            flush(conn, buf.drain())
        kb.stop()
        ms.stop()
        if tray_icon:
            try:
                tray_icon.stop()
            except Exception:
                pass
        conn.close()
        print("已停止,数据已保存。")
    return True
