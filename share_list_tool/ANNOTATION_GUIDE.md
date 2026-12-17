# share_list 标注指南

每个程序对应一个 `<文件>.c.share_list.json`，记录程序里的**全部共享资源**以及**每一处访问**。
行号一律是原始 `.c` 文件的行号（从 1 开始）。

## 1. 文件格式

```json
{
  "reviewed": false,
  "reviewed_at": null,
  "share_list": [
    {
      "key": "v",
      "type": ["global", "heap"],
      "decl": "DRPBench/sv-benchmarks/c/pthread/bigshot_p.c:19",
      "impl": "DRPBench/sv-benchmarks/c/pthread/bigshot_p.c:19",
      "use": [
        {"line": "DRPBench/sv-benchmarks/c/pthread/bigshot_p.c:23", "op": ["W"], "type": "direct", "level": 1},
        {"line": "DRPBench/sv-benchmarks/c/pthread/bigshot_p.c:29", "op": ["R", "W"], "type": "direct", "level": 1},
        {"line": "DRPBench/sv-benchmarks/c/pthread/bigshot_p.c:43", "op": ["R"], "type": "direct", "level": 1}
      ]
    }
  ]
}
```

位置写成 `DRPBench/<仓库内相对路径>:<行号>`。`reviewed`、`reviewed_at` 由标注界面维护，不要改动。

## 2. 哪些东西算资源

| 资源 | `type` | 说明 |
|---|---|---|
| 文件级变量（非 `static`） | `["global"]` | 全部列入，包括从未被访问的、只读的、同步对象（`pthread_mutex_t` 等） |
| `static` 变量（文件级或函数内） | `["static"]` | 全部列入 |
| 逃逸的局部变量 | `["escape_local"]` | 非 static 局部变量，其自身地址或它指向的堆块会被其他线程访问 |
| 指向堆块的指针变量 | 在上面基础上追加 `"heap"` | 如 `["global", "heap"]`、`["escape_local", "heap"]` |

**不计入**：

- `pthread_t` 线程句柄，包括数组（`pthread_t t[N];`）、指向它们的指针（`pthread_t *t;`）和结构体里的句柄字段；
- `__thread` / `thread_local` 变量（除非它的地址被其他线程取得）；
- 函数、函数参数、类型、宏、枚举常量；
- 只在本线程内使用的局部变量和局部指针别名。

**`heap` 的判定**：直接接收 `malloc` / `calloc` / `realloc`（或包装它们的分配函数）返回值的变量，
追加 `"heap"`。由它拷贝出来的别名指针如果自己也是资源，照常列出，但**不加** `heap`。
指向其他变量的指针（`p = &x`）不加 `heap`。

```c
int *y;                      // 资源 y，type 在看到第 4 行后定为 ["global", "heap"]
void *t(void *arg) {
  *y = 8;                    // y: W（经它做的是纯写；读指针值不单独算 R），direct
}
int main() {
  y = malloc(sizeof(int));   // y: W（对指针本身赋值），direct
  printf("%d\n", *y);        // y: R，direct
}
```

### 经结构体里的指针字段到达的堆块

链表、队列这类结构里，堆节点没有自己的变量名，而是通过某个指针字段到达。这时把**指针字段**当作资源的根：

```c
struct node { int *read; struct node *next; };   // 第 1 行
struct fifo { struct node *head; };               // 第 2 行
struct fifo q;                                    // 第 3 行
void init(struct fifo *self) { self->head = new_node(); }   // 第 4 行
void pop(struct fifo *self) { self->head->next = 0; }       // 第 5 行
```

| key | type | 含义 |
|---|---|---|
| `q` | `["escape_local"]` | 队列本身 |
| `q.head` | `["escape_local", "heap"]` | `head` 指向的堆节点（指针字段本身就是资源的根） |
| `q.head.next` | `["escape_local", "heap"]` | 该节点里的 `next` 字段，它指向的也是堆节点 |
| `q.head.read` | `["escape_local", "heap"]` | 该节点里的 `read` 字段 |

第 4 行是 `q`、`q.head` 的写；第 5 行是 `q`、`q.head`、`q.head.next` 的写。节点的字段资源同样要展开：
`q.head.next` 存在时，`q` 和 `q.head` 也必须存在。

**一个堆块只有一个根：直接接收分配结果的那个变量。** 辅助函数里先分配、再初始化、最后 `return` 交出去的堆块，
接收返回值的一方成为根，辅助函数里的局部指针只是中转，不单独列为资源：

```c
struct s *new(int x) {                       // 第 1 行
  struct s *p = malloc(sizeof(struct s));    // 第 2 行
  p->datum = x;                              // 第 3 行
  return p;
}
slot[k] = new(1);                            // 第 5 行（slot 是全局的指针数组）
```

`p` 只是临时的持有者，不单独列为资源。第 3 行是 `slot.datum` 的写（`indirect`），第 2 行不算对 `slot` 的访问，
第 5 行是 `slot` 的写。同理，`q->head = new_node();` 之后节点初始化里的访问都属于 `q.head.*`。

反过来，如果直接接收分配结果的变量自己就是资源，它就是堆块的根，哪怕块后来又被拷贝给了别的指针：

```c
int *p, *q;                                   // 第 1 行，全局
void *t_fun(void *arg) {
  int *a = malloc(sizeof(int));               // 第 3 行：a 是根，["escape_local", "heap"]
  p = a; q = a;                              // 第 4 行：a 记 ["R", "A"]（值被读走，地址被交给 p、q）
  pthread_mutex_lock(a);                      // 假设 a 指向互斥锁：a 记 ["R", "W"]（direct）
}
```

这里 `p`、`q` 是普通全局指针（不带 `heap`）。通过它们发生的访问记在 `p` / `q` 上（`direct`，op 见第 4 节），
同时作为经别名的访问记在根 `a` 上（`indirect`，op 相同）。

**指针数组**同理，数组本身就是根：`struct s *slot[10]; slot[k] = new(1); slot[j]->next` 记为
`slot`（`["global", "heap"]`）和 `slot.next` 的访问，节点里的其他字段记为 `slot.next.datum` 这样的路径。

## 3. 结构体字段展开

访问结构体成员时，整体和字段各记一条：

```c
struct inner { int c; };                      // 第 1 行
typedef struct { int b; struct inner in; } T; // 第 2 行
T a;                                          // 第 3 行
void f(void) { a.b = 1; a.in.c = 2; }         // 第 4、5 行
```

| key | level | decl | impl |
|---|---|---|---|
| `a` | 1 | 第 3 行 | 第 3 行 |
| `a.b` | 2 | 第 2 行（声明字段 `b` 的 struct 类型） | 第 3 行（声明实例 `a`） |
| `a.in` | 2 | 第 2 行 | 第 3 行 |
| `a.in.c` | 3 | 第 1 行（声明字段 `c` 的 struct 类型） | 第 2 行（外层 struct 中声明字段 `in` 的位置） |

- `a.b = 1` 记三条中的两条：`a` 的 `W`（level 1）和 `a.b` 的 `W`（level 2）。
- `a.in.c = 2` 记三条：`a`、`a.in`、`a.in.c` 各一条 `W`。
- 每个字段资源都依赖它的前缀资源：有 `a.b.c` 就必须有 `a.b` 和 `a`。
- 只列被访问到的字段。从未访问的字段不列（根变量则一律列出，哪怕没有使用点）。
- `decl` 取 struct 声明的**起始行**（`struct T {` 所在的那一行），不是字段所在的那一行；一行写完的 struct 两者相同。
- 字段资源的 `type` 与根变量相同（根变量有 `heap` 则字段也有）。
- 字段类型的声明不在仓库里（系统头文件）时，`decl` 写 `null`。
- **数组不展开**：`arr[i]` 属于 `arr`；`arr[i].b` 记为 `arr` 和 `arr.b`。
- 键名用 `.` 连接，`p->b` 写作 `p.b`，去掉空格和下标。

## 4. use 的写法

每个资源的每一行访问合并成一条 use。

**op**（该行上所有访问的并集，顺序固定为 `R`、`W`、`A`）：

| op | 含义 | 例子 |
|---|---|---|
| `R` | 读取 | `if (x)`、`y = x + 1`、按值传参 `f(x)`；经资源指针读 `printf("%d", *p)`、`p->f` |
| `W` | 写入 | 赋值左值 `x = 1`；`x.b = 1` 对 `x` 和 `x.b` 都是 `W`；`p = malloc(..)` 对 `p` 是 `W`；经资源指针纯写 `*p = 8`、`p->f = 1` |
| `R` + `W` | 读后写 | `x++`、`x--`、`x += 1`；经资源指针读改写 `(*p)++`、`*p = *p + 1`（`p` 和它指向的资源根都记 `R`+`W`） |
| `A` | 取地址，地址交给了别处 | `pthread_create(.., &s)`；`f(&x)`；`p = &x`；`arr[0] = &x` |
| `R` + `W` | 同步对象被同步 API 使用 | `pthread_mutex_lock(&m)`、`pthread_cond_wait(&c, &m)`、`sem_post(&s)` |
| `W` | 经指针写入内存的库函数 | `strcpy(v, ..)`、`memcpy(d, ..)`、`memset(d, 0, n)` 对 `v` / `d` 是 `W` |

**几条容易拿不准的规则**：

- 取成员的地址时，整体和字段都记 `A`：`f(&a.b)` 是 `a` 的 `A`，也是 `a.b` 的 `A`。
- 声明的初始化式如果引用了别的资源，那是被引用资源的 use：`int *p = &x;` 是 `x` 的 `A`，`int y = x + 1;`
  是 `x` 的 `R`。“初始化式不算 use”说的只是被声明的变量自己。
- 同步接口只对同步对象本身记 `R` + `W`，不加 `A`：`pthread_mutex_lock(&m)`、`pthread_mutex_trylock(&m)`、
  `pthread_mutex_init(&m, ..)`、`pthread_cond_wait(&c, &m)`（`c` 和 `m` 都是）、`pthread_rwlock_rdlock(&rw)` 等
  `pthread_{mutex,cond,rwlock,spin,barrier}_*` 接口；函数名和括号之间有空格也一样。
  其他参数按普通函数处理：`pthread_mutex_init(&m, &attr)` 里 `attr` 记 `A`（地址被交给函数）；
  `pthread_mutexattr_init(&attr)`、`pthread_mutexattr_settype(&attr, ..)` 是 `attr` 的 `W`。
  属性对象（`pthread_mutexattr_t` 等）不是同步对象，但它仍然是全局或 static 变量，照常列为资源。
- `&x` 作为实参时的三分法：`x` 是同步对象且这是同步接口 → `R` + `W`；已知会写入 `x` 的库函数
  （`scanf` 一族、`pthread_*attr_init` / `pthread_*attr_set*`、`strcpy` / `memcpy` / `memset`）→ `W`，不加 `A`；
  其余一律 `A`（用户函数 `f(&x)`、`pthread_*_init(&m, &attr)` 的 `attr` 等）。
- **指针变量自己就是资源时，它记录的是经它发生的访问的 op**：纯写 `W`、纯读 `R`、读改写和同步操作 `R` + `W`；
  读指针值本身不另外记一条 `R`。它所指向的资源（具名变量、堆根、同步对象）同时记一条 `indirect`，op 相同。
  例：`*p = 8`（`p` 指向全局 `data`）→ `p: ["W"]`（direct）、`data: ["W"]`（indirect）；
  `(*g1)++` → `g1: ["R", "W"]`（direct）。
- 经**资源指针变量**调用同步接口：指针变量记 `R` + `W`（direct），它指向的同步对象也记 `R` + `W`（indirect）。
  例：`mp` 是全局指针，`mp = &mutex1; pthread_mutex_lock(mp);` → `mp: ["R", "W"]`、`mutex1: ["R", "W"]`。
  经局部别名或形参调用时，别名不是资源，只记目标（每个可能的目标各一条，`indirect`）。
- **别名建立行**给被指向的资源记一条 `A`（`indirect`）：`dst = src;`、`T *dst = (T *) src;`、
  线程函数里 `int *p = (int *) arg;`（`arg` 所指的资源记 `A`）。`src` 自己是资源指针时，它记 `R` + `A`（`direct`）。
  例：`mp1 = mp;` → `mp: ["R", "A"]`、`mutex1: ["A"]`；`q = p;`（`p`、`q` 都指向 `data`）→ `p: ["R", "A"]`、`q: ["W"]`、`data: ["A"]`；
  `z = y;`（`y` 是堆根，`z` 是局部别名）→ `y: ["R", "A"]`。
- 链式赋值 `a = b = e;`：排在中间的 `b` 记 `R` + `W`（被写，值又被传下去），`a` 记 `W`。
- 函数指针变量作为资源：`fp()` 记 `R`，`fp = f` 记 `W`，`g = fp` 记 `R`；函数名本身不是资源。
- 把指针按值交给 `pthread_create` 作为线程参数（`pthread_create(.., thread, p)`）：这是 `p` 所指资源的地址
  交给新线程的时刻，对 `p` 记 `R` 和 `A`（与别名建立行同一条规则）。
- 同步对象也包括内核风格的接口：`mutex_lock(&m)`、`spin_lock(&s)`、`atomic_inc(&a)`、`wait_for_completion(&c)`
  等对同步对象记 `R` + `W`。
- 会写入内存的库函数按效果记：`scanf("%d", &x)`、`fscanf`、`sscanf` 对后面的指针参数记 `W`。
- **直接访问是静态事实。** 只要源码的某一行写出了对某个资源的访问，这一行就是它的 use，不论所在的函数是否会被调用、
  这个分支在运行时是否可能发生、或者条件表达式是否会短路。不要用可达性或取值推理去删除直接访问。
  需要调用链的只是**间接归属**：从未被调用的函数里，经形参的访问不归属到任何资源；同一函数里对资源名字的直接访问照常记录。
- 宏的调用参数根本不会被求值时（例如 `#define fprintf(...) do { } while (0)`、驱动代码里的 `dev_dbg(..)`），
  调用行上不记 use。
- 把指向资源的指针**按值**传给函数（`f(p)`，其中 `p` 是别名、指针字段或指针参数）：调用行本身不是对该资源的访问，
  不记 use；资源经被调函数的指针参数发生的访问记在被调函数里各自的行上。只有 `p` 自己就是资源的根时，
  调用行才记它的一条 `R`。会读取所指内存的库函数除外：`free(p)`、`strlen(p)`、`strcmp(p, ..)` 在调用行记 `R`；
  同步接口见上面的规则。
- 原子操作内建函数（`__sync_fetch_and_add(&x, 1)`、`__atomic_load_n(&x, ..)`、`__atomic_store_n(&x, ..)`）按效果记：
  读改写是 `R` + `W`，只读是 `R`，只写是 `W`。
- 只做指针运算、没有解引用的代码不算访问（例如 `container_of` 根据 `dev` 算出 `&data`）；
  之后通过得到的指针解引用时才记。

**不算 use**：

- 声明和声明里的初始化式（`int x = 0;` 属于 `decl` / `impl`）；
- `sizeof(x)`、`_Alignof` 里的出现；
- 注释、字符串字面量里的出现；
- 同名但不是这个变量的标识符（例如别的函数里的同名局部变量、宏定义行里的文本）。

**type**：

- `direct`：这一行源码里写出了该资源的名字。按 key 的路径判断：`a`、`a.b`、`a->b`、`a[i].b` 都算写出了 `a.b`。
- `indirect`：这一行没有写出资源的名字，访问经由别名、指针参数或宏展开完成。
- 同一行两种都有时记 `direct`。
- 别的函数里有同名局部变量时，那一行写出的名字指的是那个局部变量，不是资源，所以是 `indirect`。
  例如线程函数里的 `struct thread *t = arg; t->data = 1;`，而资源是 main 里的另一个 `t`。

**level**：等于 key 的层数，`a` 是 1，`a.b` 是 2，`a.b.c` 是 3。

## 5. 经指针和别名的访问

访问归属于**拥有这块存储的变量**，而不是指向它的指针或参数。

```c
int myglobal1;                              // 资源
void munge(pthread_mutex_t *m, int *v) {
  *v = *v + 1;                              // 第 3 行：myglobal1 的 indirect use，op ["R", "W"]
}
int main(void) {
  munge(&mutex1, &myglobal1);               // 第 6 行：myglobal1 的 direct use，op ["A"]
}
```

- 线程入口函数的参数同理：`pthread_create(.., thread, &data)` 之后，`thread` 里经 `arg` 对 `data` 的访问都记到 `data` 上，类型是 `indirect`。
- 局部指针别名一样：`z = d; z->y` 属于 `d`，`indirect`。
- 宏展开出来的访问记在**宏调用所在的行**，类型是 `indirect`；宏定义行本身不算 use。

## 6. race 标注（分析包里的 `race_gt`）

racing 程序的分析包给出了每条 race 的变量名和访问行（已换算成原始行号）。
每条 race 的 `A`、`B` 两侧各是一个**候选行列表**，其中任何一行存在对应 use 即算覆盖。
这些变量一定是共享资源，不能删除。标注里的名字与代码对不上时，按该行实际访问到的资源归属，并在 notes 里说明。
常见的两种情况：标注写的是节点的字段名（`write`、`next`），对应的资源是 `q.head.write` 这样的路径；
标注的变量名在源码里不存在（`ts->data`，实际是 `t->data`），按该行实际访问的资源记录。

## 7. 工作步骤（人工或分析 agent）

1. 通读源码，对照分析包里的草稿、变量清单、宏提示、symtool 结果和 flags。
2. 逐项核对并修正草稿。分析器覆盖不到、需要人工判断的部分：
   - 宏展开后的访问；
   - 经函数返回值或结构体字段取得的指针；
   - 多级指针、嵌套的结构体；
   - 逃逸的局部变量和 `heap` 标记；
   - `direct` / `indirect` 的划分。
3. 用 `python3 share_list_tool/validate.py --unit <源文件路径>` 校验，直到没有 ERROR。
4. 在 `share_list_tool/work/notes/<源文件路径>.json` 记录没把握的条目：

```json
{"file": "sv-benchmarks/c/pthread/bigshot_p.c",
 "uncertain": [{"key": "v", "line": 29, "issue": "strcpy 是否应同时记为堆块的 W"}],
 "notes": ["人工核对过的要点"]}
```

不要修改源文件，不要执行 git 命令。
