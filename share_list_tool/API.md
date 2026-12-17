# 标注界面 API

服务端：`python3 share_list_tool/server.py`（默认 `http://localhost:8765`）。所有接口返回 JSON；
失败时 `{"ok": false, "error": "..."}`，HTTP 状态码为 400 / 404 / 500。

**单元（unit）**是拥有一个 share_list.json 的对象：普通程序的单元就是它的 `.c` 文件；
`sv-benchmarks/c/ldv-linux-3.14-races/` 是目录单元，13 个 `.c` 文件共用
`sv-benchmarks/c/ldv-linux-3.14-races.share_list.json`。接口里的 `path` 参数既可以传源文件路径，
也可以传单元的 JSON 路径，服务端都会解析到同一个单元。

所有路径都是仓库内相对路径（如 `sv-benchmarks/c/pthread/bigshot_p.c`）。

## GET /api/units

全部单元的列表，用于左侧文件树和进度统计。

```json
{
  "ok": true,
  "branch": "share-list-gt",
  "units": [
    {
      "json": "sv-benchmarks/c/pthread/bigshot_p.c.share_list.json",
      "members": ["sv-benchmarks/c/pthread/bigshot_p.c"],
      "suite": "pthread",
      "dir_unit": false,
      "exists": true,
      "reviewed": false,
      "reviewed_at": null,
      "reviewed_members": [],
      "races": 2,
      "races_covered": 2,
      "a_uses": 0,
      "uncertain": 0,
      "warnings": 0,
      "lines": 47
    }
  ]
}
```

- `reviewed`：**是否算已审阅**。文件里记录的审阅标记只在文件自审阅之后没有被改动时才生效：
  看该文件最新一次改动标注内容的提交，如果它改的是 `reviewed_at`，它就是审阅记录本身，算已审阅；
  如果它改了 `share_list`，说明审阅之后又被改过，此时 `reviewed` 为 `false`，
  `reviewed_stale` 为 `true`，`changed_at` 给出那次提交的时间。只记录 `confirmed` 的提交不算改动；
  未提交的本地改动也算改动。判定规则实现在 `reviewstate.py`，增量分析并缓存。
- `reviewed_at`：文件里记录的最近一次审阅时间（原样返回）。
- `reviewed_members`：目录单元里当前仍算已审阅的成员。每个成员按自己的资源和.use 判定，
  全部成员都算已审阅时单元的 `reviewed` 才为 `true`。
- `races` / `races_covered`：race 标注条数及已被 share_list 覆盖的条数。
- `a_uses`、`uncertain`、`warnings`：**尚未确认**的条目数（`op` 含 `A` 的使用点、分析 agent 标记为没把握的条目、
  校验警告）。已确认的条目（见下面的 `confirmed`）不计入。
- `warnings` 由服务端在后台计算，算出来之前是 `null`，界面应稍后重新请求。
- `todo`：以上三项之和；`warnings` 未知时为 `null`。
- `lines`：源文件总行数。

## GET /api/unit?path=…

一个单元的完整数据。

```json
{
  "ok": true,
  "unit": "sv-benchmarks/c/pthread/bigshot_p.c.share_list.json",
  "members": ["sv-benchmarks/c/pthread/bigshot_p.c"],
  "member": "sv-benchmarks/c/pthread/bigshot_p.c",
  "dir_unit": false,
  "exists": true,
  "data": {"reviewed": false, "reviewed_at": null, "share_list": []},
  "nlines": {"sv-benchmarks/c/pthread/bigshot_p.c": 47},
  "races": [
    {"file": "sv-benchmarks/c/pthread/bigshot_p.c", "shared_variable": "v", "key": "v",
     "A": [23], "B": [29], "fmt": {"A": [24], "B": [29]}}
  ],
  "hints": {"sv-benchmarks/c/pthread/bigshot_p.c": {"names": {}, "access": {}, "flags": []}},
  "notes": [{"file": "sv-benchmarks/c/pthread/bigshot_p.c", "key": "v", "line": 29, "issue": "..."}],
  "errors": [],
  "warnings": [],
  "a_uses": 0
}
```

- `data`：当前 share_list.json 的内容；文件尚不存在时给出空的结构。
- `nlines`：每个成员文件的行数，用于在界面上校验行号范围。
- `races`：race 标注，行号已换算成原始行号。`A`、`B` 各是候选行列表，任一行有 use 即算覆盖。
- `hints`：行级提示需要的预分析数据，按成员文件给出：
  - `names`：`{变量名: [{kind, line, function, type, ptr, array, sync}]}`，kind 为 `global` / `static` / `local` / `param`；
  - `access`：`{"<行号>": {"<key>": {"op": ["R", "W"], "direct": true}}}`，静态分析在该行识别到的访问；
  - `flags`：`[{line, kind, detail}]`，静态分析没能确定的位置。
  预分析数据不存在时为 `null`，界面退化为按行文本判断。
- `notes`：分析 agent 标记的待确认条目（与 `todo.notes` 相同，保留兼容）。
- `review_state`：审阅状态的明细：`reviewed`（是否算已审阅）、`flag`（文件里记录的标记）、`stale`、
  `changed_at`、`uncommitted`；目录单元另有 `members`（每个成员一项）。
- `errors` / `warnings`：当前文件的校验结果（`errors` 非空时无法保存）。
- `todo`：待确认清单，四个分组，每个条目带稳定的 `id` 和 `confirmed`：

```json
"todo": {
  "a_uses":   [{"id": "A:lock@DRPBench/sv-benchmarks/c/pthread-ext/05_tas.c:32", "key": "lock", "line": "DRPBench/sv-benchmarks/c/pthread-ext/05_tas.c:32", "op": ["A"], "level": 1, "confirmed": false}],
  "notes":    [{"id": "N:3f9c2a1b7d04", "file": "sv-benchmarks/c/pthread-ext/05_tas.c", "key": "lock", "line": 32, "issue": "…", "confirmed": false}],
  "warnings": [{"id": "W:1c2b3a4d5e60", "text": "…", "confirmed": false}],
  "flags":    [{"id": "F:no_pointee@sv-benchmarks/c/pthread-ext/05_tas.c:24", "file": "…", "line": 24, "kind": "no_pointee", "detail": "* v", "confirmed": false}],
  "counts":   {"a_uses": 1, "notes": 1, "warnings": 0, "flags": 1}
}
```

  `counts` 是各组尚未确认的条数。`notes` 是 agent 的备注，`warnings` 是校验警告，`flags` 是预分析没能确定的位置。
  `id` 的规则：使用点是 `A:<key>@<line>`；备注是 `N:` 加备注内容（key、line、issue）的 SHA-1 前 12 位；
  校验警告是 `W:` 加警告文本的 SHA-1 前 12 位；预分析位置是 `F:<kind>@<file>:<line>`。

## GET /api/source?path=…

源码，已做语法高亮。

```json
{"path": "sv-benchmarks/c/pthread/bigshot_p.c", "nlines": 47, "lines": ["<span ..>extern</span> ...", "..."]}
```

`lines[i]` 是第 `i + 1` 行的 HTML 片段（不含换行），可以直接放进 `<code>` 里。

## PUT /api/unit

保存一个单元。请求体：

```json
{
  "unit": "sv-benchmarks/c/pthread/bigshot_p.c.share_list.json",
  "data": {"reviewed": false, "reviewed_at": null, "share_list": []},
  "mark_reviewed": ["sv-benchmarks/c/pthread/bigshot_p.c"],
  "unmark_reviewed": []
}
```

- `data`：新的 share_list 内容。服务端校验通过后原子写入文件。
  其中的 `confirmed`（已确认条目的 `id` 列表，字符串，去重并排序）由界面维护：审阅人确认一条待确认条目时，
  把它的 `id` 加进去，之后该条目不再计入 `a_uses` / `uncertain` / `warnings` / `todo`。
  请求里不带 `confirmed` 时服务端沿用文件里已有的值。
- `reviewed`、`reviewed_at`、`reviewed_members` 由服务端维护，`data` 里的值会被忽略。要改变审阅状态，
  用 `mark_reviewed` / `unmark_reviewed`（成员路径列表；普通单元传它的源文件路径）。
- 目录单元在任一成员文件里保存，写入的都是同一个 JSON。
- 带了 `mark_reviewed` 时，服务端把当时所有尚未确认的条目一并记为已确认：审阅过的文件不再有待确认条目。
- 不带 `mark_reviewed` 的保存不会改动 `reviewed_at`：已审阅的文件被改动并保存后就算未审阅，
  需要重新标记。响应里的 `review_state` 是保存后重新判定的状态。

响应：

```json
{"ok": true, "unit": "...", "data": {...}, "job": {"id": 3, "json": "...", "state": "queued", "message": ""}, "todo": {...}}
```

`todo` 是保存后重新计算的待确认清单，结构同 `GET /api/unit`。

保存后服务端把这个文件排队提交并推送：一个文件一次提交，提交信息为
`share_list: <JSON 路径>`，标记审阅时追加 `(reviewed)`。

## GET /api/jobs

提交队列的状态，最近的 100 个任务。`state` 为 `queued` / `running` / `done` / `skipped` / `failed`；
`message` 说明结果，失败时给出原因，界面应显示并提供重试。

## POST /api/retry-push

请求体 `{"job": <任务 id>}`。提交成功但推送失败时（`failed`，且 message 以 `committed` 开头），
重新保存会因为没有改动而被跳过，这时用它来重新推送分支。响应 `{"ok": true, "job": {...}}`，
`job` 是一个新的只推送、不提交的任务。
