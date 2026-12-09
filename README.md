# input-tracker — 键盘/鼠标输入统计

记录每天的键盘按键次数、鼠标点击、滚轮、移动距离和**活跃时长**(可按前台
进程或窗口标题分组),用单个静态 HTML 页面展示**日 / 周 / 月**统计,
并附带一张按真实键位着色的**键盘热力图**。

**隐私**:只记录统计量,不记录输入内容,数据仅存本地 SQLite(`data/stats.db`),
无任何网络请求。应用归组默认只记**进程名**;可在配置中切换为**窗口标题**
(更细,但标题可能包含文档名、网页标题等敏感信息,自行权衡)。

## 使用

```powershell
pip install -r requirements.txt   # pynput + pystray + Pillow + winotify

python main.py track              # 开始记录(托盘常驻,Ctrl+C 或托盘退出)
python main.py report             # 生成 report.html 并自动打开浏览器
python main.py report --from 2026-12-01 --to 2026-12-09   # 任意自定义范围
python main.py track --no-tray --goal 0 --sit 0 --auto-report 0   # 纯后台静默模式
```

典型流程:开机后手动运行 `track` 挂在后台,想看统计时随时再跑一次 `report`
(track 不用停,报表读的是已落盘的数据;最近 ≤10 秒的事件可能还没写入)。

## 报表内容

- **KPI 瓦片**:按键总计 / 鼠标点击 / 滚轮 / 移动距离(按 DPI 折算)/ 活跃时长
- **每日趋势**:按键、鼠标点击柱状图
- **键盘热力图**:按键频率映射到真实键位,颜色越深次数越多
- **按键 Top 20** / **应用输入占比**:排名条形图,附数据表
- **汇总表**:按 日 / 周(ISO)/ 月 三种粒度聚合,含活跃时长
- 预设范围 **近7天 / 近30天 / 近90天 / 全部** 联动切换;`report --from/--to` 可生成任意自定义范围
- **深色模式**:跟随系统,或用右上角按钮手动切换(记忆偏好)
- **空闲检测**:距上次键鼠输入超过阈值即视为空闲,睡眠期间不计时

## 托盘与提醒(track 模式)

- **系统托盘图标**:双击打开报表(**报表还没生成过时会先自动生成**);菜单还有
  "**生成报表并打开**"(重新生成并自动弹浏览器)和"退出";悬浮显示今日按键/点击数(每分钟刷新)
- **自动刷新报表**:默认每 60 分钟重新生成 report.html,托盘里看永远是最新数据
- **每日按键目标**:默认 20000 次,达成弹 Windows toast(每天只提醒一次,重启不重复)
- **久坐提醒**:默认连续活跃 45 分钟弹 toast 提醒起身;出现空闲即重新计时
- 都可用 CLI 参数调整或设 0 关闭,见下表

`echarts.min.js` 与 `report.html` 放在同一目录,断网也能打开。

## 配置

常量都在 `main.py` 顶部:

| 常量 | 默认 | 说明 |
|---|---|---|
| `APP_MODE` | `"process"` | 应用归组:`"process"`=进程名,`"title"`=窗口标题;也可用 `python main.py track --app-mode title` 临时切换 |
| `MOUSE_DPI` | 800 | 移动距离折算成米用的 DPI,按你的鼠标实际值修改 |
| `FLUSH_INTERVAL` | 10 | 内存缓冲落盘间隔(秒) |
| `IDLE_AFTER` | 60 | 空闲判定阈值秒数,超过即停止累计活跃时长 |
| `AUTO_REPORT_MINUTES` | 60 | track 期间自动重新生成报表的间隔分钟;0 = 关闭 |
| `DAILY_KEY_GOAL` | 20000 | 每日按键目标,达成弹 toast(每天一次);0 = 关闭 |
| `SIT_REMIND_MINUTES` | 45 | 连续活跃提醒起身的分钟数;0 = 关闭 |
| `TOP_KEYS` / `TOP_APPS` | 20 / 10 | 报表展示的 Top N |

## 单实例保护

`track` 按**数据库文件**做单实例保护(Windows 命名互斥量):对同一个
`data/stats.db` 重复启动会直接退出并提示,不会出现两个进程重复计数;
进程被强杀时互斥量由系统自动释放,不留死锁。

## 打包为 exe(免 Python 运行)

```powershell
pip install pyinstaller
pyinstaller --name input-tracker --onefile --console ^
  --add-data "template.html;." --add-data "echarts.min.js;." ^
  --hidden-import pystray._win32 --hidden-import pynput.keyboard._win32 ^
  --hidden-import pynput.mouse._win32 ^
  main.py
# 产物:dist\input-tracker.exe;重复打包可直接用仓库里的 input-tracker.spec:
# pyinstaller input-tracker.spec
```

- `dist\input-tracker.exe track` / `input-tracker.exe report` 用法与脚本版完全一致
- **双击 exe(不带参数)= 按默认配置直接开始记录,无需任何输入**;exe 是无窗口构建,
  双击后不弹任何命令行窗口,完全后台运行 + 托盘图标;想看控制台输出请用 `python main.py`
- **停止记录:托盘图标右键 → 退出**(无窗口模式没有 Ctrl+C)
- 同一数据库已有实例在记录时再次双击会静默退出,不会重复计数
- 数据和报表都生成在 **exe 所在目录**(不是解包临时目录):`exe旁\data\stats.db`、
  `exe旁\report.html`、`exe旁\echarts.min.js`(首次生成报表时自动从资源里补拷)
- 构建采用 `console=False`(无窗口):Win11 默认终端是 Windows Terminal 时,
  双击产生的控制台窗口由 WindowsTerminal.exe 托管,运行期无法隐藏,索性不分配控制台。
  代价是 exe 的 `report` 子命令没有控制台输出(报表照常生成并打开),要看输出用脚本版
- exe 与脚本版共用同一套单实例互斥量(按数据库路径),不会互相重复计数

## 数据与重置

- 数据库:`data/stats.db`(单表 `stats`,按 日期 × 进程 × 指标 × 键名 聚合计数)
- 想清零重新统计:删除 `data/stats.db` 后重新 `report` 即可
- 存储量极小:全年高强度使用也只有几 MB

## 已知边界

- 按键按"按下次数"计,按住不放的自动重复会照实累计
- 管理员权限运行的程序(如部分游戏)的前台进程可能解析为 `unknown`
- 鼠标移动距离是像素累计,折算米数依赖 DPI 假设,仅作参考
- 窗口标题模式下:超长标题截断到 120 字符入库、40 字符展示;无标题窗口退回记进程名;
  **切换模式只影响之后的记录**,库里已有的旧数据仍按当时的模式分组
- 活跃时长的空闲判定有阈值宽限:停止输入后阈值内(默认 60 秒,如读屏)仍算活跃
- 键盘热力图绘制 60% 主键区 + 方向键;F1–F12、导航区等未绘制键位在图下方给出合计
- toast 通知需要 Windows 10/11 且未禁用"通知助手";winotify 缺失时降级为控制台输出
- 自定义范围报表(`--from/--to`)是静态快照,顶部筛选行自动隐藏;恢复默认四档重新 `report` 即可
