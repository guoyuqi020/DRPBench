# 共享资源标注界面 · 设计规范

本文档是 `share_list_tool/web/`（`index.html` + `style.css` + `app.js`，原生 HTML/CSS/JS，无构建步骤）的实现依据。
配套静态样稿：`mockup.html`（示例程序为 `sv-benchmarks/c/goblint-regression/02-base_26-malloc_struct.c`，使用它真实的 share_list、race GT 和 hints：4 个资源、2 个字段资源、12 处使用点、1 条 race、4 条校验警告；顶栏与列表里的审阅进度是示例数字）。阅读顺序：本文档 → `API.md` → `ANNOTATION_GUIDE.md` → `schema.py`。

实现者不需要再问设计问题：凡是界面上能看到的东西，本文都给出了位置、颜色 token、状态和触发条件；凡是能操作的东西，本文都给出了手势、快捷键、对状态模型的修改和发出的 API 请求。文中标注 **[建议]** 的是可以由实现者调整的细节，其余为硬性要求。

---

## 1. 概述

### 1.1 目标与用户

- 用户：一名研究者，在本机浏览器里逐个核对 1038 个 share_list 单元（每个单元一个 JSON），每个单元看几十行到几万行 C 代码。目标是**把所有文件标成已审阅**，同时修正草稿里的错误。
- 第一优先级是**阅览进度**：随时能看到总进度、各套件进度，能一键跳到下一个未审阅文件，已审阅文件在列表里一眼可辨（绿色 + 对勾）。
- 第二优先级是**修正标注的效率**：在代码上直接划选/点击就能增改使用点，少打字。
- 所有界面文字为简体中文；代码、key、路径、op 字母（R/W/A）保持原文。

### 1.2 技术约束

- 纯静态文件，由 `server.py` 从 `share_list_tool/web/` 提供；只与 `API.md` 中的 5 个接口通信（`GET /api/units`、`GET /api/unit`、`GET /api/source`、`PUT /api/unit`、`GET /api/jobs`）。
- 不引入外部字体、脚本、库；图标全部用内联 SVG（§3.6）。
- 目标浏览器：Windows 侧 Chrome / Edge 最新版（本机 WSL 场景），可以使用 `color-mix()`、`:focus-visible`、`structuredClone()`、`ResizeObserver`、`requestAnimationFrame`。
- 设计分辨率 1440×900 起；最小可用宽度 1280（再窄时右栏折叠为覆盖层 **[建议]**，不做手机布局）。

### 1.3 术语（界面用词固定如下）

| 术语 | 含义 | 界面文案 |
|---|---|---|
| 单元（unit） | 拥有一个 share_list.json 的对象；普通单元 = 一个 `.c`，目录单元 = `ldv-linux-3.14-races` 下 13 个 `.c` | 文件 / 目录单元 |
| 套件（suite） | `sv-benchmarks/c` 下的一级目录名 | 套件 |
| 资源（resource） | `share_list` 中一条，key 为 `a` 或 `a.b` | 资源 |
| 字段资源 | key 含 `.` 的资源，level ≥ 2 | 字段 |
| 使用点（use） | 资源在某一行的访问记录 | 使用点 |
| 声明行 / 定义行 | `decl` / `impl` | 声明 / 定义 |
| race GT | 服务端映射到原始行号的 race 标注 | race 标注 |
| 待确认 | A 类使用点、分析备注、校验警告、预分析 flags 的集合 | 待确认 |

---

## 2. 信息架构

### 2.1 整体布局

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ 顶栏 (52px)：标题 · 总进度条 · 套件进度条 · 撤销/重做 · 上/下一个 · JSON · 保存 · 已审阅 │
├───────────┬──────────────────────────────────────────────┬───────────────────┤
│ 文件列表   │ 代码区                                         │ 右栏（标签页）      │
│ 280px     │  头部 40px：路径 · 成员标签 · 层级 · 图例 · 跳转   │ 资源 / race GT /    │
│ 可拖 220– │  代码（虚拟滚动，行高 22px）                     │ 待确认              │
│ 420       │  提示弹层（锚定在行上）                          │ 372px 可拖 300–520 │
├───────────┴──────────────────────────────────────────────┴───────────────────┤
│ 状态栏 (26px)：行列位置 · 统计 · 提交任务状态 · 快捷键提示                         │
└──────────────────────────────────────────────────────────────────────────────┘
```

- 用 CSS Grid：`grid-template-rows: 52px 1fr 26px; grid-template-columns: var(--left-w) 1fr var(--right-w)`。
- 左右栏宽度可拖拽（分隔条 5px，拖动时写入 `localStorage` 键 `sl.layout.left/right`，读取要 `try/catch`）。
- 高度：`html, body {height:100%}`，应用容器 `height:100%`，不使用 `100vh`。

### 2.2 各区域职责

| 区域 | 内容 | 何时变化 |
|---|---|---|
| 顶栏 | 总进度、套件进度、全局操作、保存/提交状态 | 进度随 `/api/units` 变化；操作按钮随 dirty/saving/job 状态变化 |
| 文件列表 | 筛选、搜索、按套件分组的单元行、已审阅标绿 | 打开文件时高亮当前行；保存/标记审阅后更新该行 |
| 代码区头部 | 当前单元路径、成员标签（目录单元）、层级筛选、资源图例、跳转行、代码/JSON 切换 | 打开文件、数据变化 |
| 代码区 | 带行号/标记的源码；提示弹层锚定于此 | 数据变化、滚动 |
| 右栏 | 三个标签页：资源、race GT、待确认 | 数据变化 |
| 状态栏 | 光标位置、统计、最近任务状态、快捷键 | 持续 |

### 2.3 右栏标签页

- **资源**（默认）：层级筛选 + 资源卡片树（§4.5）。
- **race GT**：仅当单元有 race 时显示数字角标；无 race 的文件该标签显示 "race GT（无）" 并在面板内给出一句说明。
- **待确认**：角标显示条目总数；为 0 时显示 "没有待确认条目"。
- JSON 编辑不在右栏，而是代码区的另一种模式（§4.8），通过头部的「代码 | JSON」切换或 `Alt+J`。

---

## 3. 视觉系统

### 3.1 设计原则

- **界面 chrome 保持中性，颜色留给数据**：按钮、标签、分隔线全部用无彩色的灰阶和墨色；唯一的彩色是语义色（已审阅绿、警告琥珀、错误红）和资源色。这样代码区里的任何颜色都只表示"某个资源"。
- **已审阅 = 绿色 + 对勾**，**未审阅 = 空心圆**：颜色永远是第二通道，形状是第一通道（色盲可用）。
- 资源用 **颜色 + 字母** 双通道：每个资源有一个字母（A、B、C…），字母出现在行号栏的操作标记、代码区头部的图例和资源卡片上；颜色只是辅助。
- 默认浅色主题，同时提供深色主题 token；跟随系统 `prefers-color-scheme`，顶栏有主题切换（浅 / 深 / 跟随系统，存 `localStorage` 键 `sl.theme`，通过 `data-theme` 属性生效）。

### 3.2 中性色与语义色（token）

```css
:root {                                   /* 浅色（默认） */
  --bg: #edf0f4;            /* 应用底色：列表底、面板外 */
  --surface: #ffffff;       /* 代码区、卡片、弹层 */
  --surface-2: #f5f7fa;     /* 面板头、输入框、表头 */
  --surface-3: #e8ecf1;     /* hover、按压 */
  --border: #d5dbe3;
  --border-strong: #b9c2cd;
  --fg: #1b2330;
  --fg-muted: #556170;
  --fg-faint: #8a95a5;
  --ink: #1b2330;           /* 主按钮底色 */
  --ink-fg: #ffffff;
  --focus: #3b82f6;         /* 仅用于 :focus-visible 焦点环 */
  --sel: #dbe7fb;           /* 文本选区、活动行 */
  --code-bg: #ffffff;

  --ok: #1a7f37;  --ok-bg: #d9f2df;  --ok-bar: #34a853;   /* 已审阅 */
  --warn: #9a6700; --warn-bg: #fff3c4;                   /* 警告、待确认 */
  --err: #cf222e; --err-bg: #ffe7e5;                      /* 错误 */
  --race: #1b2330;                                          /* race 标记：墨色图形 */
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { /* 深色值，见下 */ color-scheme: dark } }
:root[data-theme="dark"] { /* 同一组深色值 */ color-scheme: dark }
```

深色值：

```css
  --bg: #14181f; --surface: #1b2029; --surface-2: #222834; --surface-3: #2a3140;
  --border: #333b48; --border-strong: #4a5464;
  --fg: #e4e8ee; --fg-muted: #a4aebc; --fg-faint: #727d8d;
  --ink: #e4e8ee; --ink-fg: #14181f; --focus: #60a5fa; --sel: #2b3a55; --code-bg: #1b2029;
  --ok: #4cc26a; --ok-bg: rgba(52,168,83,.18); --ok-bar: #3fb950;
  --warn: #e3b341; --warn-bg: rgba(227,179,65,.14);
  --err: #f85149; --err-bg: rgba(248,81,73,.16);
  --race: #e4e8ee;
```

规则：所有组件只引用 token，不写死颜色；每个 token 先在 `:root` 定义，深色块只重定义 token。

### 3.3 资源调色板（12 色，色盲友好）

构成：**6 个色相 × 2 档明度**。色相避开了绿色（留给"已审阅"）、红色（留给"错误"）和琥珀（留给"警告"）；色相之间在红绿色盲（deuteranopia / protanopia）下仍可区分，同一色相的两档靠明度区分，明度在所有色盲类型下都保留。

| 序号 | 名称 | 浅色主题 | 深色主题 |
|---|---|---|---|
| 1 | 蓝 | `#1d5fbf` | `#78a8ff` |
| 2 | 靛 | `#6a40c8` | `#b39cff` |
| 3 | 洋红 | `#be29aa` | `#f484e6` |
| 4 | 橙棕 | `#c75f10` | `#ffa662` |
| 5 | 橄榄 | `#677f1e` | `#c0dd6a` |
| 6 | 青 | `#0f8a8a` | `#5fdada` |
| 7 | 浅蓝 | `#4f8fdc` | `#3b7ae0` |
| 8 | 浅靛 | `#9a78e8` | `#8462d9` |
| 9 | 浅洋红 | `#d95fcf` | `#c65dc3` |
| 10 | 浅橙 | `#ee8d40` | `#d9853f` |
| 11 | 浅橄榄 | `#86a83c` | `#8fa63e` |
| 12 | 浅青 | `#27a3a3` | `#2fa3a3` |

Token：`--res-1` … `--res-12`；派生：`--res-N-tint: color-mix(in srgb, var(--res-N) 10%, transparent)`（声明/定义行底色）、`--res-N-tok: color-mix(in srgb, var(--res-N) 20%, transparent)`（代码 token 底色）。在 `:root` 中用 JS 生成 `--res-N-tint/tok` 不必要，直接在 CSS 写 12 行即可。

分配规则：

- 资源按**显示顺序**编号（§4.5），第 i 个资源（从 1 起）用 `--res-{((i-1) mod 12)+1}`，字母为 `A`–`Z`（第 27 个起 `A1`、`B1`…，几乎不会出现）。
- 超过 12 个资源时颜色重复，**字母成为唯一通道**；代码区头部图例显示提示 "资源超过 12 个，颜色会重复，请点卡片定位"。实际数据中最多 49 个资源（`pthread-lit/mix*.oepc.c`），一行最多 7 个资源。
- 颜色和字母在一次打开期间稳定；保存后服务端会重排 `share_list`，字母可能变化，这是可接受的。

### 3.4 字体与排版

| 角色 | 字体栈 | 规格 |
|---|---|---|
| 界面 | `system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif` | 13px/1.45；标题 14px/600；小字 12px；标签 11px/500，字距 .02em |
| 代码、key、路径、行号、op | `ui-monospace, "Cascadia Code", "JetBrains Mono", Menlo, Consolas, "Liberation Mono", monospace` | 13px/22px；行号、统计数字加 `font-variant-numeric: tabular-nums` |

- 间距用 4px 基准：面板内边距 10px；卡片间距 6px；标签页高 32px。
- 圆角：按钮、输入框 6px；卡片 8px；弹层 10px；标记（chip）4px。
- 阴影只给弹层和模态框：`0 8px 28px rgba(0,0,0,.18)`；卡片用 1px 边框，不用阴影。

### 3.5 语法高亮（服务端返回的 pygments class）

服务端 `lines[i]` 是 pygments 的 HTML 片段，class 名固定，CSS 必须覆盖：

| class | 含义 | 浅色 | 深色 |
|---|---|---|---|
| `.c1`, `.cm`, `.c` | 注释 | `#6e7d8c` 斜体 | `#7d8590` 斜体 |
| `.k`, `.kd`, `.kn`, `.kp`, `.kc`, `.nb` | 关键字 / 内建名 | `#a626a4` | `#ff7b72` |
| `.kt` | 类型名 | `#0b7a75` | `#ffa657` |
| `.nf`, `.nc` | 函数名 / 类名 | `#0f5fbf` | `#d2a8ff` |
| `.n`, `.na`, `.nn` | 名字 | `#1b2330` | `#c9d1d9` |
| `.mi`, `.mf`, `.mh`, `.il` | 数字 | `#b45309` | `#79c0ff` |
| `.o` | 运算符 | `#556170` | `#ff7b72` |
| `.p` | 标点 | `#6e7d8c` | `#8b949e` |
| `.s`, `.sc`, `.sd`, `.s2` | 字符串 | `#b91c1c` | `#a5d6ff` |
| `.se` | 字符串转义 | `#7c3aed` | `#79c0ff` |
| `.cp`, `.cpf`, `.c1` 内的预处理 | 预处理 | `#9a6700` | `#ff7b72` |
| `.w` | 空白 | 无样式 | 无样式 |

注释色与资源色分离：注释永远是灰色，不在调色板内。

### 3.6 图标（内联 SVG，16px，`stroke="currentColor"`，1.5px 线）

`check-circle`（已审阅）、`circle`（未审阅）、`flag`（race）、`alert-triangle`（警告）、`x-octagon`（错误）、`search`、`chevron-down/right`、`undo`、`redo`、`code`、`braces`（JSON）、`branch`（git）、`arrow-up/down`（上/下一个）、`plus`、`trash`、`pencil`、`x`（关闭）、`spinner`（CSS 动画圆环）。实现为 `app.js` 中的 `icon(name)` 函数返回 SVG 字符串，或 `<symbol>` 雪碧图；不使用 emoji。

---

## 4. 组件与状态

### 4.1 顶栏

结构（从左到右）：

1. **标题**：`共享资源标注`（14px/600）+ 分支 chip `share-list-gt`（`--surface-2` 底、11px 等宽）。
2. **总进度**：`已审阅 37 / 1038`（等宽数字）+ 进度条 180px×8px（底 `--surface-3`，填充 `--ok-bar`，圆角 4px）。括号附 `已生成 328`（`exists` 为 true 的数量）。
3. **套件进度条**：一条 12px 高的水平分段条，占满剩余宽度；每个套件一段，宽度 ∝ 单元数（最小 6px），段内填充比例 = 已审阅/总数，颜色同上；段间 2px 间隙。悬停显示 tooltip：`pthread · 已审阅 3 / 64 · race 40 · 待确认 12`。点击某段：文件列表滚动到该套件并只展开它（不改变筛选）。当前文件所在套件的段下方有 2px 墨色下划线。
4. **历史**：撤销、重做按钮（图标 + 文字「撤销」「重做」），不可用时 `disabled`（透明度 .45）。
5. **导航**：上一个 `[`、下一个 `]`。
6. **视图**：`代码 | JSON` 分段开关；「JSON」模式时按钮为选中态。
7. **主题**：一个图标按钮循环 浅 → 深 → 跟随系统。
8. **状态 pill**（§4.10）：显示 dirty / saving / job 状态；无状态时显示上一次成功提交的时间 `已提交 14:02`。
9. **主操作**：
   - `保存并提交`（Ctrl+S）：墨色实心按钮，`--ink` 底 `--ink-fg` 字；dirty 为 false 或有校验错误或正在保存时 `disabled`。
   - `标记已审阅`（Ctrl+M）：绿色实心按钮（`--ok-bar` 底、白字）；已审阅时变为描边按钮 `已审阅 ✓`，点击弹出一个两选项菜单：`取消已审阅`、`重新标记`（刷新时间）。目录单元：按钮文字为 `标记当前文件已审阅`，已审阅成员可单独取消。

顶栏按钮一律 30px 高，图标 + 文字；快捷键以 `title` 提示。

### 4.2 文件列表（左栏）

从上到下：

1. **筛选行**（高 32px，5 个分段 chip）：`全部` / `未审阅` / `已审阅` / `有警告` / `含 race`。单选；选中 chip 为墨色实心。定义：
   - 未审阅：`!reviewed`
   - 已审阅：`reviewed`
   - 有警告：`uncertain > 0 || a_uses > 0 || races_covered < races`（`/api/units` 目前不返回校验警告数；见 §12 的 API 缺口）
   - 含 race：`races > 0`
2. **搜索框**：占位符 `搜索文件名、路径或资源 key（/）`；输入 150ms 防抖后过滤：匹配 `json` 路径（不区分大小写）或任一成员文件名。搜索不匹配 hint 名称（列表里没有 key 数据）。
3. **`下一个未审阅 (N)`** 按钮：通栏描边按钮，点击跳到下一个未审阅单元（§5.9）。
4. **套件分组列表**：每组的组头（可折叠）：`▸ pthread  3 / 64`，右侧小进度条 60px。组头行高 28px。
5. **单元行**（高 26px）：
   ```
   [✓] bigshot_p.c                      ⚑2 !1
   ```
   - 左：状态图标。已审阅：绿色实心对勾圆 `--ok`，整行底色 `--ok-bg`，文件名 `--ok` 色 600 字重；未审阅：空心圆 `--fg-faint`。
   - 中：文件名（basename，等宽 12px）；目录单元显示 `ldv-linux-3.14-races/` + 小字 `13 个文件 · 0/13`。
   - 右：小徽标（11px，无图标时隐藏）：`⚑n` race 数（墨色）、`!n` 待确认数 = `uncertain + a_uses`（琥珀色）、`未生成`（灰色 chip，`exists:false`）。
   - 行状态：`hover` 底 `--surface-3`；`active`（当前打开）底 `--sel`、左侧 3px 墨色竖条；`filtered-out`（当前筛选下不显示）直接不渲染；`not-generated` 文件名 `--fg-faint`。
   - 滚动：虚拟化不是必需（1038 行 DOM 可接受），但建议只渲染已展开的套件。

### 4.3 代码区头部（40px）

从左到右：

1. 面包屑：`goblint-regression / 02-base_26-malloc_struct.c`（等宽 12px；套件名可点击 = 在列表中定位）。
2. 目录单元：**成员标签**条（可横向滚动）：每个成员一个标签，显示缩短的文件名（超过 28 字符时中间用 `…`），已审阅成员带绿色对勾，当前成员为选中态（底 `--surface`、上边 2px 墨色）。
3. **层级筛选** chip 组：`全部` `1 层` `≤2 层` `≤3 层`（§4.5）。
4. **图例**：每个资源一个 chip `A d`（字母方块用资源色，白字；key 等宽），点击 = 选中该资源（同点卡片）。
5. 右侧：`跳转行 [    ]`（输入行号回车；Ctrl+G 聚焦）、`代码 | JSON` 切换（与顶栏同步）。

### 4.4 代码区（核心）

#### 行结构

每行是一个 `div.line`，高 22px，`display: grid; grid-template-columns: 48px 72px 14px 1fr`：

| 列 | 内容 | 说明 |
|---|---|---|
| 行号 | 右对齐行号，`--fg-faint`，可点击（打开提示弹层）；hover 时 `--surface-3` 底、行号变 `--fg` | `position: sticky; left: 0`，背景不透明 |
| 操作标记 | 该行每个有使用点的资源一个 chip：`A RW`（字母方块 14px，资源色底白字；op 字母 10.5px 等宽资源色）| `position: sticky; left: 48px`；超过 2 个 chip 显示 `+n`；chip 可点击（打开弹层并定位到该使用点）|
| race | race 旗标（§4.4）| sticky，`left: 120px` |
| 代码 | `<code>` 内放 pygments 片段 + token 标记 + 行尾标签 | `white-space: pre`，不换行 |

所有 sticky 列的背景色必须与行背景一致（包括声明行底色、活动行底色），用 `background: inherit` 不够，需在 `.line` 上用 CSS 变量 `--line-bg` 并让 sticky 列引用它。

整行底色（互斥优先级）：活动行 `--sel` > 声明/定义行 tint > 透明。

#### 声明 / 定义行

- 底色：`--res-N-tint`（该行只有资源 N 声明/定义时）；多个资源同在一行声明时，底色取序号最小的资源的 tint，左侧竖条按资源分段。
- 左侧竖条：3px，资源色；多资源时等高分段。
- 行尾标签（代码文本之后，12px）：`声明`（仅 decl）、`定义`（仅 impl）、`声明/定义`（两者同行）。颜色 `--fg-muted`；前面加对应字母 `A 声明/定义`。

#### 使用点下划线

- 在代码列底部 3px 高的条：`.useg` 容器 `position:absolute; left:0; right:0; bottom:0; display:flex`；该行每个有使用点的资源一个分段，`flex:1`，`border-bottom:3px solid var(--res-N)`；`indirect` 为 `border-bottom-style: dashed`，`direct` 为 `solid`。
- 同一行有 n 个资源就分 n 段，顺序与 chip 一致；鼠标悬停某段时 tooltip 显示 `A d · R W · direct`。
- 被隐藏的层级（§4.5）不绘制分段。

#### 代码 token 标记（增强）

- 对 `direct` 使用点：把行内写出该资源路径的标识符包成 `<mark class="tok" style="--c: var(--res-N)">`：底色 `color-mix(in srgb, var(--c) 20%, transparent)`，`border-bottom:2px solid var(--c)`，圆角 2px。
- 算法（只处理 pygments 的 `<span class="n">…</span>` / `nf` / `nn` token，不碰注释、字符串、`.w`）：
  1. 把行 HTML 拆成 token 序列（正则 `/<span class="(\w+)">([^<]*)<\/span>|([^<]+)/g`）。
  2. 从左到右识别标识符链：`ident` 后面若紧跟（可含 `->`、`.`、`[...]`、`(*…)`、`)`）另一个 `ident`，则拼接成路径；用与 `schema.canonical_key` 相同的规则规范化（去掉 `[...]`，`->` 和 `.` 都变成 `.`）。
  3. 对每个路径 p，找 key == p 且在该行有 direct 使用点的资源；找到就给链上的每个 ident token 包上 mark（同一链用同一资源色）。根 ident 同时也匹配 key == 根名 的资源时，取 level 最小的那个。
  4. `sizeof(...)`、`_Alignof(...)` 括号内的 ident 不标记。
- 此标记在每行创建时计算（在虚拟滚动中是逐行的，成本可控）；它是行级下划线的补充，不是替代。

#### race 标记

- 行号列右侧 14px 列放旗标 SVG（11×11）：
  - 该行是某条 race 某一侧的候选行，且该侧已覆盖：实心旗，`--race` 色。
  - 未覆盖：空心旗，`--warn` 色，底 `--warn-bg` 小方块。
- 悬停 tooltip：`race GT：d->y（key d.y）· A 侧候选行 · 已覆盖：d.y 在此行有 W`。
- 同一行属于多条 race 时只画一个旗，tooltip 列出全部。

#### 非代码行

空行、注释行（pygments `.c1`）、预处理行照常渲染；空行的 `<code>` 内容为空字符串，行高不变。注释中出现的资源名不标记（token 标记算法跳过 `.c1`）。

#### 活动行与键盘焦点

- 点击代码文本或用 ↑/↓/J/K 设置活动行（`--sel` 底色，行号列 2px 墨色左竖条），代码容器获得焦点（`tabindex=0`，焦点环只在 `:focus-visible` 时显示）。
- 双击代码文本不打开弹层（避免与选择冲突）；只有 §5.1 的三种手势打开弹层。

#### 悬停

- 悬停 chip / 下划线分段 / 图例 chip：tooltip（原生 `title` 即可）。
- 悬停声明行尾标签：tooltip `A d · 声明 = 定义 · 第 17 行`。

#### 选中资源时的强调

`state.focusRes` 不为空时：

- 含有该资源使用点或声明/定义的行：保持原样，下划线分段加粗到 4px，chip 加 1px 墨色描边。
- 其他行：所有资源色元素（chip、分段、tint、token）透明度降到 .25，代码文本不变。
- 右栏其他卡片：`.dimmed`（透明度 .5，hover 恢复）。
- 图例中该资源 chip 为选中态（墨色描边）。
- 再次点击卡片、按 Esc 或点击代码空白处取消。

### 4.5 资源面板（右栏「资源」标签页）

#### 头部

- 左：`资源 4`（字段 2）。
- 右：`显示层级：全部`（只读回显）。**层级筛选** chip 组本身位于代码区头部（§4.3）：`全部 | 1 层 | ≤2 层 | ≤3 层`（单选）。「N 层」= 只显示 level ≤ N 的资源卡片（字段卡片隐藏，根卡片保留），并且代码区只绘制这些层级的下划线、chip 和 token 标记（声明/定义行 tint 仍保留所有层级，但被隐藏的资源 tint 不画）。默认 `全部`。

#### 卡片树

显示顺序（即颜色与字母的分配顺序）：

1. 先按**根资源**分组：根资源按 `(decl 行号升序, null 放最后, key)` 排序。
2. 每个根资源后面紧跟它的字段资源，按 `(level, key)` 排序。
3. 根卡片有一个折叠按钮（`▾/▸`），折叠时隐藏其所有后代卡片（不影响代码区绘制）。

根卡片与字段卡片视觉相同，字段卡片左边多一条 2px 的父资源色竖线并缩进 10px，key 显示为 `d.x`，并有一个小标签 `字段`。

#### 卡片内容

```
┌───────────────────────────────────────────────┐
│ [C] d                         global heap   1 层 │  ← 字母方块、key（等宽 13px/600）、type 徽标、层级
│     声明 17 · 定义 17            使用 6 处  R4 W3 │  ← 可点击的行号引用；使用统计
│     23 RW direct  24 RW direct  33 W direct  34 R  │  ← 使用点 chip 列表（可换行）
│     39 R direct  41 R indirect                       │
│                              [编辑]  [删除]         │  ← hover 时出现
└───────────────────────────────────────────────┘
```

- **type 徽标**：`global` / `static` / `escape_local` / `heap`，11px 等宽，`--surface-2` 底；`heap` 徽标有资源色文字。
- **层级**：`1 层` / `2 层`，`--fg-faint`。
- **行号引用**：`声明 17` 点击 → 滚动到第 17 行并设为活动行；`定义 null` 显示 `定义 —`（灰色，不可点）。目录单元中若 decl 指向其他成员文件，显示成员短名 `声明 iowarrior…:17`，点击切换成员标签并跳转。
- **使用点 chip**：`23 RW direct`，资源色文字，底色 `--res-N-tint`；`indirect` 的 chip 用虚线边框。点击 → 滚动到该行、设为活动行、打开弹层并定位到这个使用点（编辑态）。使用点多于 8 个时先显示 8 个和一个 `+n 更多`，点击展开。
- **使用 0 处**：显示琥珀色提示 `没有使用点`。
- **使用统计**：`R4 W3` 表示各 op 出现的使用点数（含该 op 的使用点数），等宽数字。
- 卡片状态：`default`（1px `--border`）；`hover`（边框 `--border-strong`，显示操作按钮）；`selected`（`focusRes`，墨色 1.5px 描边，背景 `--surface-2`）；`dimmed`（§4.4）；`editing`（§4.5 编辑态）；`invalid`（编辑态下有错误，红色边框）；`has-warning`（该资源有待确认条目时左上角琥珀色小三角）。

#### 卡片编辑态

点「编辑」后卡片内容替换为表单（其余卡片不变）：

| 字段 | 控件 | 校验 |
|---|---|---|
| key | 文本输入，等宽 | 非空；匹配 `/^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$/`；若 key 含 `.`，父资源必须存在（否则提示「需要父资源 d」并提供按钮「同时创建父资源」） |
| type | 4 个复选框：`global` `static` `escape_local` `heap` | storage 三者恰好一个；结果按 `global/static/escape_local` 在前、`heap` 在后的顺序存储 |
| decl | 输入框接受 `17`、`path:17`、`null`、留空（= null） | 格式与行号范围（§9） |
| impl | 同上 | 同上 |

- 改 key 时，若该资源有后代字段，显示提示「同时把 2 个字段资源的 key 改为 `e.x`、`e.y`」，确认后一并修改（同一个撤销步骤）。
- 改 key 后若与另一条资源 (key, decl) 重复，阻止保存并提示。
- 按钮：`保存`（ Enter ）、`取消`（ Esc ）。保存成功 = 一个撤销步骤，卡片回到显示态，代码区与图例立即重绘。

#### 删除资源

点「删除」→ 卡片内联确认条：`删除资源 d 及其 6 处使用点？`（有后代时：`同时删除字段 d.x、d.y`）`[删除] [取消]`。删除是一个撤销步骤；若删除的是 race GT 引用的 key，确认条额外提示「race GT 引用了这个资源」。

### 4.6 行级提示弹层（popup）

#### 触发与锚点

- 打开时记录 `anchor = {line, rect}`；弹层定位在行下方 4px，左边缘对齐操作标记列的右端（即 x = 134px 相对代码区），若下方空间不足（弹层高度 > 行下方剩余高度且上方空间更大）则放在行的上方；水平方向若超出代码区右边缘则左移。弹层宽度 440px，最大高度 `min(70vh, 640px)`，内容超出时内部滚动。
- 弹层打开时 `state.popup` 非空；同时打开的弹层最多一个。

#### 结构（从上到下）

```
第 41 行 · printf("%d\n",z->y);                       [×]
──────────────────────────────────────────────────────
候选：
 ◉ C  d.y   已有使用点 · R · indirect · 2 层      [编辑] [移除]
 ○  A  d     已有使用点 · R · indirect · 1 层      [编辑] [移除]
 ○  +  z     新建资源 · 局部变量（第 31 行）是 d 的别名，按指南不计入
──────────────────────────────────────────────────────
key [d.y      ▾]   层级 2（由 key 决定）
type ☑ global ☐ static ☐ escape_local ☑ heap
声明 [12]   定义 [17]
op  ☐ R  ☑ W  ☐ A        访问方式 ◉ indirect ○ direct
依据：symtool 预分析 access d.y@41 = R（indirect，经别名 z）
                                     [取消]  [接受 (Enter)]
```

#### 候选列表

按以下顺序生成，每项一行，去重：

1. **已有使用点**：该行（当前成员）上每个使用点一行。徽标用资源字母方块；文字 `已有使用点 · R · indirect · 2 层`；行内按钮 `编辑`（在下方表单载入这个使用点）和 `移除`（直接删除该使用点，一个撤销步骤，候选行消失；若资源不再有使用点，卡片显示「没有使用点」）。
2. **预分析访问**（有 hints 时）：`hints.access[line]` 中尚未出现在 1 的 key。文字 `预分析 · RW · direct`。
3. **行内标识符**：行文本（去掉注释、字符串、`sizeof(...)`）中的标识符，按出现顺序，满足以下任一且未出现在 1、2：是某资源的 key（用 `direct_pattern` 判断字段路径）、是某资源 key 的根名、在 `hints.names` 中（kind 任意）。文字：`匹配资源 d` / `变量声明：global，第 19 行` / `局部变量（第 31 行）`。
4. **划选的文本**中的第一个标识符若不在上面任何一项里，也加一行 `新建资源 z`。
5. 若以上全空：显示一行 `新建使用点`，表单 key 为空，焦点在 key 输入框。

每行左侧是单选圆点；点击行 = 选中并把预填值载入表单；**默认选中第一项**。第一项是「已有使用点」时表单为编辑态（按钮文字 `保存`），否则是新建态（按钮文字 `接受`）。

#### 表单字段与预填规则

| 字段 | 控件 | 预填（按候选来源） |
|---|---|---|
| 行号 | 顶部只读文本；多行划选时为 `第 23–25 行`（接受时对范围内每一行各加一条使用点，op/访问方式相同） | 触发行 |
| key | 文本输入 + `<datalist>`（所有资源 key + hints 名）| 候选 key；新建时为标识符或空 |
| 层级 | 只读 | `key.split(".").length` |
| type | 4 个复选框 | 已有资源：沿用；否则 hints.names：`global`→global、`static`→static、`local/param`→escape_local；`heap`：已有资源带 heap，或该行文本含 `malloc\|calloc\|realloc` 且该名字 `ptr:true`，或该名字在文件中被赋予分配函数结果（§8.3 规则 H3，结果按 key 缓存） |
| decl | 输入框 | 已有资源：沿用；否则 hints.names 中 kind 为 global/static 的条目行号；local/param：条目行号；都没有：留空 |
| impl | 输入框 | 同 decl；decl 行文本以 `extern` 开头时 impl 留空 |
| op | R / W / A 三个复选框 | 已有使用点：其 op；预分析：access 的 op；否则 §8.2 推断 |
| 访问方式 | direct / indirect 单选 | 已有使用点：其 type；预分析：access.direct；否则 `direct_pattern(key)` 能匹配行文本 → direct |
| 依据 | 一行只读文字 | §8.4 |

- 所有字段可改；key 改动时层级实时更新；type 改成无 storage 时接受按钮 `disabled` 并提示。
- 字段级校验（§9）：错误显示在字段下方红字，接受按钮 `disabled`。
- 字段说明 tooltip：type 复选框、op 复选框、访问方式各有 `title`，内容取自 `ANNOTATION_GUIDE.md` 的一句话（见 §11 文案表）。

#### 「接受 / 保存」的语义

1. 校验表单（§9 规则 U1–U8）。
2. 定位资源：按 `(key, decl)` 精确匹配已有资源；否则按 key 匹配（取 decl 最小行号者）；都没有则**创建资源** `{key, type, decl, impl, use: []}`（若 key 含 `.` 且父资源不存在：按 §4.5 的提示提供「同时创建父资源」，父资源 type = 表单 type 去掉 heap？不，沿用表单 type，decl/impl 同表单）。
3. 对行号范围内的每一行调用 `addUse(res, member, line, op, access)`（§6.3），与 `schema.add_use` 语义一致：同一行同一 level 合并 op（顺序 R, W, A），direct 覆盖 indirect。
4. 记一个撤销步骤 `添加使用点 d.y@41`，关闭弹层，重绘代码区、资源卡片、race 面板、待确认。

#### 新建资源

候选 3/4/5 的任何一项接受时都会按上面第 2 步创建资源；卡片树中立即出现，字母按显示顺序重新分配（这会改变其他资源的字母，可接受）。

#### 关闭

Esc、点 × 、点击弹层外的代码区（不触发新的打开）。弹层打开时快捷键除 Enter/Esc/Tab 外全部忽略。

### 4.7 race GT 面板

每条 race 一张紧凑卡片：

```
race 1   变量 d->y   → 资源 d.y                          ✓ 已覆盖
  A 侧   第 24 行 ✓   d.y：W（indirect）
  B 侧   第 41 行 ✓   d.y：R（indirect）
  原始标注行（格式化后）15 / 29
```

- 侧的候选行有多个时全部列出：`第 18, 30 行`，每个行号单独显示覆盖状态；任一行覆盖即该侧覆盖。
- 覆盖判定与服务端 `validate._has_use` 一致：在 `race.file` 成员中、候选行上、key 为 `race.key` 或其任一前缀的资源有使用点。每次数据变化后即时重算。
- 未覆盖的侧：琥珀色 `✗ 未覆盖`，并提供按钮 `在此行添加使用点`（打开弹层，行 = 第一个候选行，预选「新建使用点」并预填 key = race.key、op 由 §8.2 推断）。
- 若 `race.key` 没有任何资源：卡片顶部显示红字 `资源 d.y 不存在`，按钮 `创建资源并添加使用点`（弹层新建态）。
- 若 `shared_variable` 与代码不一致（分析备注常见），在卡片下方显示对应的 `notes` 文字。
- 点击行号 → 跳转。无 race 时面板显示 `这个文件没有 race 标注。` 和一句说明（race GT 只覆盖 226 个 racing 程序）。
- 面板顶部汇总：`1 条 race · 已覆盖 1 · 未覆盖 0`。

### 4.8 待确认面板

分组显示，每组可折叠，组头有计数：

| 组 | 来源 | 条目样式 | 点击行为 |
|---|---|---|---|
| A 类使用点 | `data.share_list[*].use[*]` 中 `op` 含 `A` | `A myglobal1 第 23 行 · direct · 资源 B` | 跳到行、打开弹层编辑态 |
| 分析备注 | `notes[]`：`{file, key, line, issue}` | `⚠ key 第 line 行：issue` | 跳到行；若该行该 key 的使用点已不存在则条目半透明并标 `已失效` |
| 校验警告 | `warnings[]` 字符串 + 客户端镜像校验（§9）产生的警告 | `! 文本`；能解析出 `key: line 文件:行` 的加跳转 | 跳到行并选中资源 |
| 预分析 flags | `hints[member].flags[]`：`{line, kind, detail}`，kind 译为中文（§11） | `⚑ kind 中文 · 第 line 行 · detail` | 跳到行 |

- 校验错误（`errors[]` 或客户端错误）单独置顶为红色组 `错误（必须修复才能保存）`。
- 条目为 0 的组显示 `无`。整个面板为空显示 `没有待确认条目。`
- 客户端能实时重算的组（A 类使用点、校验警告）在每次数据变化后更新；备注与 flags 来自服务端，只在打开单元时加载。

### 4.9 JSON 编辑器（代码区模式）

- 切换到 JSON 模式时，代码区显示：头部不变；主体为 `<textarea>`（等宽 13px/20px，`spellcheck=false`，`wrap=off`，制表符宽 2），内容为 `canonicalText(state.data)`（§6.4，与服务端 `schema.canonical_text` 一致的格式）；顶部一行只读说明 `reviewed / reviewed_at / reviewed_members 由服务端维护，这里的修改会被忽略`。
- 底部工具条：`应用 (Ctrl+Enter)`、`放弃修改`、状态文字。
- 实时反馈（输入后 150ms）：
  1. 语法错误：`JSON 语法错误：第 12 行第 5 列：Expected ',' …`（红）。
  2. 语法正确：运行客户端校验（§9）。有错误：`3 个校验错误`，下方列出；有警告：`2 个警告`（琥珀）。都没有：`校验通过`（绿）。
  3. 与当前状态比较：`与界面数据一致` / `有 N 处差异`。
- 「应用」：有语法错误或校验错误时 `disabled`；否则把解析出的 `share_list` 写入状态（`reviewed*` 字段忽略），记一个撤销步骤 `编辑 JSON`，自动切回代码模式。
- 从 JSON 模式切回代码模式（不应用）时 textarea 内容丢弃；再次进入时重新生成。
- 在 JSON 模式下，保存（Ctrl+S）先自动应用（若通过校验）再保存；若有错误则提示。

### 4.10 状态 pill、toast、模态框

**状态 pill**（顶栏，保存按钮左侧，高 22px）：

| 状态 | 样式 | 文案 |
|---|---|---|
| clean | 无 | `已提交 14:02`（灰）或空 |
| dirty | 琥珀点 + 文字 | `未保存` |
| saving | 旋转圈 | `保存中…` |
| job queued | 灰底 | `提交排队中` |
| job running | 旋转圈 | `正在提交并推送…` |
| job done | 绿底 | `已提交并推送 ✓ 14:03` |
| job skipped | 灰底 | `没有改动，未提交` |
| job failed | 红底 + 按钮 | `提交失败：<message>` `[重试]` |

dirty 与 job 状态可以同时显示（先保存后继续修改）：此时显示两个 pill，左 dirty 右 job。

**toast**：底部居中，距状态栏 12px，高 32px，4 秒自动消失，可堆叠 3 个；用于「已保存」「已复制」「全部文件都已审阅」「网络错误：无法连接服务端」等瞬时反馈。

**模态框**（居中，宽 440px，遮罩 `rgba(0,0,0,.35)`）用于三种确认：

1. 有未保存修改时切换文件：`当前文件有未保存的修改` → `保存并继续` / `放弃修改` / `取消`。
2. 保存前发现磁盘上的文件已被修改（§6.6）：`文件在磁盘上已被其他进程修改` → `覆盖保存` / `重新加载（丢弃本地修改）` / `取消`。
3. 服务端返回错误且无法就地展示时。

---

## 5. 交互规范

所有鼠标手势只在代码区（`.line` 的范围内）生效；所有快捷键遵守 §5.12 的输入焦点规则。

### 5.1 划选代码 → 弹层

- 监听代码容器的 `mouseup`（以及触控的 `pointerup`）：若 `getSelection()` 非折叠、且 `anchorNode/focusNode` 都在 `.line` 内，则打开弹层。
- 行范围：对选区的 `range.getClientRects()` 的首尾矩形，用 `document.caretRangeFromPoint(x, y)` 或行元素的 `getBoundingClientRect()` 反查行号；取最小行和最大行。
- 候选：按 §4.6 顺序 1–4 生成；其中第 4 项的「划选文本」= 选区.toString()。
- 选区保留（不清除）直到弹层关闭。
- 只划选空白或只有标点时不打开弹层。

### 5.2 点击行号 → 弹层

- 行号列是 `<button class="ln">`，点击打开弹层（候选 §4.6 顺序 1–3、5）；若该行没有任何候选，表单 key 为空且 focus 在 key 输入框。
- 点击行号同时把该行设为活动行。

### 5.3 点击操作标记 chip → 弹层

- chip 带有 `data-res`、`data-line`；点击打开弹层并直接选中该资源在该行的使用点（编辑态，表单已载入）。
- `+n` chip 点击：打开弹层（候选列表包含全部 n 个）。

### 5.4 点击代码文本

- 单击：设置活动行，清除 `focusRes`（若存在）。
- 不打开弹层。

### 5.5 资源卡片

- 单击卡片主体：`focusRes` = 该资源（再次点击取消）。
- 「编辑」进入编辑态；「删除」弹内联确认。
- 使用点 chip、声明/定义行号：跳转（§4.5）。
- 折叠按钮：切换该根的后代显示。

### 5.6 文件列表

- 单击行：打开该单元；有未保存修改时先弹模态框。
- 双击行：同单击（不额外处理）。
- 目录单元行：单击打开该单元，默认激活上次查看的成员（`localStorage` 键 `sl.dir.member`），否则 `members[0]`。
- 套件组头：折叠/展开；组头右侧进度条 tooltip 同套件进度条。
- 筛选 chip、搜索框：见 §4.2；按 `/` 聚焦搜索框，Esc 清空并失焦。

### 5.7 成员标签（目录单元）

- 单击：切换当前成员（加载该成员源码、重建行索引、滚动到上次位置或第 1 行）。
- 右键或长按：浏览器菜单（不做处理）。
- 切换成员不触发未保存提示（同一单元、同一份数据）。

### 5.8 保存并提交（Ctrl+S / 按钮）

流程见 §6.5。快捷键必须 `preventDefault()`（拦截浏览器保存对话框）。

### 5.9 下一个未审阅（N / 按钮）

- 候选范围：当前套件筛选生效时（用户点击过套件进度条或组头）为该套件，否则为全部单元；顺序 = 列表顺序（套件字典序，套件内路径字典序）；从当前单元之后开始查找，到末尾则回到开头；忽略「未审阅/已审阅/有警告/含 race」筛选和搜索词。
- 条件：`!reviewed && exists`。**[建议]** 设置项「包含尚未生成的文件」默认关。
- 找到：打开该单元（有未保存修改先弹模态框），列表滚动到该行。
- 找不到：toast `没有未审阅的文件了`。

### 5.10 标记已审阅（Ctrl+M / 按钮）

1. 若有客户端校验错误：toast `有校验错误，修正后才能标记` 并切换到待确认面板。否则：
2. 先执行保存（§6.5），PUT 时附带 `mark_reviewed: [当前成员路径]`（普通单元为其源文件路径）。保存成功即完成，不单独再发请求。
3. 成功后：列表该行变绿（普通单元）或目录单元的计数 `3/13` 更新并变绿一个成员标签；顶栏进度 +1；若设置项「标记后自动跳到下一个未审阅」为开（默认开），调用 §5.9。
4. 已审阅文件再次编辑并保存：服务端会刷新 `reviewed_at`，界面不变。
5. 取消已审阅：按钮菜单 → `取消已审阅`：保存（无修改时不发 PUT 也要发——见 §6.5 的「仅改审阅状态」）并附带 `unmark_reviewed: [成员路径]`。

### 5.11 撤销 / 重做

- Ctrl+Z 撤销，Ctrl+Shift+Z 或 Ctrl+Y 重做；只在 `share_list` 编辑上生效（审阅状态、视图状态不进栈）。
- 栈上限 100 步；新编辑清空重做栈。
- 撤销后弹层关闭、`focusRes` 保留（若资源仍存在）。

### 5.12 快捷键总表

| 键 | 动作 | 条件 |
|---|---|---|
| Ctrl+S | 保存并提交 | 任何位置（拦截默认） |
| Ctrl+M | 标记已审阅 | 非输入焦点 |
| Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y | 撤销 / 重做 | 非输入焦点（textarea 内的撤销交给浏览器） |
| `[` / `]` | 上一个 / 下一个文件（列表顺序，受筛选影响） | 非输入焦点 |
| N | 下一个未审阅 | 非输入焦点 |
| / | 聚焦搜索框 | 非输入焦点 |
| Ctrl+G | 聚焦「跳转行」 | 非输入焦点 |
| Alt+J | 切换 代码 / JSON | 非输入焦点 |
| ↑ / ↓ / K / J | 移动活动行 | 代码容器有焦点，非输入焦点 |
| Enter | 在活动行打开弹层 | 代码容器有焦点 |
| Esc | 关闭弹层 → 取消资源选中 → 清空搜索并失焦 → 关闭模态框 | 按顺序尝试 |
| Enter | 接受弹层表单 | 弹层打开 |
| Tab / Shift+Tab | 弹层内正常切换焦点 | 弹层打开 |
| Ctrl+Enter | 应用 JSON | JSON 模式 |

**输入焦点规则**：事件目标在 `input, textarea, select, [contenteditable], datalist` 内时，除 Ctrl+S 和弹层内的 Enter/Esc 外，一律不处理快捷键；Ctrl+S 在 JSON textarea 内先应用再保存（§4.9）。弹层打开时，除弹层自己的键外全部忽略。所有 `keydown` 监听绑定在 `document`，统一经过 `isTyping(e)` 判断。

### 5.13 其他手势

- 拖动左右栏分隔条：调整宽度（§2.1），拖动中显示 1px 墨色参考线。
- 滚轮在代码区：默认纵向滚动；Ctrl+滚轮不拦截（浏览器缩放）。
- 中键点击行号：不处理。
- 右键：不拦截。

---

## 6. 客户端状态模型

### 6.1 状态对象

```js
state = {
  units: [],                 // GET /api/units 的 units 数组（原样保存）
  list: {                    // 文件列表视图状态（不进撤销栈）
    filter: 'all',           // all | unreviewed | reviewed | warnings | races
    search: '', suite: null, // suite = 套件进度条/组头点击后的定位（不是筛选）
    collapsed: Set, nextIncludeMissing: false, autoAdvance: true,
  },
  unit: null,                // 当前单元 {json, members, dirUnit, exists, races, hints, notes, errors, warnings}
  member: null,              // 当前成员路径
  data: null,                // 当前编辑中的 share_list.json 对象（含 reviewed* 字段，但那些字段只读）
  loadedShareList: null,     // 打开或上次保存成功时的 share_list 深拷贝，用于 §6.6 的冲突检测
  savedShareList: null,      // 上次保存成功时的 share_list，用于计算 dirty
  source: Map,               // 成员路径 → {lines: string[], nlines}，LRU 最多 6 个成员
  view: {                    // 视图状态（不进撤销栈）
    mode: 'code',            // code | json
    focusRes: null,          // 资源在显示顺序中的索引，或 null
    levelMax: 0,             // 0 = 全部；1/2/3 = 只显示 ≤ 该层级
    activeLine: null, scrollTop: 0, scrollLeft: 0, collapsedRoots: Set, rightTab: 'resources',
    dirScroll: {},           // 成员路径 → 上次滚动位置
  },
  popup: null,               // {member, lineFrom, lineTo, anchorRect, candidates, selected, draft, existing}
  undo: [], redo: [],        // [{label, before, after}]，before/after 是 share_list 的深拷贝
  save: {dirty: false, saving: false, lastError: null},
  job: null,                 // 最近的 job {id, state, message, time}
  jobPollTimer: null,
}
```

### 6.2 派生索引（每次 `data` 变化后重建，纯函数 `buildIndex(data, member, unit)`）

- `order`：资源显示顺序（§4.5）→ `[resIdx...]`；`letterOf[resIdx]`、`colorOf[resIdx]`。
- `usesByLine`：`Map<lineNo, [{resIdx, op, type, level}]>`（只含当前成员的使用点）。
- `declByLine`：`Map<lineNo, [resIdx...]>`（decl 或 impl 在该行，附 decl/impl 标志）。
- `raceByLine`：`Map<lineNo, [raceRef...]>`；`raceStatus`：每条 race 每一侧的覆盖状态（§4.7 规则）。
- `toConfirm`：§4.8 的四组条目。
- `clientErrors / clientWarnings`：§9 的结果。
- `dirty`：`JSON.stringify(data.share_list) !== JSON.stringify(savedShareList)`。

所有重建是 O(资源数 + 使用点数 + race 数)，在 13k 行文件中也在 1ms 量级；渲染（§10）只读这些索引。

### 6.3 编辑原语（所有修改都经过它们）

与 `schema.py` 保持一致，便于 JSON 可逆：

```js
addUse(res, member, line, ops, access)  // = schema.add_use：同行同 level 合并 op（R,W,A 顺序），direct 覆盖 indirect
removeUse(res, member, line)            // = schema.remove_use
createResource(key, types, decl, impl)  // = schema.new_resource；type 规范化顺序
deleteResource(resIdx)                  // 同时删除其后代字段资源
renameKey(resIdx, newKey)               // 同时改后代 key 前缀
sortData(data)                          // = schema.sort_data（仅用于 JSON 文本输出；内存中保持服务端顺序，新资源追加到末尾）
```

每个原语调用后：`pushUndo(label, before)`（before 在调用前用 `structuredClone` 取）→ 更新 `data` → `rebuild()`（§6.2）→ `renderAll()`。

### 6.4 撤销

- `pushUndo(label, before)`：`undo.push({label, before, after: structuredClone(data.share_list)})`；`redo = []`；超过 100 条时移除最旧的。
- 撤销：`const step = undo.pop(); redo.push(step); data.share_list = step.before; rebuild(); renderAll()`；重做对称。
- 弹层内的「移除」、接受、卡片编辑、删除、JSON 应用都是一个步骤；一次多行接受（§4.6）是一个步骤。

### 6.5 保存流程

`save(mark = [], unmark = [])`：

1. 前置条件：`save.saving` 为 false；`clientErrors.length === 0`（否则 toast + 切到待确认面板）；JSON 模式下先应用 textarea。
2. 允许保存的条件：`dirty`，或 `mark/unmark` 非空（仅改审阅状态时也发 PUT，服务端会把同一份 share_list 重写，提交任务会得到 `skipped: no changes to commit`，这是正常的）。
3. 冲突检测（§6.6）：先 `GET /api/unit?path=state.unit.json`，比较 `resp.data.share_list` 与 `loadedShareList`（规范化后比较）；不同则弹模态框，等待用户选择。
4. `save.saving = true`，`PUT /api/unit`，请求体：
   ```json
   {"unit": "<unit.json>", "data": {"reviewed": false, "reviewed_at": null, "share_list": [...], "reviewed_members": {...}},
    "mark_reviewed": ["<member>"], "unmark_reviewed": []}
   ```
   `data` 直接取 `state.data`（其中 `reviewed*` 字段会被服务端忽略）。
5. 响应 200：`state.data = resp.data`（服务端已排序并写入审阅字段）；`savedShareList = loadedShareList = clone(resp.data.share_list)`；`save.dirty = false`；`job = resp.job`；启动轮询（§6.7）；更新 `units` 中该单元的摘要（本地重算 `reviewed/a_uses/races_covered`，并在 500ms 后重新 `GET /api/units` 校准）；重绘。
6. 响应 400 且 `errors` 存在：把 `errors` 列入 `clientErrors` 显示（服务端与客户端校验不一致时以服务端为准），toast `保存被拒绝：N 个校验错误`。
7. 网络错误 / 5xx：toast `保存失败：<error>`，`save.lastError = error`，状态保持 dirty。
8. 最后 `save.saving = false`。

### 6.6 并发修改检测

分析 agent 在界面打开期间可能重写同一个 JSON。保存前的 `GET /api/unit` 对比 `loadedShareList`：

- 相同：继续。
- 不同：模态框 `文件在磁盘上已被其他进程修改。` 三个选项：`覆盖保存`（继续 PUT）、`重新加载`（丢弃本地修改、重新打开单元）、`取消`。
- 单元尚不存在（`exists:false`）而磁盘上现在存在了：同样视为冲突，文案改为 `草稿已生成，是否加载草稿？`，选项 `加载草稿` / `覆盖保存` / `取消`。

### 6.7 提交任务轮询

- PUT 返回 `job` 后：每 2 秒 `GET /api/jobs`，在 `jobs` 中找 `id === job.id`，更新 `state.job`；状态进入 `done/skipped/failed` 后停止轮询。
- 轮询期间每 2 秒也顺带检查是否有本单元的其他 `queued/running` 任务（多个保存连续提交时），pill 显示最新一个。
- `failed`：pill 显示 `message`（截断 80 字，title 全文）和 `重试` 按钮。重试 = 以当前 `state.data` 重新调用 `save([], [])`；若服务端返回 `skipped`（`no changes to commit`，即提交已成功只是推送失败的情形），显示 `没有改动需要提交；推送失败请联系维护者手动推送` —— 这是服务端的能力缺口（§12）。
- 页面加载时也 `GET /api/jobs` 一次，显示最近一个任务的状态。

### 6.8 打开单元

`openUnit(path, {member})`：

1. 有未保存修改 → 模态框。
2. `GET /api/unit?path=…`；失败 → toast，保持原单元。
3. 设置 `state.unit`（保存 `races/hints/notes/errors/warnings/exists/dirUnit/members`），`state.member = resp.member`（目录单元按参数或记忆），`state.data = clone(resp.data)`，`loadedShareList = savedShareList = clone(share_list)`；清空撤销/重做栈、弹层、`focusRes`、`activeLine`。
4. `GET /api/source?path=<member>`（命中缓存则跳过）。
5. 重建索引、渲染全部；滚动到上次位置或第 1 行；列表高亮该行并滚动到可见。
6. `exists:false` 时代码区顶部显示横幅 `这个文件的 share_list.json 还没有生成。你可以直接开始标注，保存时会创建文件。`（琥珀底）；`hints` 为 null 时横幅 `没有预分析提示数据，行级建议按行文本推断。`（灰底，可关闭）。
7. `errors.length > 0`（服务端校验）时横幅 `这个文件有 N 个校验错误，修正后才能保存。`（红底），点击切到待确认面板。

### 6.9 本地持久化（全部 `try/catch`）

`sl.theme`、`sl.layout.left/right`、`sl.dir.member`、`sl.settings`（`nextIncludeMissing`、`autoAdvance`）。不保存任何标注数据。

---

## 7. API 使用

| 调用 | 时机 | 使用字段 | 错误处理 |
|---|---|---|---|
| `GET /api/units` | 启动；每次保存成功后 500ms；每 60 秒（后台有 agent 在生成草稿，列表的 `exists` 会变化）| `branch`（顶栏 chip；若不是 `share-list-gt` 显示红色警告横幅）、`units[*]` 全部字段 | 失败：toast，保留旧列表 |
| `GET /api/unit?path=` | 打开单元；保存前冲突检测 | 见 §6.8 | 400/404：toast `无法打开：<error>` |
| `GET /api/source?path=` | 打开成员 | `lines[]`、`nlines` | 失败：代码区显示错误占位 |
| `PUT /api/unit` | 保存、标记/取消审阅 | 请求体见 §6.5；响应 `data`、`job` | 见 §6.5 |
| `GET /api/jobs` | 启动；PUT 后每 2 秒；手动重试后 | `jobs[]` 中 `id/json/state/message/time` | 失败：静默，下次再试 |

- 所有请求 `fetch(url, {cache: 'no-store'})`，超时 30 秒（`AbortController`）。
- `path` 参数既可以是源文件路径也可以是 JSON 路径；列表中保存的是 `json`，打开时用 `json`；目录单元切换成员时用成员源文件路径。
- 列表中 `lines` 对目录单元是所有成员行数之和（62482），只在 tooltip 里用。

---

## 8. 行级提示：数据来源与回退规则

### 8.1 有 hints 时

- `hints[member].access[line]`：`{key: {op: [...], direct: bool}}` → 候选组 2、op 与访问方式的预填来源。
- `hints[member].names[key]`：`[{kind, line, function, type, ptr, array, sync}]` → type/decl 预填；`sync:true` 的名字在候选行显示 `同步对象`；`ptr:true` 用于 heap 判定；`kind` 为 `param` 的名字默认不作为候选（除非它出现在 `access` 中——经指针参数的间接访问已归到资源名上）。
- `hints[member].flags[]`：`{line, kind, detail}` → 待确认面板 + 在对应行的行号列右侧显示一个灰色小点（tooltip 显示 kind 中文与 detail），提示「预分析在这里有不确定的访问」。
- 候选行与表单的「依据」文字优先引用这些数据（§8.4）。

### 8.2 行文本推断 op（hints 为 null、或 access 没有该 key 时）

对行文本做预处理：去掉 `//…`、`/*…*/`、字符串字面量、字符字面量、`sizeof(...)` 与 `_Alignof(...)` 的括号内容（括号配对删除）。然后对候选 key 的**根名**的每一次出现（词边界匹配；字段 key 还要求出现后跟 `.`/`->` 路径）判断：

| 规则 | 条件（出现在位置 i，记前文 P、后文 F） | op |
|---|---|---|
| T1 | P 末尾是 `&`（取地址） | `A` |
| T2 | 向右跳过 `[…]`、`->x`、`.x`、`)` 后遇到 `=` 且不是 `==`、`!=`、`<=`、`>=` | `W` |
| T3 | F 以 `++`/`--` 开头，或 P 以 `++`/`--` 结尾 | `R`+`W` |
| T4 | T2 中 `=` 前一个字符是 `+ - * / % & | ^ << >>` 之一（复合赋值） | `R`+`W` |
| T5 | 行匹配 `pthread_(mutex_lock\|mutex_unlock\|cond_wait\|cond_signal\|cond_broadcast\|barrier_wait)\s*\(` 或 `sem_(wait\|post)\s*\(` 或 `pthread_rwlock_(rd\|wr)lock\|unlock`，且该名字（可带 `&`）在其参数列表中 | `R`+`W` |
| T6 | 行匹配 `\b(strcpy\|strncpy\|strcat\|memcpy\|memmove\|memset\|snprintf\|sprintf)\s*\(`，且该名字是第一个参数 | `W` |
| T7 | 名字被赋予 `malloc\|calloc\|realloc` 的结果（T2 且右侧匹配） | `W`，并建议 `heap` |
| T8 | 其他情况 | `R` |

多次出现取并集，按 R、W、A 排序。

### 8.3 行文本推断 type / decl（hints 为 null 时）

- H1 候选 key 已是资源 → 沿用其 type/decl/impl。
- H2 在当前成员源码中找声明行：从第 1 行扫描，维护大括号深度；深度 0 处匹配 `^(static\s+)?[\w\s\*]+?\b<name>\s*(\[[^\]]*\])?\s*=[^;]*;` 或 `^(extern\s+)?[\w\s\*]+?\b<name>\s*(\[[^\]]*\])?\s*;` → `static` 或 `global`，decl = 该行；`extern` 行为声明，若另有非 extern 的同名文件作用域行则它是 impl，否则 impl = null。
- H3 深度 > 0 处匹配 `[\w\s\*]+?\b<name>\s*(\[[^\]]*\])?\s*(=[^;]*)?;` → 局部变量，decl = impl = 该行，type 建议 `escape_local`（依据写「局部变量，请确认是否逃逸」）；若该名字在文件中任何一行被赋予分配函数结果（正则 `\b<name>\s*=\s*(\w+\s*\()?\s*(malloc\|calloc\|realloc)\s*\(`），加 `heap`；按 key 缓存结果。
- H4 声明类型匹配 `pthread_mutex_t\|pthread_cond_t\|sem_t\|pthread_barrier_t\|pthread_rwlock_t` → type 照常（它们仍是资源），依据注明「同步对象」。
- H5 都找不到 → type 默认 `escape_local`、decl/impl 留空（接受时 decl = null）。

### 8.4 「依据」文字模板

- 已有使用点：`已有使用点：你之前标注为 R, W（direct）`。
- 预分析：`symtool 预分析 access：<key>@<line> = <op>（<direct|indirect>）`；若该行有 flag：追加「；预分析提示：<kind 中文>」。
- 行文本：`无预分析数据，按行文本推断：<name> 位于 = 左侧 → W；声明于第 <n> 行（文件作用域）→ global`。
- race：候选行属于某 race 侧时追加「；race GT：<shared_variable> 的 <A|B> 侧候选行」。
- 字段 key：`字段资源 d.y：父资源 d 已存在；level = 2`。

---

## 9. 客户端校验镜像（与 `schema.py` 一致）

`validateData(data, members /* {path: nlines} */)` 返回 `{errors: string[], warnings: string[]}`。错误文案中文，保留原文中的路径与行号：

| 规则 | 错误文案 |
|---|---|
| 顶层键只能是 `reviewed/reviewed_at/share_list/reviewed_members` | `顶层未知键 <k>` |
| 缺 `reviewed/reviewed_at/share_list` | `缺少顶层键 <k>` |
| `reviewed` 非布尔 | `reviewed 必须是 true 或 false` |
| `reviewed_at` 非 null 且不是 ISO 时间 | `reviewed_at 必须为 null 或 ISO 8601 时间` |
| `reviewed_members` 非对象 / 成员不属于本单元 / 时间格式错 | 对应文案 |
| 资源缺键 / 多键 | `资源 <i>：缺少键 <k>` / `未知键 <k>` |
| key 空 / 不符合 `_KEY_RE` | `key 必须形如 name 或 name.field（-> 写成 .）` |
| type 非非空列表 / 含未知值 / storage 不是恰好一个 / 顺序不对 | `type 必须是 global/static/escape_local 之一，可加 heap，且 heap 在后` |
| 字段 key 的父资源不存在 | `字段资源 <key> 需要父资源 <parent>` |
| (key, decl) 重复 | `资源 <key>（声明 <decl>）重复` |
| decl 非 null 非字符串 / 格式错 / 文件不存在 / 行越界 | `decl：<原因>` |
| impl 同上，且必须指向本单元成员 | `impl：<path> 不是本单元的成员` / `行 <n> 超出范围` |
| use 缺键 / 多键 / line 非字符串 / 行越界 / 重复行 / op 空或乱序或重复 / type 非法 / level 非正整数或不等于 key 层数 | 对应文案，前缀 `<key> use[<j>]：` |

警告（与服务端 `validate.check_file` 一致）：

- `direct` 使用点所在行文本不匹配 `direct_pattern(key)` → `<key>：第 <n> 行标为 direct，但该行没有写出 key`。
- `indirect` 使用点所在行匹配 → `<key>：第 <n> 行标为 indirect，但该行写出了 key`。
- 客户端还能算的：race 未覆盖（§4.7）→ `race GT 未覆盖：<shared_variable>（<side>）第 <行> 行`。
- 服务端独有的：「变量清单里的 global/static 没有资源」需要分析包，客户端不做；以 `/api/unit` 的 `warnings` 为准，与客户端警告合并去重后显示。

`directPattern(key)` 移植 `schema.direct_pattern`（逐字翻译正则）。`canonicalText(data)` 移植 `schema.canonical_text`（键顺序、每条 use 一行、`ensure_ascii=False`）。

---

## 10. 大文件性能（13k 行、最长行 1792 字符）

- **固定行高** 22px，不换行。滚动容器 `.code-scroll { overflow: auto }`，内部 `.code-body { display: flow-root; width: max-content; min-width: 100% }`，每行 `.line { display: flex; min-width: 100% }` 按顺序排在流中；行号列、操作标记列、race 列用 `position: sticky; left: 0 / 48px / 120px` 固定在左侧，背景取自每行的 `--line-bg` 变量（必须是与代码底色混合后的不透明色，用 `color-mix(in srgb, var(--res-N) 10%, var(--code-bg))`，不能用半透明色，否则横向滚动时代码会透出）。`mockup.html` 的 `.line` / `.g-ln` / `.g-op` / `.g-race` / `.code` 可直接作为结构参考。
- **可视窗口渲染**：行元素保持在流中，用两个占位 `div`（高度分别为 `first*22px` 和 `(nlines-last)*22px`）代替窗口外的行。滚动时（`scroll` 事件用 `requestAnimationFrame` 合并）计算 `first = floor(scrollTop/22) - 15`、`last = ceil((scrollTop+clientHeight)/22) + 15`；窗口外的行元素从 DOM 移除（保留在 `Map<lineNo, element>` 池中复用，池上限 400）；窗口内缺失的行创建并按顺序插入。新建一行的工作 = `innerHTML` 一次 + token 标记（§4.4，逐行正则，O(行长)）。
- **索引先行**：所有标记来自 §6.2 的 Map，渲染一行只是查表，不扫描 `share_list`。
- **源码缓存**：`/api/source` 响应按成员缓存（最多 6 个成员，目录单元切换成员不重复请求；`ldv` 最大成员 1.4MB HTML）。
- **不做的事**：不在滚动时重算任何全局索引；不用 `ResizeObserver` 以外的布局读取；不用 `scrollIntoView`（改为设置 `scrollTop`）。
- **跳转行 / 候选行跳转**：先 `scrollTop = (line-5)*22`，等一帧后再设置活动行。
- **大文件阈值**：`nlines > 3000` 时代码区头部显示 `大文件（<nlines> 行）：只渲染可见部分`，并禁用浏览器 Ctrl+F 的依赖——提供「跳转行」和搜索框旁的「在当前文件中查找」（**[建议]**，二期）。
- **目录单元**：成员切换只换源码缓存与行索引，不重新请求 `/api/unit`。

---

## 11. 目录单元、文案与边界

### 11.1 目录单元（`ldv-linux-3.14-races`）

- 列表中一行（名称 `ldv-linux-3.14-races/`，`13 个文件 · 已审阅 0/13`）；绿色条件：`reviewed`（全部成员审阅完）；部分审阅时行左侧图标为 `◐`（半圆），文字 `3/13`。
- 打开后代码区头部出现成员标签条（§4.3）；`state.member` 可切换；使用点、decl/impl 中属于其他成员的在卡片中单独分组显示（`其他文件 5 处`），点击切换成员。
- 保存写同一个 JSON；「标记当前文件已审阅」只标记当前成员；按钮菜单另有 `标记全部成员已审阅`（一次 PUT，`mark_reviewed = members`，需二次确认）。
- `/api/units` 的 `reviewed_members` 用于成员标签的对勾；保存后用响应 `data.reviewed_members` 更新。
- race 的 `file` 字段决定跳转到哪个成员。

### 11.2 文案表（节选，全部简体中文）

| 场景 | 文案 |
|---|---|
| op 复选框 title | R：读取；W：写入（赋值左值、++/--、复合赋值为 R+W）；A：取地址或地址逃逸（如 pthread_create(…, &x)） |
| type 复选框 title | global：文件作用域外部链接；static：static 变量；escape_local：被其他线程访问的局部变量；heap：同时表示该指针到达的堆块 |
| 访问方式 title | direct：该行写出了资源的名字或路径；indirect：经别名、指针参数或宏访问 |
| 层级 title | level 等于 key 的层数（a=1，a.b=2），由 key 自动决定 |
| 未生成 | 这个文件的 share_list.json 还没有生成。你可以直接开始标注，保存时会创建文件。 |
| 无 hints | 没有预分析提示数据，行级建议按行文本推断。 |
| 校验错误横幅 | 这个文件有 N 个校验错误，修正后才能保存。 |
| 保存成功 toast | 已保存，已加入提交队列 |
| 提交完成 | 已提交并推送 |
| flags kind 中文 | deref_through_field 经字段解引用；double_deref 二级解引用；pointer_from_call 函数返回的指针；pointer_from_member 结构体成员取得的指针；local_addr_stored 局部变量地址被存储；unknown_start_routine 未知线程入口；deref_passed_as_pointer 经指针参数解引用；no_pointee 没有可指向的对象；field_decl_unknown 字段类型不在仓库中 |

### 11.3 边界情况

| 情况 | 处理 |
|---|---|
| 单元 JSON 不存在（`exists:false`） | §6.8 横幅；`data` 为服务端给的空结构；hints 多半为 null → §8 回退；保存会创建文件 |
| 服务端 `errors` 非空 | 红色横幅 + 待确认面板置顶；保存按钮 disabled；代码区只渲染能解析的使用点 |
| 使用点行号越界 | 不渲染；待确认面板列出（客户端校验错误） |
| decl 指向仓库内头文件 | 允许（schema 允许）；卡片显示头文件名，点击在新标签页打开？否——只显示不可跳转的路径 |
| 同名资源不同 decl（不同函数的同名局部变量） | 卡片与候选行显示 `x（第 12 行）` 区分；弹层 key 输入用 datalist 选项文字也带行号 |
| 一行 7 个资源 | chip 显示前 2 个 + `+5`；下划线 7 段；tooltip 列全 |
| 资源超过 12 个 | 颜色重复，图例提示；靠字母区分 |
| 极长行（1792 字符） | 横向滚动；sticky 行号列；弹层位置按视口裁剪 |
| 服务端返回 `branch` 不是 `share-list-gt` | 顶栏横幅：`服务端不在 share-list-gt 分支，保存会被拒绝`，保存按钮 disabled |
| `/api/jobs` 中本单元任务 `failed`，重试后得到 `skipped` | 见 §6.7，提示手动推送 |
| 浏览器关闭/刷新时有未保存修改 | `beforeunload` 提示 |
| 用户在弹层里把 key 改成已有字段但父资源不存在 | 字段级错误 + 「同时创建父资源」按钮 |
| 删除根资源 | 内联确认列出同时删除的字段资源 |
| 标记已审阅时有校验错误 | 拒绝并切到待确认面板 |
| 搜索无结果 | 列表显示 `没有匹配的文件` |
| 文件列表中当前筛选下不含当前文件 | 当前行仍高亮但不可见；头部面包屑始终显示当前文件 |
| 撤销到弹层正在编辑的资源被删除 | 关闭弹层 |
| 选区内包含注释/字符串 | 候选识别时忽略注释与字符串中的标识符 |

---

## 12. 需求与 API 中发现的歧义与缺口

1. **「有警告」筛选缺少数据**：`/api/units` 没有校验警告数，只有 `uncertain`、`a_uses`、`races/races_covered`。本设计用 `uncertain>0 || a_uses>0 || races_covered<races` 近似；建议服务端在 `unit_summary` 增加 `warnings` 计数（可缓存）。
2. **推送失败后的重试无法真正重推**：`gitpub` 在「已提交但推送失败」后，界面重新保存只会得到 `skipped: no changes to commit`。建议服务端增加 `POST /api/jobs/{id}/retry` 或让 `enqueue` 对 `failed` 且已提交的任务只重做 push。
3. **`races` 的候选行可能映射到多行**（如 `[18, 30]`），「是否覆盖」按任一行判定；界面按本设计逐行显示状态。
4. **服务端保存后会重排 `share_list`**（按 decl、key 排序），因此保存后资源的字母/颜色可能变化；已接受。
5. **目录单元的 `lines` 是所有成员之和**，不是单文件行数；只用于 tooltip。
6. **`notes` 的 `line` 可能为 null**（备注针对整个资源）：待确认条目不显示行号，点击只选中资源卡片。
7. **`hints.names` 中 kind 为 `param` 的名字**一般不是资源，但经指针参数的访问应归到资源上（`access` 已做到），界面默认不把 param 列为候选，除非它出现在 `access` 中。
8. **字段资源的 `decl` 指向 struct 类型定义行**，可能不在本单元成员中（schema 允许 decl 指向仓库内任意文件，甚至为 null）；界面不跳转、只显示。
9. **同一资源同一行只能有一条 use**（schema 禁止重复行），所以 op 是并集；弹层里对同一行同一资源只能编辑那一条。
10. **`PUT` 时 `data.reviewed*` 被服务端忽略**，但请求必须带 `reviewed`、`reviewed_at`、`share_list`（否则 `schema.validate` 报错）；客户端原样回传即可。

---

## 13. 实现拆分建议

- `index.html`：顶栏、三栏容器、右栏标签页、状态栏、模态框与 toast 容器的骨架；`<symbol>` 图标雪碧图。
- `style.css`：§3 的 token 与深色块；pygments 类；组件类名按本文 §4 的编号命名（`.topbar`、`.filelist`、`.line`、`.gutter-ln`、`.chip-op`、`.card`、`.popup`、`.pill`…）。
- `app.js` 建议分节（单文件，用注释分节，或拆成多个 `<script>`，无构建）：`api`（§7）、`state`（§6.1）、`index`（§6.2）、`validate`（§9）、`hints`（§8）、`render.code`（§4.4、§10）、`render.cards`、`render.races`、`render.todo`、`popup`（§4.6）、`actions`（§5）、`jobs`（§6.7）、`boot`。
- 实现顺序：布局与 token → 文件列表与进度 → 打开单元与代码渲染 → 资源卡片与图例 → 弹层与编辑原语/撤销 → 保存/任务/审阅 → race/待确认面板 → JSON 编辑器 → 目录单元与大文件 → 深色主题。
