# Cython Optimization Plan

Scope: `DHParser/nodetree.py`, all `parse_*.py` modules, and `DHParser/ebnf.py`.

Constraint: all modules must remain runnable as pure Python. Therefore only
**pure-Python Cython** techniques are proposed:

- `cython.*` annotation decorators (`@cython.locals`, `@cython.returns`,
  `@cython.ccall`, `@cython.cfunc`, `@cython.boundscheck(False)`, …) — these
  are no-ops when Cython is absent (the modules already import the
  `shadow_cython` fallback, so this works out of the box);
- C-style type declarations on local variables inside function bodies
  (`cdef int i`) — legal in pure Python mode since Cython 3;
- additions to the corresponding `.pxd` files (cimport declarations,
  `cdef` class field declarations, uncommenting/adding `cpdef` method
  declarations).

Note on the build setup: `DHParser/scripts/dhparser_cythonize.py` currently
cythonizes `nodetree.py`, `parse_base.py`, `parse_combinators.py`, `ebnf.py`
(and others), but **not** `parse_grammar.py` and `parse_error.py`, even though
both already carry cython annotations. See item 7.

Priority legend: ★★★ = hot path, high expected gain; ★★ = moderate;
★ = low effort / low gain.

---

## 1. `parse_base.py` — the parser guard (`Parser.__call__` and subclasses)

`Parser.__call__()` (line 366), `LeafParser.__call__()` (line 763) and
`NoMemoizationParser.__call__()` (line 816) are the single hottest code path
in the whole library: *every* node of *every* parse tree goes through them.
They are already annotated, but several gaps remain.

### 1.1 ★★ Turn the three `__call__` methods into `cpdef`

In `parse_base.pxd`, `cpdef __call__(self, location)` is commented out
(line 21). Enabling it lets all internal call sites (e.g. `Forward.__call__`
calling `self._parse_proxy`, the grammar loop calling `parser(location)`)
invoke the method via the C dispatch table instead of full Python attribute
lookup + call protocol. Since `Forward`, `SimpleForwardRecursive` and
`SimpleForwardIterative` override `__call__` (also `cpdef`), the virtual
dispatch keeps polymorphism intact.

```
# parse_base.pxd
cdef class Parser:
    ...
    cpdef __call__(self, int location)
```

Correspondingly, make the overrides in `parse_combinators.py` (lines 2820,
2937, 3112, 3249) and the `cpdef`-annotated definitions consistent.

### 1.2 ★★★ Type the `visited` memo dictionary via a typed `cdef` dict subclass

`self.visited` is declared as `cdef public object` in `parse_base.pxd` and is
a plain `dict` mapping `int -> (Optional[Node], int)` (the `ParsingResult`
tuple). Every memo hit/miss performs two boxed-Python dict operations plus
tuple construction.

Proposal: define a typed dict subclass in `parse_base.py` (pure-Python-safe,
since `BlackHoleDict(dict)` already exists at line 78) and declare it in the
pxd:

```python
# parse_base.py  (near BlackHoleDict, line 78)
class ParsingResultDict(dict):
    """Typed memoization dict: location -> (Optional[Node], int)."""
    pass
```

```
# parse_base.pxd
cdef class ParsingResultDict(dict):
    pass

cdef class Parser:
    ...
    cdef public ParsingResultDict visited   # was: cdef public object visited
```

With `cdef class ParsingResultDict(dict)` Cython can use its optimized dict
internals (`__Pyx_LookupDictItem`-style access) and, more importantly, the
`visited[location] = (node, next_location)` stores in the three `__call__`
methods become typed-key stores. This also lets `reset()` (line 292) and
`NoMemoizationParser.reset()` share one code path.

### 1.3 ★★ Annotate the return type of the `__call__` methods

Add `@cython.returns((object, cython.int))` to all three `__call__` methods
(already used for `Text._parse` at line 322 and `IgnoreCase._parse`). Cython
then avoids re-boxing the returned tuple on every call. Same treatment for
`Parser._parse` (line 440) is **not** possible (it raises `NotImplementedError`
and is overridden everywhere), but `LeafParser.__call__`,
`NoMemoizationParser.__call__`, `Parser._handle_parsing_error` (line 300,
already has locals) and `Parser._handle_recursion_error` (line 349) should get
`@cython.returns((object, cython.int))` resp. `@cython.returns(cython.object)`.

### 1.4 ★★ Localize `grammar` attribute accesses in the `__call__` methods

The guard methods repeatedly read `grammar.document__`,
`grammar.ff_pos__`, `grammar.use_memo__`, `grammar.suspend_memoization__`,
`grammar.last_rb__loc__` through the untyped `self._grammar` (declared
`cdef public object`). Two options, in order of preference:

1. **Declare `Grammar` in a pxd.** Add `parse_grammar.pxd` with
   `cdef class Grammar` and the hot fields
   (`cdef public str text__`, `cdef public StringView document__`,
   `cdef public int document_length__`, `cdef public int ff_pos__`,
   `cdef public Parser ff_parser__`, `cdef public int use_memo__`,
   `cdef public object suspend_memoization__`, `cdef public int last_rb__loc__`,
   `cdef public object rollback__`, `cdef public bint history_tracking__`, …),
   then `cimport` it in `parse_base.pxd`/`parse_combinators.pxd` and declare
   `cdef public Grammar _grammar`. This converts every `grammar.xxx__` access
   in the hot path into a direct C-struct member read. (The pxd comment in
   `nodetree.pxd` about `RootNode.__deepcopy__` accessing `__dict__` does not
   apply to `Grammar` — verify that `Grammar` never gets `__dict__` writes
   from outside its class before doing this.)
2. If that is too risky, at least hoist the frequently used fields into
   annotated locals inside the three `__call__` methods, e.g.
   `use_memo = grammar.use_memo__  # cython annotation via local var`.

### 1.5 ★ `_handle_parsing_error`: type the `reentry_point` call chain

`_handle_parsing_error` already annotates locals; additionally declare
`@cython.returns((object, cython.int))` and type `rules`, `rest`, `skip_node`
as locals. Low priority (error path only).

---

## 2. `parse_combinators.py` — leaf parsers and combinators

### 2.1 ★★★ `Text._parse` / `IgnoreCase._parse` (lines 324, 365): typed comparison

These are the fastest leaf parsers but still do
`self._grammar.text__[location:location_] == self_text`, i.e. build a Python
string slice per call. With `Grammar.text__` typed as `str` (item 1.4) and
`self.text` already `cdef public str` in the pxd, annotate:

```python
@cython.locals(location_=cython.int, end=cython.int)
@cython.returns((object, cython.int))
def _parse(self, location: cython.int) -> ParsingResult:
    cdef str text = self._grammar.text__   # pure-Python-mode cdef decl
    ...
```

The slice comparison `text[location:location_] == self.text` then runs on
typed strings. Even better (optional, still pure-Python-mode): use
`StringView` slicing (already a `cdef class` in `stringview.pxd` with
`c_string`-friendly helpers) if `text__` becomes a `StringView` slice — but
keep the `str` variant as the fallback for pure-Python runs.

### 2.2 ★★★ `RegExp._parse` (line 431) and `Whitespace._parse` (line 571)

- Add `@cython.returns((object, cython.int))` and locals for `end`,
  `capture`.
- The `self.regexp.match(self._grammar.text__, location)` call passes a
  Python `str`; with `Grammar.text__` typed `str` (1.4) Cython can avoid the
  boxing.
- `Whitespace._parse` duplicates `RegExp._parse` deliberately (documented in
  the docstring); keep the duplication but annotate both identically so the
  duplication stays a pure performance feature.

### 2.3 ★★ `Series._quick_parse` / `Series._parse` (lines 2074, 2087)

`_quick_parse` is already the "fast path" for fully-mandatory series.
Improvements:

- Annotate `@cython.returns((object, cython.int))`.
- Replace the `results = []` list + `results.append` with a preallocated
  pattern or at least annotate `results` as a local list (`# type:` comments
  are already there); the tuple conversion in `_return_values` is the
  expensive part — consider building the tuple directly with
  `tuple(...)` over a generator-free loop only when `N > 1`.
- The loop `for pos, parser in enumerate(self.parsers)` unpacks a tuple of
  `Parser` objects on each iteration; since `self.parsers` is
  `cdef public object` (tuple), no change is possible without a typed
  container — see 2.6.

### 2.4 ★★ `ZeroOrMore._parse` (1447), `OneOrMore._parse` (1501), `Counted._parse` (1588)

All three build `results` by repeated tuple concatenation
(`results += (node,)`), which is O(n²) in the number of repetitions — the
single biggest algorithmic wart in the hot loop of repetition parsers.
Pure-annotation-compatible fix: accumulate into a local `list` (declared with
`# type: List[Node]`) and convert with `tuple(results)` once before
`self._return_values(...)`. This is a Python-semantics-neutral change (the
`_return_values` methods accept any `Sequence`), fully runnable without
Cython, and a large win for long `{ ... }` repetitions. Add
`@cython.locals(...)`/`@cython.returns(...)` on all three.

### 2.5 ★★ `Alternative._parse` (1739) and `Interleave._parse` (2206)

- `Alternative._parse`: annotate returns; the `for parser in self.parsers`
  loop is fine, but note that `_return_value(node)` is a Python method
  attribute lookup per match — hoist it:
  `rv = self._return_value` before the loop (same trick as in 2.3/2.4 for
  `_return_values`).
- `Interleave._parse`: annotate returns; `counter = [0] * len(self.parsers)`
  and `consumed = set()` are per-call allocations; typing `consumed` as
  `set` with `# type:` is already present — additionally hoist
  `parsers = self.parsers` into a local.

### 2.6 ★★ Typed parser container: `cdef public tuple parsers`

`NaryParser.parsers` is `cdef public object` in `parse_combinators.pxd`
(line 33). Changing the declaration to `cdef public tuple parsers` lets Cython
store the tuple in a typed C variable and skip boxing on iteration
(`for parser in self.parsers` over a typed tuple is significantly faster than
over a generic object). `NaryParser.__init__` already assigns
`self.parsers = parsers` (a tuple), and `Interleave`/`ErrorCatchingNary`
keep tuples. Risk check: `Series.__init__` passes `*parsers`, and
`LateBindingUnary`/`Forward` store single parsers in `parser` (already typed
`object` — fine). Pure-Python unaffected (annotation only).

### 2.7 ★★★ `Forward.__call__` (line 2937): the left-recursion hot loop

This is the seed-and-grow loop and runs once per left-recursive rule per
location. Concrete suggestions:

- Type the seed/versions/iteration dicts. They are `dict[int, list]`;
  annotate via typed locals:
  ```python
  seed = self.seed          # Dict[int, List[ParsingResult]]
  ```
  and add `@cython.locals(...)` for `sapling`, `iter_`, `versions`, `last`,
  `result` (already `ParsingResult`), `next_result`, `tracing_data`.
- The inner loop condition `grammar.ff_pos__ < grammar.document_length__`
  reads two untyped attributes per iteration; with 1.4 (typed `Grammar`)
  these become C reads. Otherwise hoist
  `doclen = grammar.document_length__` — careful: `ff_pos__` changes inside
  the loop, so only hoist `document_length__`.
- `self.seed[location].append((result, iteration))` per iteration: with the
  `ParsingResult` tuple typed this is cheap; keep as is.
- `any(loc >= location and len(saps) > 1 for loc, saps in self.seed.items())`
  (the overspill re-trigger) is a generator per backtrack; hoist into an
  explicit loop with annotated int locals.

### 2.8 ★ `Synonym._parse` (2771), `Option._parse` (1390), `Lookahead._parse`
(2315), `Lookbehind._parse` (2381), `Capture._parse` (2511), `Retrieve._parse`
(2651), `Pop._parse` (2730): all are one-liner delegations; add
`@cython.returns((object, cython.int))` and `@cython.locals(location_=cython.int)`
where a `location_` local exists but is not yet annotated (several already
are). Cheap, uniform win.

### 2.9 ★ `ForwardBase.__cycle_guard` and tracer fields

`tracer_memo`/`tracer_init`/`tracer_loop`/`tracer_done` are `cdef public
object` callables; each history-tracking step does a Python call. This is
only active with `history_tracking__` — leave as is, but consider declaring
them `cdef public object` (already) and hoisting into locals inside
`Forward.__call__` before the loops (`tm = self.tracer_memo` etc.).

### 2.10 ★ Stale `.pxd` entries

`parse_combinators.pxd` declares `cdef class SimpleForward(ForwardBase)`
(line 142), but the module defines `SimpleForwardRecursive` and
`SimpleForwardIterative`. `SimpleForward` does not exist, so the declaration
is dead (and would fail to compile if the pxd were used strictly). Rename the
declaration to `SimpleForwardRecursive` and add `SimpleForwardIterative`
(already present at line 145) — or delete the stale line. Also
`TextAlternative` (pxd line 82) has no counterpart in the module; either the
class was removed or the declaration is aspirational — clean up.

---

## 3. `nodetree.py`

`Node` is `cdef class` in `nodetree.pxd` with typed fields (`_pos: int`,
`_children: tuple`, `name: str`, `_result: object`, `_attributes: object`) —
good. The remaining opportunities are in the traversal/selection machinery
and a few annotation gaps.

### 3.1 ★★ `Node.content` / `Node.strlen` / `Node._leaf_data` (lines 655, 936, 745)

`strlen()` is called constantly (e.g. `h.node.strlen() == len(document__)`
in `Grammar.__call__`, `tail_pos`, `with_pos`). It recurses through
`self._children` (typed tuple — good) and calls `len(self._result)`.
Since `_result` is `object` (str/tuple union), annotate:

```python
@cython.returns(cython.int)
def strlen(self) -> int:
```

and in `with_pos` (line 833, `@cython.locals`-ready) type the running `pos`
variable. `_leaf_data` returns `List[str]`; annotate
`@cython.returns(cython.list)` and hoist `children = self._children`.

### 3.2 ★★ `select_if` / `select_path_if` generators (lines 1225, 1400)

These define inner recursive generator functions with `nonlocal` variables.
Generators cannot be `cpdef`-optimized easily, but the inner recursion can
take annotated parameters:

```python
def select_if_recursive(nd: Node) -> Iterator[Node]:
    cdef tuple children = nd._children   # pure-Python-mode cdef on local
    ...
```

Since `Node._children` is already a typed tuple in the pxd, iterating it
without re-boxing is the main win. Also annotate the outer generators with
`@cython.returns(cython.object)` (generators) — optional.

### 3.3 ★★ `create_match_function` (line 289) and `create_path_match_function`
(line 342)

Every `select()`/`pick()`/`index()` call rebuilds a lambda per call. The
functions themselves are not hot per-node, but they are called per selection
operation. Add `@cython.returns(cython.object)` (they return callables) and
type the local `annotations` dict access. Low priority, but free.

### 3.4 ★ `Node.equals`, `has_equal_attr`, `anonymous` (lines 676, 700, 967)

`equals` is `cpdef`-declared (commented out at nodetree.pxd line 12 —
enable it: `cpdef bint equals(self, Node other, bint ignore_attr_order)`).
`anonymous` is a property doing `tn[0] == ':'`; annotate
`@cython.returns(cython.bint)` and hoist `tn = self.name` (already `str`).
These are used in match functions during selection.

### 3.5 ★ `RootNode` — deliberately not `cdef` (documented)

The pxd comment (nodetree.pxd lines 47–49) explains why `RootNode` cannot be
cythonized (`__dict__` access in `__deepcopy__`). Keep it that way. Only
annotation-level improvements are possible there, e.g. `@cython.locals` on
the error-scanning loops in `Grammar.__call__` (item 4.2).

### 3.6 ★ `FrozenNode.with_pos` (line 2801)

Already annotated (`pos: cython.int`). Fine.

---

## 4. `parse_grammar.py`

### 4.1 ★★ Add a `parse_grammar.pxd` (see item 1.4)

This is the enabling step for most of the hot-path wins above:
`cdef class Grammar` with typed hot fields. Also add `cpdef` declarations for
`Grammar.__call__`-adjacent helpers if desired. Note the module is **not** in
`cythonize_modules` (see item 7) — adding the pxd is still worthwhile for the
future and for the pure-Python annotations to have an effect once it is
cythonized.

### 4.2 ★★ `Grammar.__call__` (line 882): annotate the parse loop

The main loop (line 1026, `while location < L and len(stitches) <
max_parser_dropouts`) already has `L` as a local; add:

- `@cython.locals(location=cython.int, L=cython.int, i=cython.int, k=cython.int)`
  for the outer function (the nested `tail_pos` already has
  `@cython.returns(cython.int)`);
- `max_parser_dropouts = self.max_parser_dropouts__` is already hoisted —
  good;
- type `stitches` as `# type: List[Node]` (present) and hoist
  `variables__ = self.variables__` before the `for k in self.variables__`
  deletions (currently iterates the dict while deleting keys — a latent
  bug, not a performance issue, but worth noting).

### 4.3 ★★ `cancel_proxy` (line 191)

Already `location: cython.int` with a return annotation. Add
`@cython.returns((object, cython.int))`. It is installed as the parse proxy
on every grammar run, so it is on the hot path.

### 4.4 ★ `is_disposable` (line 208), `reset_parser` (line 204)

`reset_parser` is used in `parser.apply(reset_parser)` traversals; annotate
`@cython.returns(cython.object)`. Trivial.

---

## 5. `parse_error.py`

### 5.1 ★★ `reentry_point` (line 150) and its nested functions

The nested search functions (`next_comment`, `str_search`, `rx_search`,
`entry_point`) already have `@cython.locals` annotations. Improvements:

- Add `@cython.returns((object, cython.int))` to `reentry_point` itself
  (it returns `Tuple[int, Node]`).
- `entry_point` already has `@cython.returns(cython.int)`; the
  `while a < b <= k + length` loop can take `cdef`-typed locals for `a`,
  `b`, `k`, `length` (pure-Python-mode declarations).
- `str_search`/`rx_search` return tuples; annotate
  `@cython.returns(cython.object)`.

### 5.2 ★ `ParserError` class

Not `cdef class` (exception classes cannot be `cdef` in the usual way for
pure-Python compat). Leave as is.

### 5.3 ★ Cythonize this module

`parse_error.py` is not in `cythonize_modules`; add it (see item 7) so the
existing annotations actually take effect.

---

## 6. `ebnf.py`

`ebnf.py` is a compile-time module (grammar → parser tree), not a parse-time
hot path, so gains are smaller. Still:

### 6.1 ★★ `EBNFCompiler.optimize_definitions_order` (line 1986)

Already has a big `@cython.locals` decorator. Add `cdef`-typed locals for
the list-swap loop (`definitions[top], definitions[i] = ...` on a typed
`List[Tuple[str, str]]`) and `@cython.returns(cython.void)` if the module is
cythonized (pure-Python runs ignore it).

### 6.2 ★★ `EBNFTokenizer` / `parse_word` (lines 319, 1277) and the generated
tokenizer templates

`parse_word` (line 1277) is a per-token function; annotate its locals
(`@cython.locals`) and return type. The generated tokenizer code templates
(lines 1261 ff.) are strings — no change possible there.

### 6.3 ★ `EBNFDirectives` (pxd already typed)

`ebnf.pxd` already declares all `EBNFDirectives` fields with types. Verify
the `.py` assignments match the declared types (e.g. `self.reduction` is
`int` in the pxd — check `reset()` at line 1705 assigns an int, not a
string/enum). A mismatch would silently disable the typed-field optimization.

### 6.4 ★ Commented-out `EBNFCompiler` pxd block (ebnf.pxd lines 26–43)

The commented `cdef class EBNFCompiler` block is aspirational. If the
`__dict__`-access problem that blocks `RootNode` does not apply here, this
could be revived later; not proposed for now (out of pure-annotation scope).

---

## 7. Build configuration (outside the annotation scope, noted for completeness)

- `DHParser/scripts/dhparser_cythonize.py` cythonizes
  `nodetree.py`, `parse_base.py`, `parse_combinators.py`, `ebnf.py`, … but
  **not** `parse_grammar.py` and `parse_error.py`, although both contain
  cython annotations (`cancel_proxy`, `reentry_point`, …). Adding both modules
  to `cythonize_modules` (plus the new `parse_grammar.pxd` from item 4.1)
  unlocks items 1.4 and 5.1.
- Consider `compiler_directives` tweaks in the cythonize call:
  `boundscheck=False`, `wraparound=False` for the hot modules (pure-Python
  runs are unaffected; only the compiled variant changes semantics for
  out-of-bounds indexing — audit `document__[location:...]` slicing first,
  which is safe in Python semantics anyway).

---

## 8. Suggested order of implementation (by impact/effort ratio)

1. **2.4** — tuple-concatenation → list accumulation in
   `ZeroOrMore`/`OneOrMore`/`Counted` (pure-Python change, big algorithmic win).
2. **2.7** — annotate `Forward.__call__` locals (hot loop, annotation-only).
3. **2.1/2.2** — typed leaf-parser comparisons (`Text`, `IgnoreCase`,
   `RegExp`, `Whitespace`) + return annotations.
4. **1.1/1.2/1.3** — `cpdef __call__`, typed memo dict, return annotations in
   `parse_base` (requires pxd edits).
5. **4.1 + 1.4** — `parse_grammar.pxd` with typed `Grammar`, then
   `cdef public Grammar _grammar` in the parser pxds (biggest structural win;
   do after 1–4 are verified).
6. **2.6** — `cdef public tuple parsers` in `NaryParser`.
7. **3.1–3.4** — nodetree traversal annotations (`strlen`, `equals`,
   `select_if` inner recursion).
8. **5.1, 4.2, 6.1–6.3** — the remaining moderate items.
9. **2.10** — clean up stale pxd declarations (`SimpleForward`,
   `TextAlternative`).

Each step must be validated by the full test suite run **both** as pure
Python (`python -m pytest tests/`) and with the compiled extension
(`dhparser_cythonize`), since the annotations must not change pure-Python
semantics.