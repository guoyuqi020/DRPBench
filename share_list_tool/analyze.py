"""libclang pre-analysis of one program.

For every variable declared in the program's member files, collect the lines on
which its storage is read (R), written (W) or has its address handed out (A).
Accesses through pointer parameters and simple pointer aliases are attributed to
the variable that owns the storage, and struct field accesses are expanded:
``a.b = 1`` is a write of ``a`` (level 1) and of ``a.b`` (level 2).

The result is a *draft*: pointers loaded from struct fields, double indirection
and heap objects without an owning variable are not resolved and are reported
in ``flags`` for manual review.
"""

from __future__ import annotations

import re
import subprocess
from collections import defaultdict

import clang.cindex as ci

from units import REPO_ROOT

CK = ci.CursorKind
TK = ci.TypeKind

ARRAY_KINDS = (TK.CONSTANTARRAY, TK.INCOMPLETEARRAY, TK.VARIABLEARRAY)
# a heap block that is known only from the allocation site (remapped to the field or array that receives it)
HEAP_MARK = ("h", None, ())
# how deep a chain of struct fields is followed (A.next.next.next stops here)
MAX_FIELD_PATH = 5
# functions whose pointer arguments from this index on are written (variadic)
VARIADIC_WRITERS = {"scanf": 1, "fscanf": 1, "sscanf": 1, "__isoc99_scanf": 1, "__isoc99_fscanf": 1, "__isoc99_sscanf": 1}
ATTR_CALL_RE = re.compile(r"^pthread_(?:mutex|cond|barrier|rwlock|spinlock)attr_(init|destroy|set\w*|get\w*)$")
WRAP_KINDS = (CK.UNEXPOSED_EXPR, CK.CSTYLE_CAST_EXPR, CK.PAREN_EXPR)
CHAIN_KINDS = WRAP_KINDS + (CK.DECL_REF_EXPR, CK.MEMBER_REF_EXPR, CK.ARRAY_SUBSCRIPT_EXPR, CK.UNARY_OPERATOR)
COMPOUND_OPS = {"+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
ASSIGN_OPS = COMPOUND_OPS | {"="}
ALLOC_NAMES = {"malloc", "calloc", "realloc", "aligned_alloc", "strdup"}
# what well-known library functions do to the storage their pointer arguments point to
LIBC_EFFECTS = {
    "strcpy": {0: "W", 1: "R"}, "strncpy": {0: "W", 1: "R"}, "strcat": {0: "W", 1: "R"},
    "strncat": {0: "W", 1: "R"}, "memcpy": {0: "W", 1: "R"}, "memmove": {0: "W", 1: "R"},
    "mempcpy": {0: "W", 1: "R"}, "memccpy": {0: "W", 1: "R"}, "memset": {0: "W"},
    "memcmp": {0: "R", 1: "R"}, "sprintf": {0: "W"}, "snprintf": {0: "W"},
    "vsprintf": {0: "W"}, "vsnprintf": {0: "W"}, "sscanf": {0: "R"}, "gets": {0: "W"},
    "fgets": {0: "W"}, "strerror_r": {1: "W"}, "free": {0: "R"}, "strlen": {0: "R"}, "strcmp": {0: "R", 1: "R"},
}
UNEVAL_OPS = {"sizeof", "_Alignof", "__alignof__", "alignof", "__builtin_offsetof", "typeof", "__typeof__"}
UNARY_OPS = {"&", "*", "+", "-", "~", "!", "++", "--"}
SYNC_CALL_RE = re.compile(
    r"^(pthread_(?:mutex_(?:lock|unlock|trylock|timedlock|init|destroy)|cond_(?:wait|timedwait|signal|"
    r"broadcast|init|destroy)|barrier_(?:wait|init|destroy)|rwlock_(?:rdlock|wrlock|unlock|tryrdlock|"
    r"trywrlock|init|destroy)|spin_(?:lock|unlock|trylock|init|destroy)|rwlock_(?:rdlock|wrlock|unlock|init|destroy)"
    r"|barrier_(?:wait|init|destroy)|cond_(?:wait|signal|broadcast|init|destroy))|sem_(?:wait|post|init|destroy|"
    r"trywait|timedwait)|mutex_(?:lock|unlock|trylock|init|is_locked)|raw_spin_(?:lock|unlock|trylock|lock_irqsave|"
    r"unlock_irqrestore|lock_bh|unlock_bh)|spin_(?:lock|unlock|trylock|is_locked|lock_irqsave|unlock_irqrestore|"
    r"lock_bh|unlock_bh)|down(?:_interruptible|_trylock)?|up|sema_init|init_completion|(?:re)?init_completion"
    r"|complete(?:_all)?|wait_for_completion(?:_interruptible|_timeout|_killable)?)$"
)
SYNC_TYPE_RE = re.compile(r"\b(pthread_(?:mutex|cond|barrier|rwlock|spinlock|once)_t|sem_t)\b")
HANDLE_RE = re.compile(r"^\s*(?:const\s+)?pthread_t\s*(?:\*\s*)*(?:\[[^\]]*\]\s*)*$")
# atomic builtins: what they do to the storage their first pointer argument points to
ATOMIC_EFFECTS = {
    "__atomic_load_n": "R", "__atomic_load": "R", "__atomic_store_n": "W", "__atomic_store": "W",
    "__atomic_exchange_n": "RW", "__atomic_exchange": "RW", "__atomic_compare_exchange_n": "RW",
    "__atomic_compare_exchange": "RW", "__atomic_fetch_add": "RW", "__atomic_fetch_sub": "RW",
    "__atomic_fetch_and": "RW", "__atomic_fetch_or": "RW", "__atomic_fetch_xor": "RW",
    "__atomic_add_fetch": "RW", "__atomic_sub_fetch": "RW", "__atomic_and_fetch": "RW",
    "__atomic_or_fetch": "RW", "__atomic_xor_fetch": "RW", "__atomic_test_and_set": "RW",
    "__atomic_clear": "W", "__sync_fetch_and_add": "RW", "__sync_fetch_and_sub": "RW",
    "__sync_fetch_and_or": "RW", "__sync_fetch_and_and": "RW", "__sync_fetch_and_xor": "RW",
    "__sync_add_and_fetch": "RW", "__sync_sub_and_fetch": "RW", "__sync_or_and_fetch": "RW",
    "__sync_and_and_fetch": "RW", "__sync_xor_and_fetch": "RW", "__sync_val_compare_and_swap": "RW",
    "__sync_bool_compare_and_swap": "RW", "__sync_lock_test_and_set": "RW", "__sync_lock_release": "W",
}
TLS_RE = re.compile(r"\b(__thread|_Thread_local|thread_local)\b")


def _plain_name(name: str) -> str:
    """Drop the size suffix of a builtin: ``__sync_fetch_and_add_4`` -> ``__sync_fetch_and_add``."""
    return re.sub(r"_\d+$", "", name) if name else name


def gcc_include_dirs() -> list[str]:
    try:
        out = subprocess.run(
            ["gcc", "-E", "-Wp,-v", "-x", "c", "-"], input="", capture_output=True, text=True, timeout=30
        ).stderr
    except (OSError, subprocess.SubprocessError):
        return []
    return [ln.strip() for ln in out.splitlines() if ln.startswith(" ") and ln.strip()]


class Var:
    __slots__ = (
        "id", "name", "kind", "scope", "file", "line", "impl_line", "type", "is_ptr", "is_array",
        "is_tls", "is_const", "is_handle", "is_sync", "is_record", "is_ptr_array",
    )

    def info(self) -> dict:
        d = {k: getattr(self, k) for k in self.__slots__ if k not in ("id", "scope")}
        d["function"] = None if self.scope == "file" else self.scope
        return d


class Acc:
    """A storage location chain produced while walking an expression.

    kind 'var'     : a variable plus a field path (``a``, ``a.b``)
    kind 'val'     : a pointer value (a pointer variable, or ``&chain``)
    kind 'pending' : a dereference whose targets are resolved after the alias fixpoint
    """

    __slots__ = ("kind", "var", "fields", "node", "objs", "req")

    def __init__(self, kind, var=None, node=None, objs=(), req=None):
        self.kind = kind
        self.var = var
        self.fields: list = []
        self.node = node
        self.objs = tuple(objs)
        self.req = req

    def add_field(self, name: str, fd_hash) -> "Acc":
        item = (name, fd_hash)
        if self.kind in ("var", "val"):
            self.fields.append(item)
        elif self.kind == "pending":
            self.req["fields"].append(item)
        return self


class Analysis:
    def __init__(self, main_file: str, member_files, include_dirs: list[str] | None = None):
        self.main_file = main_file
        self.members = set(member_files)
        self.include_dirs = include_dirs if include_dirs is not None else gcc_include_dirs()
        self.parent: dict[int, object] = {}
        self.cursors: dict[int, object] = {}
        self.kids: dict[int, list[int]] = {}
        self.uop: dict[int, str] = {}
        self.bop: dict[int, str] = {}
        self.toks: dict[int, tuple] = {}
        self.vars: dict[str, Var] = {}
        self.by_cursor: dict[int, Var] = {}
        self.functions: dict[int, str] = {}
        self.pts: dict[tuple, set] = defaultdict(set)
        self.edges: list[tuple] = []
        self.directs: list[tuple] = []
        self.pending: list[dict] = []
        self.effect_reqs: list[tuple] = []
        # pointers kept in struct fields and in arrays of pointers
        self.fstores: list[tuple] = []   # (field, value)   x->f = value
        self.floads: list[tuple] = []    # (node, field)    p = x->f
        self.fbinds: list[tuple] = []    # (node, field)    g(x->f)
        self.alias_reqs: list[tuple] = []  # ('node', node, pos) | ('fld', field, pos): a pointer to it is copied
        self.astores: list[tuple] = []   # (node, value)    arr[i] = value
        # (variable id, field path) pairs that denote a heap block; an empty path is the variable itself
        self.heap_paths: set = set()
        # heap block -> blocks that received it through a helper's return value: the block a helper
        # allocates and initialises through a local pointer belongs to whoever keeps it
        self.heap_alias: dict = {}
        self.raw: dict[tuple, set] = {}
        self.raw_direct: set = set()
        self.flags: list[dict] = []
        self.heap_lines: dict[str, set] = defaultdict(set)
        self.addr_local_lines: dict[str, set] = defaultdict(set)
        self.external_addr: dict[str, set] = defaultdict(set)
        self.sync_locals: dict[str, set] = defaultdict(set)
        self.thread_params: list[tuple] = []
        self.thread_value_ptrs: list[tuple] = []
        self.lines: dict[str, list[str]] = {}
        self.errors: list[str] = []
        self.escaped: dict[str, str] = {}
        for m in self.members:
            with open(m, encoding="utf-8", errors="replace") as fh:
                self.lines[m] = fh.read().split("\n")

    # ------------------------------------------------------------ parsing

    def parse(self) -> None:
        args = ["-I" + d for d in self.include_dirs]
        for m in sorted(self.members):
            d = m.rsplit("/", 1)[0]
            if "-I" + d not in args:
                args.append("-I" + d)
        index = ci.Index.create()
        tu = index.parse(self.main_file, args=args, options=ci.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
        self.errors = [d.spelling for d in tu.diagnostics if d.severity >= ci.Diagnostic.Error]
        stack = list(tu.cursor.get_children())
        while stack:
            c = stack.pop()
            loc = c.location
            f = loc.file.name if loc.file is not None else None
            if f not in self.members:
                continue
            h = c.hash
            self.cursors[h] = c
            children = list(c.get_children())
            self.kids[h] = [k.hash for k in children]
            if c.kind in (CK.UNEXPOSED_EXPR, CK.CXX_UNARY_EXPR):
                try:
                    first = next(c.get_tokens()).spelling
                except StopIteration:
                    first = ""
                if first in UNEVAL_OPS:
                    continue  # unevaluated operand: nothing inside is an access
            for k in children:
                self.parent[k.hash] = c
                stack.append(k)
            self._declare(c, f, loc.line)

    def _declare(self, c, f: str, line: int) -> None:
        k = c.kind
        if k == CK.FUNCTION_DECL:
            self.functions[c.hash] = c.spelling
            return
        if k not in (CK.VAR_DECL, CK.PARM_DECL):
            return
        typ = c.type
        elem = typ
        while elem.kind in ARRAY_KINDS:
            try:
                elem = elem.get_array_element_type()
            except Exception:
                break
        try:
            is_record = elem.get_canonical().kind == TK.RECORD
        except Exception:
            is_record = False
        sc = c.storage_class
        owner = c.semantic_parent
        in_func = owner is not None and owner.kind in (CK.FUNCTION_DECL, CK.CXX_METHOD)
        if k == CK.PARM_DECL:
            kind = "param"
        elif sc == ci.StorageClass.STATIC:
            kind = "static"
        else:
            kind = "local" if in_func else "global"
        scope = owner.spelling if in_func else "file"
        text = self.lines[f][line - 1] if line - 1 < len(self.lines.get(f, [])) else ""
        if kind == "param":
            vid = f"{f}:{scope}:{line}:{c.extent.start.column}:{c.spelling}"
        elif in_func:
            vid = f"{f}:{scope}:{line}:{c.extent.start.column}:{c.spelling}"
        else:
            vid = f"{f}::{c.get_usr()}"
        v = self.vars.get(vid)
        # a file-scope declaration is a definition unless it is a bare `extern` declaration
        is_def = in_func or k == CK.PARM_DECL or sc != ci.StorageClass.EXTERN
        if v is None:
            v = Var()
            v.id, v.name, v.kind, v.scope, v.file = vid, c.spelling, kind, scope, f
            v.line, v.impl_line = line, (line if is_def else None)
            v.type, v.is_ptr, v.is_array = typ.spelling, typ.kind == TK.POINTER, typ.kind in ARRAY_KINDS
            v.is_tls, v.is_const, v.is_handle = bool(TLS_RE.search(text)), bool(typ.is_const_qualified()), bool(HANDLE_RE.match(typ.spelling))
            v.is_sync, v.is_record = bool(SYNC_TYPE_RE.search(elem.spelling)), is_record
            v.is_ptr_array = typ.kind in ARRAY_KINDS and elem.kind == TK.POINTER
            self.vars[vid] = v
        else:
            v.line = min(v.line, line)
            if is_def and v.impl_line is None:
                v.impl_line = line
        self.by_cursor[c.hash] = v

    # ----------------------------------------------------------- utilities

    def _file_of(self, h: int):
        c = self.cursors.get(h)
        if c is None:
            return None
        loc = c.location
        return (loc.file.name, loc.line) if loc.file is not None else None

    def _text(self, h: int) -> str:
        try:
            return " ".join(t.spelling for t in self.cursors[h].get_tokens())
        except Exception:
            return ""

    def _var_of(self, h: int) -> Var | None:
        c = self.cursors.get(h)
        if c is None or c.kind != CK.DECL_REF_EXPR:
            return None
        try:
            ref = c.referenced
        except Exception:
            return None
        return self.by_cursor.get(ref.hash) if ref is not None else None

    def _node_var(self, node: tuple) -> Var | None:
        return self.vars.get(node[1])

    def _unwrap(self, h: int) -> int:
        """Strip parentheses, casts and implicit-conversion wrappers.

        The operand is the only child, except that a C-style cast also carries a
        TYPE_REF child in front of it.
        """
        while True:
            c = self.cursors.get(h)
            kids = self.kids.get(h, [])
            if c is None or c.kind not in WRAP_KINDS or not kids or (c.kind != CK.CSTYLE_CAST_EXPR and len(kids) != 1):
                return h
            h = kids[-1]

    def _is_first(self, cur: int, par: int) -> bool:
        ch = self.kids.get(par, [])
        return bool(ch) and ch[0] == cur

    def _tokens(self, h: int) -> tuple[list[str], bool]:
        """(spellings, reliable).

        For an expression that came out of a macro expansion libclang returns the tokens of
        the macro body followed by unrelated tokens, not the tokens of the invocation line.
        Such a list is flagged unreliable: it does not start with the text at the cursor's extent.
        """
        if h not in self.toks:
            c = self.cursors[h]
            toks = [t.spelling for t in c.get_tokens()]
            start = c.extent.start
            lines = self.lines.get(start.file.name, []) if start.file is not None else []
            text = lines[start.line - 1][start.column - 1:] if start.line - 1 < len(lines) else ""
            head = text.lstrip()
            reliable = bool(toks) and head.startswith(toks[0])
            rest = head[len(toks[0]):] if reliable else ""
            if reliable and re.match(r"^\w+$", toks[0]) and re.match(r"^[\w$]", rest):
                reliable = False  # 'spin_unlock(..)' merely starts with the token 's'
            self.toks[h] = (toks, reliable)
        return self.toks[h]

    def _unary_op(self, h: int) -> str:
        if h not in self.uop:
            c = self.cursors[h]
            op = ""
            if c.kind == CK.UNARY_OPERATOR:
                toks, reliable = self._tokens(h)
                if toks and toks[0] in UNARY_OPS:
                    op = toks[0]  # prefix form, also for macro-expanded expressions
                elif reliable and len(toks) >= 2 and toks[-1] in ("++", "--"):
                    op = toks[-1]  # postfix form
                elif not reliable and self.parent.get(h) is not None and \
                        self.parent[h].kind in (CK.COMPOUND_STMT, CK.FOR_STMT, CK.WHILE_STMT, CK.DO_STMT, CK.IF_STMT):
                    op = "++"  # postfix ++/-- of a macro-expanded statement: the value is not used
            self.uop[h] = op
        return self.uop[h]

    def _binary_op(self, h: int) -> str:
        if h not in self.bop:
            c = self.cursors[h]
            op = ""
            toks, reliable = self._tokens(h)
            if c.kind == CK.COMPOUND_ASSIGNMENT_OPERATOR:
                op = next((t for t in toks[:8] if t in COMPOUND_OPS), "+=")
            elif c.kind == CK.BINARY_OPERATOR and len(self.kids.get(h, [])) > 1:
                if reliable:
                    # the operator is the first token after the left operand; an operand's extent is
                    # reliable, its location may point at a member name in the middle of the expression
                    lhs_end = self.cursors[self.kids[h][0]].extent.end
                    op = ""
                    for t in c.get_tokens():
                        tl = t.location
                        if (tl.line, tl.column) >= (lhs_end.line, lhs_end.column):
                            op = t.spelling
                            break
                else:
                    # macro-expanded expression: the tokens are the macro body from this node on,
                    # so the assignment operator, if any, follows the short left-hand side
                    op = ""
                    for t in toks[:60]:  # the macro body from this node on, up to the end of the statement
                        if t in ASSIGN_OPS:
                            op = t
                            break
                        if t == ";":
                            break
                    if not op and self._statement_context(h):
                        op = "="  # `cnd_broadcast(c)` expands to the statement `(c = 1)`: a discarded value means a store
            self.bop[h] = op
        return self.bop[h]

    def _call_name(self, h: int) -> str:
        try:
            ref = self.cursors[h].referenced
        except Exception:
            ref = None
        if ref is not None and ref.kind == CK.FUNCTION_DECL:
            return ref.spelling
        try:
            return next(self.cursors[h].get_tokens()).spelling
        except StopIteration:
            return ""

    def _call_args(self, h: int) -> list[int]:
        """Direct child hashes of a call, minus the callee slot."""
        return self.kids.get(h, [])[1:]

    def _function_of(self, h: int):
        seen = 0
        while h is not None and seen < 10_000:
            c = self.cursors.get(h)
            if c is not None and c.kind == CK.FUNCTION_DECL:
                return h
            p = self.parent.get(h)
            h = p.hash if p is not None else None
            seen += 1
        return None

    def _flag(self, pos, kind: str, detail: str = "") -> None:
        f, line = pos if pos is not None else (None, None)
        detail = detail[:160]
        if any(x["kind"] == kind and x["file"] == f and x["line"] == line and x["detail"] == detail for x in self.flags):
            return
        self.flags.append({"file": f, "line": line, "kind": kind, "detail": detail})

    def _emit(self, obj: tuple, fields: list, pos, op: str, direct: bool = False) -> None:
        """Record an access. ``direct``: reached through the resource's own name,
        not through a pointer or a function parameter."""
        if pos is None:
            return
        key = (obj, tuple(fields), pos[0], pos[1])
        self.raw.setdefault(key, set()).update(op)
        if direct:
            self.raw_direct.add(key)

    # ------------------------------------------------------- expressions

    def _access(self, h: int, op: str) -> Acc | None:
        h = self._unwrap(h)
        c = self.cursors.get(h)
        if c is None:
            return None
        k = c.kind
        if k == CK.DECL_REF_EXPR:
            v = self._var_of(h)
            if v is None:
                return None
            return Acc("val", node=("p", v.id)) if v.is_ptr else Acc("var", var=v)
        if k == CK.MEMBER_REF_EXPR:
            ch = self.kids.get(h, [])
            if not ch:
                return None
            base = self._access(ch[0], op)
            if base is None:
                return None
            try:
                fd = c.referenced
            except Exception:
                fd = None
            fd_hash = fd.hash if fd is not None and fd.kind == CK.FIELD_DECL else None
            base_type = self.cursors[self._unwrap(ch[0])].type if ch[0] in self.cursors else None
            if base_type is not None and base_type.kind == TK.POINTER:
                base = self._deref(base, h, op)
                if base is None:
                    return None
            return base.add_field(c.spelling, fd_hash)
        if k == CK.ARRAY_SUBSCRIPT_EXPR:
            ch = self.kids.get(h, [])
            if not ch:
                return None
            bh = self._unwrap(ch[0])
            bc = self.cursors.get(bh)
            if bc is not None and bc.type.kind in ARRAY_KINDS:
                return self._access(ch[0], op)  # element of an array: same variable
            base = self._access(ch[0], op)
            return None if base is None else self._deref(base, h, op)
        if k == CK.UNARY_OPERATOR:
            u = self._unary_op(h)
            ch = self.kids.get(h, [])
            if u in ("*", "++", "--") and ch:
                base = self._access(ch[0], op)
                if base is None:
                    return None
                return self._deref(base, h, op) if u == "*" else base
        return None

    def _fld_from_acc(self, acc: Acc | None):
        """Describe a pointer stored in a struct field: (container source, path to the struct, field).

        The container source is ``('var', id)`` for a struct reached by name, ``('node', n)``
        for the pointees of pointer variable ``n``, ``('objs', objs)`` for ``&x`` forms and
        ``('fldnode', fld)`` for objects reached through another field pointer.
        """
        if acc is None:
            return None
        if acc.kind == "var":
            if not acc.fields:
                return None
            return (("var", acc.var.id), tuple(acc.fields[:-1]), acc.fields[-1])
        if acc.kind == "pending":
            req = acc.req
            if not req["fields"]:
                return None
            if req.get("fld") is not None:
                src = ("fldnode", req["fld"])
            elif req["node"] is not None:
                src = ("node", req["node"])
            else:
                src = ("objs", req["objs"])
            return (src, tuple(req["fields"][:-1]), req["fields"][-1])
        return None

    def _value_desc(self, acc: Acc | None, rhs: int):
        """What kind of pointer value expression ``rhs`` is (see ``_value_objects``)."""
        rc = self.cursors.get(rhs)
        if rc is None:
            return None
        if rc.kind == CK.BINARY_OPERATOR and self._binary_op(rhs) == "=" and len(self.kids.get(rhs, [])) > 1:
            inner = self._unwrap(self.kids[rhs][1])
            return self._value_desc(self._access(inner, "R"), inner)
        if rc.kind == CK.CALL_EXPR:
            if self._call_name(rhs) in ALLOC_NAMES:
                return ("heap",)
            try:
                callee = rc.referenced
            except Exception:
                callee = None
            if callee is not None and callee.hash in self.functions:
                return ("ret", callee.hash)
            return None
        if acc is None:
            return None
        if acc.kind == "val":
            if acc.node is not None:
                return ("addr_of", acc.node, tuple(acc.fields)) if acc.fields else ("node", acc.node)
            return ("objs", acc.objs)
        fld = self._fld_from_acc(acc)
        if fld is not None:
            return ("fld",) + fld
        if acc.kind == "var" and acc.var.is_ptr_array:
            return ("node", ("p", acc.var.id))
        if acc.kind == "var" and acc.var.is_array:
            return ("objs", (("v", acc.var.id, ()),))
        if acc.kind == "pending" and acc.req["node"] is not None and not acc.req["fields"]:
            return ("node", acc.req["node"])
        return None

    def _deref(self, acc: Acc, h: int, op: str) -> Acc | None:
        pos = self._file_of(h)
        if acc.kind == "val":
            if acc.node is not None:
                v = self._node_var(acc.node)
                if v is not None:
                    # the pointer stands for the storage it reaches: it records the op of the access made
                    # through it (write W, read-modify-write R+W, read R); loading the pointer value
                    # is not a separate read
                    self._emit(("v", v.id), [], pos, op if op in ("W", "RW", "R") else "R", direct=True)
            req = {"node": acc.node, "objs": acc.objs, "fields": [], "pos": pos, "op": op, "text": self._text(h)}
            self.pending.append(req)
            return Acc("pending", req=req)
        fld = self._fld_from_acc(acc)  # a pointer kept in a struct field, e.g. q.head->read
        if fld is not None:
            if acc.kind == "var":
                self._emit(("v", acc.var.id), acc.fields, pos, op if op in ("W", "RW", "R") else "R", direct=True)  # through the pointer field
            if acc.kind == "var":
                spelled = True  # q.head->next: the chain starts at the resource's own name
            elif acc.req.get("fld") is not None:
                spelled = bool(acc.req.get("direct"))  # continues a chain that was spelled so far
            else:  # continues a dereference of a pointer variable: spelled if that pointer is the resource
                node = acc.req["node"]
                nv = self._node_var(node) if node is not None else None
                spelled = nv is not None and node[1] == nv.id
            req = {"node": None, "objs": (), "fld": fld, "fields": [], "pos": pos, "op": op,
                   "text": self._text(h), "direct": spelled}
            self.pending.append(req)
            return Acc("pending", req=req)
        if acc.kind == "var" and acc.var.is_ptr_array:  # slot[i]->x: a pointer kept in an array of pointers
            self._emit(("v", acc.var.id), [], pos, op if op in ("W", "RW", "R") else "R", direct=True)
            req = {"node": ("p", acc.var.id), "objs": (), "fields": [], "pos": pos, "op": op, "text": self._text(h)}
            self.pending.append(req)
            return Acc("pending", req=req)
        if acc.kind == "var":  # a pointer kept in a struct field or array element that is not tracked
            self._emit(("v", acc.var.id), acc.fields, pos, "R", direct=True)
            self._flag(pos, "deref_through_field", self._text(h))
            return None
        if acc.kind == "pending":  # **pp
            self._flag(pos, "double_deref", self._text(h))
        return None

    def _eval(self, h: int, op: str) -> Acc | None:
        acc = self._access(h, op)
        if acc is None:
            return None
        pos = self._file_of(h)
        if acc.kind == "var":
            self._emit(("v", acc.var.id), acc.fields, pos, op, direct=True)
        elif acc.kind == "val":
            if acc.node is not None:
                v = self._node_var(acc.node)
                if v is not None:
                    self._emit(("v", v.id), [], pos, op, direct=True)
            for k, vid, path in acc.objs:
                self._emit((k, vid), list(path) + acc.fields, pos, op, direct=True)
        return acc

    def _addr_acc(self, acc: Acc | None) -> Acc | None:
        """The pointer value ``&acc``."""
        if acc is None:
            return None
        if acc.kind == "var":
            return Acc("val", objs=(("v", acc.var.id, tuple(acc.fields)),))
        if acc.kind == "val":
            if acc.node is not None:
                return acc
            return Acc("val", objs=tuple((k, vid, tuple(path) + tuple(acc.fields)) for k, vid, path in acc.objs))
        if acc.kind == "pending":  # &(*p), &p[i] or &p->f: the pointer value itself
            out = Acc("val", node=acc.req["node"], objs=acc.req["objs"])
            out.fields = list(acc.req["fields"])
            return out
        return None

    def _extends(self, cur: int, par: int) -> bool:
        """True when ``par`` continues the access chain that ``cur`` belongs to."""
        pc = self.cursors.get(par)
        if pc is None:
            return False
        k = pc.kind
        kids = self.kids.get(par, [])
        if k in WRAP_KINDS:
            return bool(kids) and kids[-1] == cur and (k == CK.CSTYLE_CAST_EXPR or len(kids) == 1)
        if k in (CK.MEMBER_REF_EXPR, CK.ARRAY_SUBSCRIPT_EXPR):
            return self._is_first(cur, par)
        return k == CK.UNARY_OPERATOR and self._unary_op(par) in ("&", "*", "++", "--") and self._is_first(cur, par)

    # --------------------------------------------------------- traversal

    def run(self) -> dict:
        self.parse()
        for h in list(self.cursors):
            if self.cursors[h].kind not in CHAIN_KINDS:
                continue
            par = self.parent.get(h)
            if par is None or not self._extends(h, par.hash):
                self._top(h)
        self._non_chain_values()
        return self.build()

    def _non_chain_values(self) -> None:
        """Pointer values that are calls (or other non-chain expressions).

        Such expressions are not access chains, so they are never a chain top and
        never reach ``_top``: the argument of ``f(malloc(..))``, the right-hand side of
        ``p = make(..)`` or the initializer of ``T *p = make(..)``.
        """
        for h, c in list(self.cursors.items()):
            k = c.kind
            kids = self.kids.get(h, [])
            if k == CK.CALL_EXPR:
                for i, arg in enumerate(kids[1:]):
                    if arg in self.cursors and self.cursors[arg].kind not in CHAIN_KINDS:
                        self._bind(h, i, None, arg, self._value_desc(None, arg))
            elif k == CK.BINARY_OPERATOR and self._binary_op(h) == "=" and len(kids) > 1:
                rhs = kids[1]
                if rhs in self.cursors and self.cursors[rhs].kind not in CHAIN_KINDS:
                    self._rhs_constraint(self._lhs_pointer(kids[0]), rhs, None)
            elif k == CK.VAR_DECL and len(kids) > 1:
                init = kids[-1]
                if init in self.cursors and self.cursors[init].kind not in CHAIN_KINDS:
                    self._rhs_constraint(self.by_cursor.get(h), init, None)

    def _top(self, T: int) -> None:
        P = self.parent.get(T)
        if P is None:
            return
        core = self._unwrap(T)
        cc = self.cursors.get(core)
        if cc is None:
            return
        if cc.kind == CK.UNARY_OPERATOR:
            u = self._unary_op(core)
            if u == "&":
                self._address_of(core, T)
                return
            if u in ("++", "--"):
                self._eval(core, "RW")
                return
        op = self._context_op(T, P)
        pk = P.kind
        if pk == CK.CALL_EXPR and T in self.kids.get(P.hash, [])[1:]:
            # f(p) where f is known to act on *p: p records that effect (a pure write is W, sync is R+W)
            i = self.kids[P.hash].index(T) - 1
            name = _plain_name(self._call_name(P.hash))
            effect = (ATOMIC_EFFECTS.get(name) if i == 0 else None) or self._call_arg_effect(name, i)
            if effect in ("W", "RW", "R"):
                op = effect
        acc = self._eval(T, op)
        if pk == CK.BINARY_OPERATOR and self._binary_op(P.hash) == "=" and len(self.kids[P.hash]) > 1 and self.kids[P.hash][1] == T:
            self._rhs_constraint(self._lhs_pointer(self.kids[P.hash][0]), core, acc)
            return
        if op == "W" and pk == CK.BINARY_OPERATOR and self._binary_op(P.hash) == "=" and len(self.kids[P.hash]) > 1 \
                and self._is_first(T, P.hash) and cc.type is not None and cc.type.kind == TK.POINTER:
            # a pointer is stored: x->f = value, x.f = value or arr[i] = value
            rhs = self._unwrap(self.kids[P.hash][1])
            val = self._value_desc(self._access(rhs, "R"), rhs)
            fld = self._fld_from_acc(acc)
            if val is not None and fld is not None:
                self.fstores.append((fld, val))
            elif val is not None and acc is not None and acc.kind == "var" and acc.var.is_ptr_array:
                self.astores.append((("p", acc.var.id), val))
            return
        if pk == CK.RETURN_STMT and acc is not None:
            f = self._function_of(T)
            fld = self._fld_from_acc(acc)
            if fld is not None:
                self.floads.append((("ret", f), fld))
            elif acc.kind == "val" and acc.node is not None:
                self.edges.append((("ret", f), acc.node))
            return
        if pk in WRAP_KINDS and len(self.kids.get(P.hash, [])) == 1:
            gp = self.parent.get(P)
            if gp is not None and gp.kind in (CK.VAR_DECL, CK.FIELD_DECL) and self.kids[P.hash][0] == T:
                self._rhs_constraint(self.by_cursor.get(gp.hash), core, acc)
                return
        if pk == CK.VAR_DECL:  # initializer: `T *q = expr;`
            self._rhs_constraint(self.by_cursor.get(P.hash), core, acc)
            return
        if pk == CK.CALL_EXPR and T in self.kids[P.hash][1:]:
            i = self.kids[P.hash].index(T) - 1
            self._bind(P.hash, i, acc, core, None if acc is not None else self._value_desc(None, core))

    def _statement_context(self, h: int) -> bool:
        """True when expression ``h`` (through parentheses) is a statement by itself."""
        cur = h
        for _ in range(20):
            p = self.parent.get(cur)
            if p is None:
                return False
            if p.kind in WRAP_KINDS and len(self.kids.get(p.hash, [])) == 1:
                cur = p.hash
                continue
            return p.kind in (CK.COMPOUND_STMT, CK.CASE_STMT, CK.DEFAULT_STMT, CK.LABEL_STMT)
        return False

    def _context_op(self, T: int, P) -> str:
        if P.kind in (CK.BINARY_OPERATOR, CK.COMPOUND_ASSIGNMENT_OPERATOR) and self._is_first(T, P.hash):
            if P.kind == CK.COMPOUND_ASSIGNMENT_OPERATOR:
                return "RW"
            if self._binary_op(P.hash) != "=":
                return "R"
            gp = self.parent.get(P.hash)  # `a = b = e`: b is written and its value handed on to a
            if gp is not None and gp.kind == CK.BINARY_OPERATOR and self._binary_op(gp.hash) == "=" \
                    and len(self.kids.get(gp.hash, [])) > 1 and self.kids[gp.hash][1] == P.hash:
                return "RW"
            return "W"
        return "R"

    def _lhs_pointer(self, h: int) -> Var | None:
        v = self._var_of(self._unwrap(h))
        return v if v is not None and v.is_ptr else None

    def _rhs_constraint(self, lhs: Var | None, rhs: int, acc: Acc | None) -> None:
        """``lhs = rhs`` where lhs is a pointer variable."""
        if lhs is None:
            return
        node = ("p", lhs.id)
        rc = self.cursors.get(rhs)
        pos = self._file_of(rhs)
        if rc is None or pos is None:
            return
        if rc.kind == CK.CALL_EXPR:
            name = self._call_name(rhs)
            if name in ALLOC_NAMES:
                self.directs.append((node, ("h", lhs.id, ())))
                self.heap_lines[lhs.id].add(pos)
                self.heap_paths.add((lhs.id, ()))
            else:
                try:
                    callee = rc.referenced
                except Exception:
                    callee = None
                if callee is not None and callee.hash in self.functions:
                    self.edges.append((node, ("ret", callee.hash)))
                else:
                    self._flag(pos, "pointer_from_call", self._text(rhs))
            return
        if rc.kind == CK.UNARY_OPERATOR and self._unary_op(rhs) == "&":
            if acc is not None and acc.kind == "val":
                if acc.node is not None and acc.fields:  # &p->f: the field f of whatever p points to
                    self.edges.append((node, ("addr_of", acc.node, tuple(acc.fields))))
                for k, vid, path in acc.objs:
                    self.directs.append((node, (k, vid, path)))
            return
        if acc is not None and acc.kind == "val":
            if acc.node is not None:
                self.edges.append((node, acc.node))
                self.alias_reqs.append(("node", acc.node, pos))  # the address stored in src is handed to dst
            for k, vid, path in acc.objs:
                self.directs.append((node, (k, vid, path)))
            return
        val = self._value_desc(acc, rhs)
        if val is not None and val[0] in ("fld", "node", "objs", "ret", "addr_of"):
            self._apply_value(node, val)
            if val[0] == "fld":
                self.alias_reqs.append(("fld", val[1:], pos))
            return
        if rc.kind in (CK.MEMBER_REF_EXPR, CK.ARRAY_SUBSCRIPT_EXPR) or (
            rc.kind == CK.UNARY_OPERATOR and self._unary_op(rhs) == "*"
        ):
            self._flag(pos, "pointer_from_member", self._text(rhs))

    def _address_of(self, amp: int, T: int) -> None:
        W = self.parent.get(T)
        if W is None or not self.kids.get(amp):
            return
        operand = self.kids[amp][0]
        call_h = W.hash if W.kind == CK.CALL_EXPR else None
        if call_h is None:  # a builtin may wrap &x in an extra node that is the call's argument
            pw = self.parent.get(W.hash)
            if pw is not None and pw.kind == CK.CALL_EXPR and W.hash in self._call_args(pw.hash):
                call_h = pw.hash
                T = W.hash
        op = self._address_arg_op(call_h, T)
        sync = op == "RW" and bool(SYNC_CALL_RE.match(self._call_name(call_h))) and \
            T == (self._call_args(call_h) or [None])[0]
        acc = self._eval(operand, op)
        pos = self._file_of(amp)
        if acc is None or pos is None:
            return
        if acc.kind == "var" and acc.var.kind == "local":
            self.addr_local_lines[acc.var.id].add(pos)
            if sync:
                self.sync_locals[acc.var.id].add(pos)
        if call_h is not None:
            self._bind(call_h, self.kids[call_h].index(T) - 1, self._addr_acc(acc), amp)
            return
        addr = self._addr_acc(acc)
        w = W
        while w is not None and w.kind in WRAP_KINDS and len(self.kids.get(w.hash, [])) == 1:
            w = self.parent.get(w)
        if w is None:
            return
        wh = w.hash
        if w.kind == CK.BINARY_OPERATOR and self._binary_op(wh) == "=" and len(self.kids[wh]) > 1:
            self._rhs_constraint(self._lhs_pointer(self.kids[wh][0]), amp, addr)
            return
        if w.kind in (CK.VAR_DECL, CK.FIELD_DECL):
            self._rhs_constraint(self.by_cursor.get(wh), amp, addr)
            return
        if w.kind == CK.RETURN_STMT:
            f = self._function_of(wh)
            if addr is not None:
                for k, vid, path in addr.objs:
                    self.directs.append((("ret", f), (k, vid, path)))
                if addr.node is not None and addr.fields:
                    self.edges.append((("ret", f), ("addr_of", addr.node, tuple(addr.fields))))
            return
        if acc.kind == "var" and acc.var.kind == "local":
            self._flag(pos, "local_addr_stored", self._text(amp))

    def _call_arg_effect(self, name: str, i: int):
        """What a well-known function does to the storage its i-th pointer argument points to
        (None when unknown, which means the address is merely handed over: A)."""
        effect = LIBC_EFFECTS.get(name)
        if effect and i in effect:
            return effect[i]
        start = VARIADIC_WRITERS.get(name)
        if start is not None and i >= start:
            return "W"
        m = ATTR_CALL_RE.match(name)
        if m and i == 0:  # an attribute object is not a synchronisation object
            return "R" if m.group(1).startswith("get") else "W"
        if SYNC_CALL_RE.match(name):
            if i == 0 or (name in ("pthread_cond_wait", "pthread_cond_timedwait") and i == 1):
                return "RW"  # the synchronisation object itself
            if i == 2 and name == "pthread_cond_timedwait":
                return "R"
        return None  # anything else whose address is passed, attribute objects included, is A

    def _address_arg_op(self, call_h, T: int) -> str:
        """op for a chain whose address is passed as call argument ``T``: A, or what a
        synchronisation or atomic primitive does to the object."""
        if call_h is None:
            return "A"
        args = self._call_args(call_h)
        i = args.index(T) if T in args else -1
        name = _plain_name(self._call_name(call_h))
        if i == 0 and name in ATOMIC_EFFECTS:
            return ATOMIC_EFFECTS[name]
        return self._call_arg_effect(name, i) or "A"

    def _thread_param(self, call_h: int) -> Var | None:
        args = self._call_args(call_h)
        if len(args) < 3:
            return None
        start = self._unwrap(args[2])
        sc = self.cursors.get(start)
        if sc is not None and sc.kind == CK.UNARY_OPERATOR and self._unary_op(start) == "&" and self.kids.get(start):
            start = self._unwrap(self.kids[start][0])
            sc = self.cursors.get(start)
        if sc is None or sc.kind != CK.DECL_REF_EXPR:
            return None
        try:
            fn = sc.referenced
        except Exception:
            fn = None
        if fn is None or fn.kind != CK.FUNCTION_DECL:
            return None
        params = [p for p in fn.get_children() if p.kind == CK.PARM_DECL]
        return self.by_cursor.get(params[0].hash) if params else None

    def _apply_value(self, dst: tuple, val: tuple) -> None:
        """Let pointer node ``dst`` also point to whatever the value ``val`` describes."""
        kind = val[0]
        if kind == "fld":
            self.fbinds.append((dst, val[1:]))
        elif kind == "node":
            self.edges.append((dst, val[1]))
        elif kind == "ret":
            self.edges.append((dst, ("ret", val[1])))
        elif kind == "addr_of":
            self.edges.append((dst, val))
        else:
            for obj in self._value_objects(val):
                self.directs.append((dst, obj))

    def _bind(self, call_h: int, i: int, acc: Acc | None, arg_h: int, val: tuple | None = None) -> None:
        name = self._call_name(call_h)
        pos = self._file_of(arg_h)
        if pos is None or (acc is None and val is None):
            return
        if name == "pthread_create":
            if i != 3:
                return
            p0 = self._thread_param(call_h)
            if p0 is None:
                self._flag(pos, "unknown_start_routine", self._text(call_h))
                return
            dst = ("p", p0.id)
            self.thread_params.append(dst)
        else:
            name = _plain_name(name)
            effect = ATOMIC_EFFECTS.get(name) if i == 0 else None
            effect = effect or self._call_arg_effect(name, i)
            if effect is not None and acc is not None and acc.kind == "val":
                self.effect_reqs.append((acc, pos, effect))
                return
            dst = None
            try:
                callee = self.cursors[call_h].referenced
            except Exception:
                callee = None
            if callee is not None and callee.hash in self.functions:
                params = [p for p in callee.get_children() if p.kind == CK.PARM_DECL]
                if i < len(params) and params[i].type.kind == TK.POINTER:
                    dst = ("p", self.by_cursor[params[i].hash].id)
            if dst is None:
                if acc is not None and acc.kind == "val":
                    for k, vid, path in acc.objs:
                        if self.vars[vid].kind == "local":
                            self.external_addr[vid].add(pos)
                return
        if val is not None:
            self._apply_value(dst, val)
            return
        if name == "pthread_create" and i == 3 and acc.kind == "val" and acc.node is not None:
            v = self._node_var(acc.node)
            if v is not None:
                self._emit(("v", v.id), [], pos, "A", direct=True)  # the address of the block reaches a new thread
        fld = self._fld_from_acc(acc)
        if fld is not None:
            self.fbinds.append((dst, fld))
        elif acc.kind == "val":
            if acc.node is not None:
                if acc.fields:  # &p->f passed on: the field f of p's pointees
                    self.edges.append((dst, ("addr_of", acc.node, tuple(acc.fields))))
                else:
                    self.edges.append((dst, acc.node))
                if name == "pthread_create":
                    self.thread_value_ptrs.append(acc.node)
            for k, vid, path in acc.objs:
                self.directs.append((dst, (k, vid, path)))
        elif acc.kind == "var" and acc.var.is_array and not acc.fields:
            if acc.var.is_ptr_array:
                self.edges.append((dst, ("p", acc.var.id)))  # an element of an array of pointers
            else:
                self.directs.append((dst, ("v", acc.var.id, ())))  # array name decays to &arr[0]
        elif acc.kind == "pending":
            self._flag(pos, "deref_passed_as_pointer", self._text(arg_h))

    # ----------------------------------------------------------- fixpoint

    def _field_objects(self, fld: tuple) -> set:
        """Objects that contain the struct field ``fld`` (triples with the path to that struct)."""
        csrc, cpath, _ = fld
        kind = csrc[0]
        if kind == "var":
            base = {("v", csrc[1], ())}
        elif kind == "node":
            base = set(self.pts.get(csrc[1], set()))
        elif kind == "objs":
            base = set(csrc[1])
        elif kind == "fldnode":
            base = self._field_values(csrc[1])
        else:
            base = set()
        return {(k, vid, p + cpath) for (k, vid, p) in base if vid is not None and len(p) + len(cpath) < MAX_FIELD_PATH}

    def _field_values(self, fld: tuple) -> set:
        """Objects a pointer field can point to. A heap block stored in the field is the field's own block."""
        out = set()
        for cobj in self._field_objects(fld):
            for k, vid, path in self.pts.get(("f", cobj, fld[2]), set()):
                if k == "h":  # any heap block kept in this field is the field's own block
                    out.add(("h", cobj[1], cobj[2] + (fld[2],)))
                    self.heap_paths.add((cobj[1], cobj[2] + (fld[2],)))
                elif vid is not None and len(path) <= MAX_FIELD_PATH:
                    out.add((k, vid, path))
        return out

    def _value_objects(self, val: tuple) -> set:
        kind = val[0]
        if kind == "heap":
            return {HEAP_MARK}
        if kind == "node":
            return set(self.pts.get(val[1], set()))
        if kind == "objs":
            return set(val[1])
        if kind == "ret":
            return set(self.pts.get(("ret", val[1]), set()))
        if kind == "fld":
            return self._field_values(val[1:])
        if kind == "addr_of":
            return {(k, vid, path + val[2]) for k, vid, path in self.pts.get(val[1], set()) if vid is not None}
        return set()

    def _blocks(self, objs) -> set:
        """``objs`` plus the heap blocks that received these through a helper's return value."""
        out = set(objs)
        for o in objs:
            if o[0] == "h":
                out |= self.heap_alias.get(o, set())
        return out

    def _fixpoint(self) -> None:
        pts = self.pts
        for dst, obj in self.directs:
            pts[dst].add(obj)
        changed = True
        guard = 0
        while changed and guard < 100:
            changed = False
            guard += 1
            for dst, src in self.edges:
                if src[0] == "addr_of":  # &p->f: the field f of each object p points to
                    new = {(k, vid, path + src[2]) for k, vid, path in pts.get(src[1], set()) if vid is not None} - pts[dst]
                    if new:
                        pts[dst] |= new
                        changed = True
                    continue
                before = len(pts[dst])
                pts[dst] |= pts[src]
                changed = changed or len(pts[dst]) != before
                # `p = make_node()`: a heap block handed back by a helper is p's own block
                if src[0] == "ret" and dst[0] == "p" and self.vars[dst[1]].kind != "param":
                    for o in list(pts.get(src, set())):
                        if o[0] != "h":
                            continue
                        if o != HEAP_MARK and o[1] != dst[1] and self.vars[o[1]].kind == "local":
                            self.heap_alias.setdefault(o, set()).add(("h", dst[1], ()))
                    own = ("h", dst[1], ())
                    if own not in pts[dst]:
                        pts[dst].add(own)
                        self.heap_paths.add((dst[1], ()))
                        changed = True
            for fld, val in self.fstores:
                for cobj in self._field_objects(fld):
                    fnode = ("f", cobj, fld[2])
                    block = ("h", cobj[1], cobj[2] + (fld[2],))
                    new = self._value_objects(val) - pts[fnode]
                    if new:
                        pts[fnode] |= new
                        changed = True
                    for o in self._value_objects(val):  # a block still owned by a helper's local pointer
                        if o[0] == "h" and o not in (HEAP_MARK, block) and self.vars[o[1]].kind == "local":
                            self.heap_alias.setdefault(o, set()).add(block)
            for dst, fld in self.floads + self.fbinds:
                new = self._field_values(fld) - pts[dst]
                if new:
                    pts[dst] |= new
                    changed = True
            for node, val in self.astores:  # whatever heap an array of pointers receives is the array's block
                for o in self._value_objects(val):
                    if o[0] == "h" and o not in (HEAP_MARK, ("h", node[1], ())) and self.vars[o[1]].kind == "local":
                        self.heap_alias.setdefault(o, set()).add(("h", node[1], ()))
                new = {("h", node[1], ()) if o[0] == "h" else o for o in self._value_objects(val)} - pts[node]
                if ("h", node[1], ()) in new:
                    self.heap_paths.add((node[1], ()))
                if new:
                    pts[node] |= new
                    changed = True
        # a heap block that reaches a pointer variable through a helper's return value or a field
        # belongs to that variable, exactly like a direct `p = malloc(..)`
        for node, objs in list(pts.items()):
            if node[0] == "p" and HEAP_MARK in objs and self.vars[node[1]].kind != "param":
                pts[node] = (objs - {HEAP_MARK}) | {("h", node[1], ())}
                self.heap_paths.add((node[1], ()))

    def build(self) -> dict:
        self._fixpoint()
        for req in self.pending:
            if req.get("fld") is not None:
                objs = self._field_values(req["fld"])
            else:
                objs = self.pts.get(req["node"], set()) if req["node"] is not None else req["objs"]
            if not objs:
                self._flag(req["pos"], "no_pointee", req["text"])
            objs = self._blocks(objs)
            for k, vid, path in objs:
                if vid is None:
                    continue
                # a member access needs a record; skips type-incompatible alias targets
                if req["fields"] and k == "v" and not self.vars[vid].is_record:
                    continue
                # dereferencing the resource's own pointer (p->f, p[i]) spells the resource's name, so it is
                # a direct access; dereferencing an alias, a parameter or a nested field pointer is not
                if req.get("fld") is None:
                    own = req["node"] is not None and self._node_var(req["node"]).id == vid
                else:
                    own = bool(req.get("direct"))
                self._emit((k, vid), list(path) + req["fields"], req["pos"], req["op"], direct=own)
        for kind, src, pos in self.alias_reqs:
            if pos is None:
                continue
            if kind == "node":
                v = self._node_var(src)
                if v is not None:
                    self._emit(("v", v.id), [], pos, "A", direct=True)  # the pointer variable itself: R+A
                objs = self._blocks(self.pts.get(src, set()))
            else:
                objs = self._field_values(src)
            for k, vid, path in objs:
                if vid is not None:
                    self._emit((k, vid), list(path), pos, "A", direct=False)  # what it points to: A, indirect
        for acc, pos, op in self.effect_reqs:
            if acc.kind != "val":
                continue
            objs = self._blocks(self.pts.get(acc.node, set())) if acc.node is not None else acc.objs
            for k, vid, path in objs:
                if vid is None:
                    continue
                if (path or acc.fields) and k == "v" and not self.vars[vid].is_record:
                    continue
                self._emit((k, vid), list(path) + acc.fields, pos, op, direct=(acc.node is not None and acc.node[1] == vid))

        # which variables are shared resources
        resources: dict[str, str] = {}
        for v in self.vars.values():
            if v.kind in ("global", "static") and not v.is_tls and not v.is_handle:
                resources[v.id] = v.kind
        thread_objs = set()
        for n in self.thread_params + self.thread_value_ptrs:
            thread_objs |= self.pts.get(n, set())
        for k, vid, path in thread_objs:
            v = self.vars[vid]
            if v.kind == "local":
                self.escaped[vid] = "heap_to_thread" if k == "h" else "addr_to_thread"
        for v in self.vars.values():
            if v.is_ptr and v.kind in ("global", "static"):
                for k, vid, path in self.pts.get(("p", v.id), set()):
                    if self.vars[vid].kind == "local":
                        self.escaped.setdefault(vid, "heap_stored_global" if k == "h" else "addr_stored_global")
        for vid in self.sync_locals:
            self.escaped.setdefault(vid, "local_sync_object")
        for vid, why in self.escaped.items():
            if not self.vars[vid].is_handle:
                resources[vid] = "escape_local"
        return {"resources": resources, "heap_paths": set(self.heap_paths), "escaped": dict(self.escaped)}

    # -------------------------------------------------------------- output

    def _is_handle_field(self, fd_hash) -> bool:
        """True for a struct field that holds a pthread_t (fields declared in headers are not visited)."""
        fd = self.cursors.get(fd_hash) if fd_hash is not None else None
        return fd is not None and fd.kind == CK.FIELD_DECL and bool(HANDLE_RE.match(fd.type.spelling))

    def share_list(self) -> list[dict]:
        """Draft resources with location tuples; the caller converts them to schema format.

        Each resource: ``key, type, owner, decl (file, line) | None, impl (file, line) | None,
        use [{pos (file, line), op set, direct bool, level}]``.
        """
        info = self.build()
        resources = info["resources"]
        # (variable, field path) pairs that denote a heap block: the variable itself for `p = malloc()`,
        # or a pointer field, e.g. `q.head` for nodes allocated into `q->head`
        heap_paths = info["heap_paths"]
        out: dict[str, dict] = {}

        def field_decl(owner: Var, fields, k: int):
            """(decl, impl) for the k-th field of a path: the record declaring the field,
            and the declaration of the instance that contains it."""
            fd_hash = fields[k - 1][1]
            fd = self.cursors.get(fd_hash) if fd_hash is not None else None
            decl = None
            if fd is not None:
                rec = fd.semantic_parent
                if rec is not None and rec.location.file is not None and (
                    rec.location.file.name in self.members or rec.location.file.name.startswith(REPO_ROOT + "/")
                ):
                    decl = (rec.location.file.name, rec.location.line)
            if k == 1:
                return decl, (owner.file, owner.line)
            prev_hash = fields[k - 2][1]
            prev = self.cursors.get(prev_hash) if prev_hash is not None else None
            impl = (prev.location.file.name, prev.location.line) if prev is not None else None
            return decl, impl

        def ensure(owner: Var, fields, k: int) -> dict:
            key = ".".join([owner.name] + [f[0] for f in fields[:k]])
            slot = (owner.id, tuple(fields[:k]))  # same-named locals of different functions stay apart
            res = out.get(slot)
            if res is None:
                # a resource is heap-backed if it is a heap block or lies inside one reached through a pointer field
                in_heap = any((owner.id, tuple(fields[:j])) in heap_paths for j in range(k + 1))
                types = [resources[owner.id]] + (["heap"] if in_heap else [])
                if k == 0:
                    decl = (owner.file, owner.line)
                    impl = (owner.file, owner.impl_line) if owner.impl_line else None
                else:
                    decl, impl = field_decl(owner, fields, k)
                    if decl is None:
                        self._flag(None, "field_decl_unknown", key)
                    if impl is None:
                        impl = (owner.file, owner.line)
                res = {"key": key, "type": types, "owner": owner.id, "decl": decl, "impl": impl, "use": []}
                out[slot] = res
            return res

        def add(res: dict, pos, ops, level: int) -> None:
            entry = next((x for x in res["use"] if x["pos"] == pos and x["level"] == level), None)
            if entry is None:
                entry = {"pos": pos, "op": set(), "direct": False, "level": level}
                res["use"].append(entry)
            entry["op"] |= set(ops)

        for vid in resources:
            ensure(self.vars[vid], [], 0)
        for (obj, fields, f, line), ops in self.raw.items():
            k, vid = obj
            if vid not in resources:
                continue
            owner = self.vars[vid]
            fields = list(fields)
            if any(self._is_handle_field(fd) for _name, fd in fields):
                continue
            for depth in range(len(fields) + 1):
                res = ensure(owner, fields, depth)
                add(res, (f, line), ops, depth + 1)
                if (obj, tuple(fields), f, line) in self.raw_direct:
                    next(x for x in res["use"] if x["pos"] == (f, line) and x["level"] == depth + 1)["direct"] = True
        for res in out.values():
            # "direct" requires both: reached through the resource's own name, and that name
            # spelled on the line (an access expanded from a macro body is indirect)
            pat = re.compile(_direct_regex(res["key"]))
            for entry in res["use"]:
                f, line = entry["pos"]
                text = self.lines.get(f, [])
                if not (line - 1 < len(text) and pat.search(_code_only(text[line - 1]))):
                    entry["direct"] = False
            res["use"].sort(key=lambda e: e["pos"])
        return sorted(out.values(), key=lambda r: (r["decl"] or ("", 0), r["key"]))


_STRING_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'')


def _code_only(line: str) -> str:
    return _STRING_RE.sub('""', line)


def _direct_regex(key: str) -> str:
    """Regex for a source line that spells the key path (``a``, ``a.b``, ``a->b``, ``a[i].b``)."""
    parts = key.split(".")
    pat = r"(?<![\w.$])" + re.escape(parts[0]) + r"(?![\w$])"
    for part in parts[1:]:
        pat += r"(?:\s*(?:\[[^\]]*\]|\(|\)|\*))*\s*(?:\.|->)\s*" + re.escape(part) + r"(?![\w$])"
    return pat
