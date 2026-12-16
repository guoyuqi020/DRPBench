# share_list 标注工具

为 DRPBench 的每个程序维护一份共享资源清单 `<源文件>.c.share_list.json`：程序里有哪些共享资源，
以及每一行上对它们的访问（读 `R` / 写 `W` / 取地址 `A`，直接或间接，结构体字段按层展开）。
标注规则的完整说明见 [`ANNOTATION_GUIDE.md`](ANNOTATION_GUIDE.md)。

`sv-benchmarks/c/ldv-linux-3.14-races/` 是多文件项目，整个目录共用
`sv-benchmarks/c/ldv-linux-3.14-races.share_list.json`。

## 目录

| 文件 | 作用 |
|---|---|
| `schema.py` | JSON 格式的定义、校验和统一排版 |
| `units.py` | 源文件与 share_list.json 的对应关系 |
| `analyze.py` | libclang 静态分析：变量清单、每行的读写、指针参数别名、结构体字段展开 |
| `racemap.py` | 把 race 标注的行号（格式化后代码的行号）换算成原始行号 |
| `prepass.py` | 预分析：生成草稿 JSON、给分析 agent 的分析包、给界面的提示数据 |
| `validate.py` | 校验 share_list.json |
| `batches.py` | 把程序分批，每批不超过 10 个文件 |
| `AGENT_TASK.md` | 分析 agent 的任务说明（配合 `work/analyze_workflow.js` 编排） |
| `commit_batches.py` | 一组分析完成后：校验、统一排版、按批次提交 |
| `fixups.py` | 从源码重新计算字段资源的 `decl` / `impl`，统一被 agent 改偏的条目 |
| `server.py` | 标注界面的服务端（`API.md`） |
| `gitpub.py` | 保存后的提交和推送队列 |
| `web/` | 标注界面 |
| `test_tools.py` | 测试：`python3 -m pytest share_list_tool` |

`work/` 是预分析的中间产物（分析包、提示数据、symtool 索引、分批表、分析 agent 的备注），不入库。

## 使用

```bash
python3 share_list_tool/server.py            # 打开 http://localhost:8765
python3 share_list_tool/server.py --dry-run  # 只校验和写文件，不提交
```

服务端只在 `share-list-gt` 分支上保存并推送（每个文件一次提交）；
在其他分支上需要加 `--allow-any-branch`，或使用 `--dry-run`。

## 重新生成草稿

```bash
python3 share_list_tool/prepass.py --all          # 全部程序；已有文件不覆盖
python3 share_list_tool/prepass.py --suite pthread --force   # 覆盖未审阅的草稿
python3 share_list_tool/prepass.py --merge-ldv    # 合并 LDV 各程序的片段
python3 share_list_tool/validate.py --all         # 校验全部单元
```

预分析需要 `clang` 这个 Python 包（libclang）和 gcc 的头文件路径。
如果装了 [symtool](https://github.com/fermat-fct/symtool)，预分析还会把它对每个程序的
共享资源候选和引用行写进分析包；symtool 的可执行文件路径用环境变量 `SYMTOOL_BIN` 指定，
它需要 universal-ctags 和 GNU global。
