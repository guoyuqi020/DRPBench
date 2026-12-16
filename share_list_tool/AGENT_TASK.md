# 分析 agent 任务说明

你负责若干个 C 程序（不超过 10 个），为每个程序核对并修正它的共享资源标注
`<源文件>.c.share_list.json`。标注是机器生成的草稿，你的任务是把它改成**正确**的版本。

## 对每个文件依次执行

1. **读规则**：`share_list_tool/ANNOTATION_GUIDE.md` 整份读一遍（所有文件共用这一份规则）。
2. **读源码**：完整阅读源文件，不要只看片段。
3. **读分析包** `share_list_tool/work/packets/<源文件>.json`：
   - `inventory`：源文件里声明的全部变量（名字、种类、声明行、类型）；
   - `flags`：静态分析没能确定的位置（行号、种类、说明）；
   - `macros`：宏定义、宏体里出现的变量、宏的调用行；
   - `escaped`：静态分析判断为逃逸的局部变量及原因；
   - `race_gt`：这个程序的 race 标注（行号已换算为原始行号），`race_seeds` 是分析器为覆盖 race 补上的 use；
   - `symtool`：symtool 给出的共享资源候选和引用行（只按名字匹配，仅供参考）。

   分析包由工具自动生成，会有错漏。它是线索，不是答案；一切以源码为准。
4. **核对草稿** `<源文件>.c.share_list.json`：逐个资源核对 `key`、`type`、`decl`、`impl`，
   以及每条 use 的 `line`、`op`、`type`（direct / indirect）、`level`。对照源码修正：
   漏掉的访问补上，错误的改掉，不该有的删掉。
5. **校验**：运行 `python3 share_list_tool/validate.py --unit <源文件路径>`，直到没有 `ERROR`。
   逐条查看 `warning`，确认是误报的才可以保留。
6. **写备注** `share_list_tool/work/notes/<源文件路径>.json`（每个文件都要写，没有待确认条目时写空列表）：

```json
{"file": "sv-benchmarks/c/pthread/bigshot_p.c",
 "uncertain": [{"key": "v", "line": 29, "issue": "说明没把握的原因"}],
 "notes": ["做过的重要判断，一两句话一条"]}
```

## 必须检查的内容

这些是静态分析覆盖不到或容易出错的地方：

- **宏**：`macros` 里每个宏的调用行（`invoke_lines`）。宏展开后对变量的访问记在**调用行**，
  类型是 `indirect`；宏定义行本身不算 use。
- **经指针的访问**：flags 里的 `no_pointee`、`pointer_from_call`、`pointer_from_member`、
  `deref_through_field`、`double_deref` 指向的位置，判断实际访问的是哪个资源，补上 `indirect` use。
  访问归属于拥有那块存储的变量（指南第 5 节）。
- **逃逸的局部变量**：把地址传给 `pthread_create`、存进全局变量或堆对象的局部变量；
  被传给线程的堆块对应的指针变量要加 `heap`。
- **经指针字段到达的堆节点**（指南第 2 节末尾）：`flags` 里的 `no_pointee` 常出现在这类代码附近，
  例如 `self->head->read`、`slot[j]->next`。分析器已经能处理大部分；核对这类资源的 `heap` 标记和层级是否齐全。
- **结构体字段展开**：`a.b.c` 这样的访问，`a`、`a.b`、`a.b.c` 三条都要有；核对 `decl` 和 `impl`。
- **race 标注**：`race_gt` 里每条 race 的 `A`、`B` 两侧，各是候选行列表，任意一行有对应资源的 use 即可。
  这些资源不能删除。`race_seeds` 里的条目要确认 `op`。
- **不应出现的资源**：`pthread_t` 线程句柄及其数组、`__thread` 变量、函数参数、只在单线程里使用的局部变量。
- **必须出现的资源**：所有文件级变量和所有 `static` 变量，包括从未被访问的（`use` 为空列表）。
- **`direct` 与 `indirect`**：该行源码写出了资源的名字才是 `direct`。别的函数里的同名局部变量不算。
- **不要按可达性删条目**：对资源名字的直接访问是静态事实，所在函数没被调用、分支走不到、条件会短路，都不是删除的理由。
  你要做的是补上漏掉的访问和修正归属，而不是判断代码在运行时会不会执行到。

## 约束

- 只修改分配给你的 `.share_list.json` 和对应的 notes 文件。不要修改源文件、别的 JSON、工具代码。
- 不要运行任何 git 命令（不 add、不 commit、不 push、不 checkout）。
- `reviewed` 保持 `false`，`reviewed_at` 保持 `null`。
- 保持字段不变：资源是 `key` / `type` / `decl` / `impl` / `use`，use 是 `line` / `op` / `type` / `level`。
  `op` 的顺序固定为 `R`、`W`、`A`。位置写成 `DRPBench/<仓库内相对路径>:<行号>`。
- 每条 use 的行号都必须在源码里对应一次真实的访问，不要为了消除警告而臆造条目。
- 拿不准的地方不要硬改：保留草稿里的写法，并记到 notes 的 `uncertain` 里。

如果某个文件没能完成（时间不够、看不懂、校验无法通过），不要留下半成品以外的痕迹：
把已完成的部分保存好，在返回结果的 `blockers` 里写明文件和原因。

## 返回

按要求的结构返回每个文件的结果：文件路径、资源数、use 数、相对草稿是否有改动、没把握的条目。
如果某个文件无法完成，说明原因。

## 多文件项目 `ldv-linux-3.14-races`

这个目录是例外：13 个源文件共用一个 JSON，每个程序由一个主文件和它 `#include` 的两个 `model/*.c` 组成。
如果你被分配的是这里的程序，流程有两处不同：

- 你要修改的是分配给你的片段文件 `share_list_tool/work/ldv/<主文件名>.fragment.json`，
  格式与普通的 share_list.json 相同（不含 `reviewed` 字段），里面的位置可以指向这个程序的任一成员文件。
  不要直接改 `sv-benchmarks/c/ldv-linux-3.14-races.share_list.json`。
- 校验命令是 `python3 share_list_tool/validate.py --fragment <片段文件路径>`。

主文件可能有上万行。静态分析已经把按名字能找到的访问都列进草稿了，你不需要逐行通读：
先看分析包（每个成员文件一份，`flags` 列出了没确定的位置），再重点阅读创建线程的代码、
`pthread_create` 的参数、被线程执行的函数，以及宏和容器宏（如 `container_of`）附近，
据此补上间接访问、逃逸的局部变量和 `heap` 标记。
