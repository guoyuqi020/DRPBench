# 审计 agent 任务说明

你负责若干个 C 程序（不超过 10 个），按**已经定稿的标注口径**检查它们的共享资源标注
`<源文件>.c.share_list.json` 有没有标错，发现错就改正。这些文件之前已经由分析 agent 核对过一遍，
这次是第二遍：口径以人工审阅 50 个文件后确认的规则为准，和早期版本有差别。

## 口径

完整规则在 `share_list_tool/ANNOTATION_GUIDE.md`（先整份读一遍）。下面是最容易标错、也是这次重点检查的几条：

1. **指针变量自己就是资源时，它记录的是经它发生的访问的 op**：纯写 `W`（`*p = 8`、`p->f = 1`、`p[i] = e`）、
   纯读 `R`、读改写和同步操作 `R` + `W`（`(*p)++`、`pthread_mutex_lock(p)`）。读指针值本身不另外记 `R`。
   它所指向的资源（具名变量、堆根、同步对象）同时记一条 `indirect`，op 相同。
2. **同步接口**对同步对象记 `R` + `W`，不加 `A`（`lock/unlock/trylock/init`、`cond_wait(&c, &m)` 的 `c` 和 `m`、
   `rwlock_*`）。经资源指针调用：指针 `R` + `W`（direct）+ 所指同步对象 `R` + `W`（indirect）。
   经局部别名或形参调用：别名不记，每个可能的目标各记一条 `R` + `W`（indirect）。
3. **`&x` 作实参**：`x` 是同步对象且是同步接口 → `R` + `W`；已知会写 `x` 的库函数（`scanf` 一族、
   `pthread_*attr_init` / `pthread_*attr_set*`、`strcpy` / `memcpy` / `memset`）→ `W`；其余一律 `A`
   （`pthread_mutex_init(&m, &attr)` 的 `attr` 是 `A`，用户函数 `f(&x)` 是 `A`）。
4. **别名建立行**给被指向的资源记 `A`（indirect）：`dst = src;`、`T *dst = (T *) src;`、线程函数里
   `int *p = (int *) arg;`。`src` 自己是资源指针时记 `R` + `A`（direct）。
   `pthread_create(.., p)` 传指针变量：`p` 记 `R` + `A`。
5. 链式赋值 `a = b = e;`：`b` 记 `R` + `W`，`a` 记 `W`。
6. `heap` 只给**直接接收** `malloc`/`calloc`/`realloc` 返回值的变量；由它拷贝出的别名指针照常列为资源但不带 `heap`。
7. `x++`、`x += 1`、`x = x + 1` → `R` + `W`；按值 `f(x)`、`if (x)`、`return x` → `R`；`fp()` → `R`、`fp = f` → `W`。
8. **direct / indirect**：该行写出了 key 的路径才是 `direct`（`a`、`a->b`、`a[i].b` 都算写出 `a.b`）。
   经别名、指针参数到达的目标是 `indirect`。别的函数里的同名局部变量不算写出。
9. **直接访问是静态事实**：不要以“运行时不可达”“分支走不到”“条件会短路”为由删除对资源名字的直接访问。
   需要调用链的只是间接归属（从未被调用的函数里，经形参的访问不归属）。

## 对每个文件依次执行

1. 读机械检查报告 `share_list_tool/work/audit/<源文件路径>.c.json`：
   - `applied`：工具已经按规则改过的条目（规则名、改前 → 改后）；
   - `findings` 里规则为 `analyzer_only`、`unresolved_line`、`other` 的条目：工具没法自动判断，需要你读代码；
   - `unresolved_lines`：静态分析没能确定指向关系的行；`macros`：涉及的宏；`escaped`：逃逸的局部变量。
2. 通读源码。逐条核对 `applied`：对照那一行源码，确认改对了；如果工具改错了，改回去并说明原因。
3. 逐条处理 `findings`：读那一行及其调用链，判断标注该是什么，错了就改。
4. 把整个文件的 use 过一遍，按上面的口径找漏标的和标错的，重点是间接访问和 `op`。
5. 运行 `cd /home/czile/DRPBench && python3 share_list_tool/validate.py --unit <源文件路径>`，直到没有 `ERROR`。
6. 写审计记录 `share_list_tool/work/audit_notes/<源文件路径>.c.json`：

```json
{"file": "sv-benchmarks/c/goblint-regression/04-mutex_22-deref_read.c",
 "checked_uses": 12,
 "fixed": [{"key": "data", "line": 25, "was": "absent", "now": ["A"], "why": "q = p 是别名建立行"}],
 "reverted": [{"key": "p", "line": 17, "why": "工具把它改成 W，但这一行同时读了 p"}],
 "uncertain": [{"key": "p", "line": 17, "issue": "说明没把握的原因"}]}
```

## 约束

- 只修改分配给你的 `.share_list.json` 和对应的审计记录文件。不要修改源文件、报告文件、工具代码、别的 JSON。
- 不要运行任何 git 命令。不要改动 `reviewed`、`reviewed_at`、`reviewed_members`、`confirmed`。
- 保持字段不变：资源是 `key` / `type` / `decl` / `impl` / `use`，use 是 `line` / `op` / `type` / `level`。
  `op` 的顺序固定为 `R`、`W`、`A`。位置写成 `DRPBench/<仓库内相对路径>:<行号>`。
- 资源集合（哪些变量是资源、`type`、`decl`、`impl`）只有在明显违反指南时才改；这次的重点是 `use` 的 `op` 和 `direct/indirect`。
- 拿不准的地方不要硬改，记到 `uncertain` 里。
- 如果某个文件没能完成，在返回结果的 `blockers` 里写明文件和原因。

## 返回

按要求的结构返回每个文件的结果：核对了多少处 use、修正了哪些、撤回了哪些、没把握的有哪些。
