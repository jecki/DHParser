# Left-Recursion Handling in DHParser: The Seed-and-Grow Algorithm of `Forward`

> **Attribution.** The algorithm implemented by the `Forward` parser class
> (`DHParser/parse_combinators.py`) is an adaptation of the
> **squirrel-parser** algorithm invented by **Luke Hutchinson**
> (see <https://github.com/lukehutch/squirrelparser>). The test suite in
> `tests/squirrel_tests/` has been adapted from Hutchinson's SquirrelParser
> test suite (MIT licensed) and covers all of the left-recursion patterns
> from his paper and wiki. DHParser's implementation additionally follows the
> description of left-recursion in PEG parsers given by Guido van Rossum
> (<https://medium.com/@gvanrossum_83706/left-recursive-peg-grammars-65dab3c580e1>)
> and Packrat parsing (<https://tinlizzie.org/VPRIPapers/tr2007002_packrat.pdf>).
> All credit for the idea of *seed-and-grow* left recursion belongs to
> Hutchinson; DHParser's contribution is an integration of this algorithm into
> a memoizing PEG parser with context-sensitive grammar rules and error
> recovery.

---

## 1. The problem: why PEG parsers cannot handle left recursion

PEG (Parsing Expression Grammar) parsers use **ordered choice**
(`e1 / e2 / e3`: try alternatives in order, commit to the first match) and
**unbounded lookahead** (a match is final; if a later part of the input does
not match, the parser may backtrack and try *other alternatives of the same
rule*, but the alternatives are not revisited in the order they were tried).

Consider a simple expression grammar:

```
S <- S "+" T / T ;
T <- [0-9]+ ;
```

(`test_lr.py::LR1` in `tests/squirrel_tests`.) Parsing the input `1+2+3` with a
naive PEG parser proceeds as follows:

1. `S` is called at location 0. The first alternative is `S "+" T`, so
   `S` is called **recursively at the same location 0**.
2. This repeats ad infinitum: `S(0) → S(0) → S(0) → …`

The recursion consumes **no input**, so it never terminates and Python
eventually raises a `RecursionError`. The grammar is *left-recursive* because
a rule can be derived from a production whose **first symbol is the rule
itself** (direct left recursion: `S <- S "+" T`; indirect left recursion,
where the cycle goes through other rules; interwoven/interlocking cycles,
where several rules are mutually left-recursive, e.g. the `EXPR` grammar
with `E <- E "+" T`, `T <- T "*" F`, `F <- "(" E ")"`; and even *monotonic*
left recursion, where a cycle is "hidden" behind non-left-recursive
alternatives — see `test_monotonic.py`).

Classical compiler construction solves this by **grammar rewriting**: the rule
`S <- S "+" T / T` is transformed into the equivalent rule
`S <- T ("+" T)*`, which is not left-recursive. PEG parsers are attractive
precisely because they can work with *unrestricted* grammars, and rewriting
is a nuisance — especially for parser generators used interactively. DHParser
therefore implements Hutchinson's algorithm directly in the parser runtime.

## 2. The key insight: seed-and-grow

Hutchinson's observation is that left recursion fails only because the parser
tries to build a *complete* parse tree at a location that has not yet been
advanced past. The cure is a two-phase, **iterative** algorithm:

- **Grow phase (iteration):** call the left-recursive rule repeatedly at the
  same location, but whenever a call recurses back to the very same
  `(rule, location)` pair, do **not** recurse again. Instead return a trivial
  **sentinel result** ("SEED"). As the recursion unwinds, each returning call
  combines the SEED with the rest of its production (`"+" T`), so that each
  *iteration* of the cycle produces a **strictly longer** match than the
  previous one.
- **Seed handling:** the sentinel is never a real parse result. It exists only
  to break the cycle. If, after unwinding, the top-level call ends up returning
  a bare SEED, that alternative is simply a failure.

The result of the whole computation is the **longest match** found during the
grow phase — which is exactly what a PEG parser wants for a
`ZeroOrMore`-style left-recursive rule, and (as verified by the tree-shape
tests in `test_lr_figure.py`) it yields the expected **left-associative**
tree: for `S <- S "x" / "x"` and input `xxx`, the tree is
`A(A(A('x'), 'x'), 'x')` = `((x·x)·x)`, exactly as if the grammar had been
rewritten to `S <- 'x' ('x' S)?` (right-recursion) and re-associated.

Because each iteration strictly extends the match, the algorithm terminates:
the input has finite length, and a match that does not consume input cannot
grow forever.

## 3. The implementation: `Forward.__call__()` and `Parser.__call__()`

The algorithm is *not* contained in `Forward.__call__()` alone. It is a
cooperation between two layers:

### 3.1 `Forward` (`parse_combinators.py`, class `Forward`)

`Forward` is a `UnaryParser` that initially contains a placeholder and later
delegates to a real parser via `set()`:

```python
expression = Forward()
expression.set(term + ZeroOrMore(("+" | "-") + term))
```

`Forward.__call__()` overrides `Parser.__call__()` because `Forward` is not
an independent parser — it must never appear in the syntax tree. Its override
adds the seed-and-grow machinery. State that lives **per `Forward` object and
per input location**:

| Attribute | Role |
|---|---|
| `seed: Dict[int, List[ParsingResult]]` | Per location, the list of results found so far during the grow phase. The first entry is always the `SEED` sentinel `(SEED-node, 0)`. Effectively a list of "versions" of the match, indexed by iteration. |
| `versions: Dict[int, List[ParsingResult]]` | A snapshot of `seed[location]`, kept so that a later **backtrack** through this location can replay earlier (shorter) matches if the longest match turned out to be an "overspill". |
| `iteration: Dict[int, int]` | Current iteration number for each location; used to detect stale entries. |
| `farthest: int` | Farthest location reached during growing; needed for the overspill check. |
| `visited` (inherited from `Parser`) | The normal packrat memo table `(rule, location) → result`. |

The module-level constant

```python
SEED = (FrozenNode(':SEED', ''), 0)
```

is the sentinel: a result `(node, next_location)` pair whose node is a marker
node and whose next location is 0 — i.e. "no progress".

The core of `Forward.__call__()` (abridged):

```python
# 1. Plant the seed: the first recursive entry fails immediately.
self.seed[location] = [(SEED, 0)]

# 2. Grow phase: iterate while the match gets longer.
while grammar.ff_pos__ < grammar.document_length__:
    next_result = self.parser(location)          # one full pass over the sub-parser
    while next_result[1] > result[1]:            # did this pass match farther?
        result = next_result
        self.seed[location].append((result, iteration))
        iteration += 1
        next_result = self.parser(location)      # grow again

# 3. If the best result is a bare SEED, the whole match fails.
# 4. If there were more than one version, remember them for backtracking.
if versions and len(versions) > 1:
    self.versions[location] = versions
    if location > self.farthest: self.farthest = location
```

Crucially, `Forward` must **suspend memoization of itself** during the grow
phase (`grammar.suspend_memoization__ = id(self)` / `False`, and
`grammar.use_memo__ = -1`): the whole point is that each iteration recomputes
the same location. Ordinary memoization (`visited[location]` in
`Parser.__call__`) would return the first, shortest result forever and the
algorithm could never grow.

### 3.2 `Parser.__call__()` (`parse_base.py`)

Every parser call goes through the "parser guard" `Parser.__call__()`, which
provides:

1. **Rollback of variable-changing operations** (`grammar.rollback_to__`) when
   the parser backtracks to a location before a context-sensitive operation
   occurred — needed because the grow phase re-invokes sub-parsers at the same
   location with different context states.
2. **Memoization check**: `if location in visited and grammar.use_memo__:
   return visited[location]`. Note the `grammar.use_memo__` condition — this
   is the global switch the `Forward` grow phase flips to `-1` to defeat
   memoization *during growing*.
3. **Saving/restoring** `grammar.suspend_memoization__` around the actual
   `_parse_proxy()` call, so that a `Forward` can mark a region of the parse
   as "do not memoize" and nested parsers honor that marker.

So the division of labour is:

- `Parser.__call__()` provides memoization, backtracking bookkeeping and the
  `suspend_memoization__` protocol;
- `Forward.__call__()` uses that protocol to *suppress* memoization of the
  recursive cycle, plants the SEED, iterates the grow phase, and re-enables
  memoization afterwards.

### 3.3 How the cycle is actually broken

When the sub-parser of a `Forward` recurses (directly or indirectly) back into
the *same* `Forward` at the *same* location, one of two guards fires:

- **Seed check in `Forward.__call__`**: the code checks
  `sapling, iter = self.seed.get(location, ...)[-1]`; if a sapling exists for
  the current iteration, the call returns `(None, location)` (failure) if the
  sapling is a bare SEED, or the sapling otherwise — i.e. the recursion stops
  instead of descending further.
- **`cycle_reached` flag in `ForwardBase.__cycle_guard()`**: a simple boolean
  used for the same purpose in auxiliary contexts (e.g. `__repr__`).

The first pass through the rule therefore matches nothing on the left-recursive
path (SEED ⇒ failure), so `S <- S "+" T / T` falls through to the **base
case** `T`. Only as the results unwind does `S "+" T` become applicable, one
iteration per repetition of the loop. This is exactly the behaviour the
van Rossum article describes, and it is why the algorithm needs no grammar
rewriting.

## 4. Why it works — and why it works for *all* kinds of left recursion

### 4.1 Correctness

Each grow-phase iteration is a **fresh, complete parse attempt** of the
sub-parser at `location`, with memoization disabled. Therefore:

- The set of matches considered at each iteration is exactly the set a
  (rewritten, non-left-recursive) grammar would consider — no parse is skipped
  and none is invented.
- Iterations only continue while `next_result[1] > result[1]`, i.e. while the
  match endpoint strictly advances. Since the document is finite, the loop
  terminates. **Termination is guaranteed by monotonic progress**, which is
  the invariant that gives the algorithm its name in the test suite
  (`test_monotonic.py`): a left-recursive cycle can only be "productive" if
  each turn consumes at least one more input character.

### 4.2 Left-associativity for free

Because the SEED unwinds first and each outer iteration *wraps* the previous,
longer result on its left side, binary operators fold to the left. The tree
tests in `test_lr_figure.py` verify exactly this: for `A <- A "x" / "x"` and
`xxx`, the tree has `A`-depth 3 and is left-associative — the same tree the
user would expect from an operator-precedence or rewritten grammar.

### 4.3 Direct, indirect, interwoven and interlocking recursion

The algorithm operates at the level of *parser calls per location*, not at the
level of grammar rules. It does not need to know which rule is recursive:

- **Direct** recursion (`E <- E "+n" / "n"`) — the `Forward` for `E` is
  re-entered at the same location; the seed guard fires.
- **Indirect** recursion (`E <- F / "n"; F <- E "+n"`) — the cycle passes
  through other parsers, but each complete turn still returns to the same
  `Forward` object at the same location with a longer match; the grow loop
  iterates.
- **Interwoven / interlocking** recursion
  (`L <- P ".x" / "x"; P <- P "(n)" / L` — `test_monotonic.py::INTERWOVEN_LR`,
  `INTERLOCKING_LR`) — several `Forward` objects form a cycle. The
  `suspend_memoization__` marker is keyed on the `Forward` identity
  (`id(self)`), so nested recursive calls into *other* `Forward` objects are
  not confused with the current cycle, and the monotonic-progress loop still
  drives the whole cycle forward turn by turn.
- **Monotonic ("hidden") recursion** — cycles whose left-recursion is
  disguised behind alternatives (`test_monotonic.py`, "hidden" and
  "multi-step" cases). Since the check is purely "did the match get longer?",
  hidden cycles are treated identically to visible ones. The docstring of
  `Forward` states the algorithm "handles pretty much any kind of
  left-recursion, e.g. direct, indirect, interwoven, monotonic".

### 4.4 Packrat complexity is preserved

Outside of grow phases, memoization is fully active, so the overall parse
remains **linear-time in the input length** (packrat/O(n) parsing). The grow
phase re-parses a location only O(k) times, where k is the number of
repetitions of the loop (e.g. the length of a chain `1+2+…+n`), and only for
genuinely left-recursive rules. The linearity tests
(`notest_linearity.py`, SECTION 12) verify this for large inputs.

## 5. Special cases handled by the implementation

### 5.1 Overspill and version rollback

A greedy PEG parser picks the *longest* match. Sometimes a later alternative
of an enclosing rule needs a **shorter** match of the left-recursive rule
("overspill"). `Forward` stores all intermediate results in
`self.versions[location]`. When a subsequent call re-enters the location with
`grammar.use_memo__` unset, the versions are **rotated**
(`versions.pop(); versions.insert(0, last)`) so that the next call can return
the previously rejected (shorter) result instead. This is what makes
grammars like `test_lr.py::EXPR` (`(1+2)*3`, `((1+2))`) and the error-recovery
tests (`test_all_fixes_monotonic.py`, SECTION 11) work: after a parse error,
backtracking must be able to fall back to earlier, shorter versions of the
left-recursive match.

### 5.2 Zero-width recursion ("parsers that tread water")

Some grammars contain a cycle that consumes *no* input at all, e.g. the
`tread_mill` grammar (`test_tread_mill.py`):

```
S <- "'" N "'";
N <- "(" N ")" / ... ;
```

Here an unguarded grow loop would spin forever, because `next_result[1]` never
advances past `result[1]`. `Forward` handles this with the
`suspend_memoization__` bookkeeping and the explicit fallback

```python
result = next_result   # "make sure that a parser that treats the water
                       # matches nevertheless"
```

(cf. `tests/test_parse.py::TestInfiniLoopRecursion.test_parser_that_treads_the_water`),
so that even a rule that matches at its own location without progress can be
accepted once — not iterated.

### 5.3 Context-sensitive rules and rollback

Grow-phase iterations can re-run sub-parsers whose behaviour depends on
grammar context (captured variables). `Forward` snapshots the rollback stack
(`rb_stack_size = len(grammar.rollback__)`) and, after discarding the last
iteration's result, **rolls back** all variable-changing operations performed
by the discarded call — otherwise stale context would leak into later
iterations and corrupt the parse.

## 6. Worked example

Grammar (`tests/squirrel_tests/test_lr.py`):

```
S <- S "+" T / T ;
T <- [0-9]+ ;
```

Input: `1+2+3`, start rule `S`, all locations in the example start at 0 for
rule `S` (the recursion happens at the start location; T then advances).

| Pass | What happens on the pass over `S` at location 0 | Result |
|---|---|---|
| 1 | `S "+" T` recurses into `S(0)`; the seed guard sees the bare SEED and returns failure; the first alternative therefore fails, and `S` falls through to `T`, which matches `1` | `(T "1", 1)` |
| 2 | re-parse: the inner `S(0)` now returns the stored sapling `(T "1", 1)` instead of failing, so `S "+" T` matches `1+2` | `(S "1+2", 3)` |
| 3 | re-parse: the inner `S(0)` returns the grown sapling `(S "1+2", 3)`, so `S "+" T` matches `1+2+3` | `(S "1+2+3", 5)` |
| 4 | re-parse: the inner `S(0)` returns `(S "1+2+3", 5)`, but `"+" T` finds no more input; this pass does not exceed the previous match endpoint ⇒ the loop stops | — |

`result` is `(S "1+2+3", 5)`; `seed[0]` contains
`[(SEED,0), (S'1',1), (S'1+2',3), (S'1+2+3',5)]`, and since there is more than
one version, it is also stored in `versions[0]` for potential backtracking.

Note how the tree is built left-associatively: iteration 2 wraps the
result of iteration 1 (which wraps the result of iteration 0) with a new
`"+" T` **on the left** of the recursion — precisely the structure the
tree tests demand.

## 7. The squirrel-parser test suite

`tests/squirrel_tests/` (adapted from Luke Hutchinson's
[SquirrelParser](https://github.com/lukehutch/squirrelparser), MIT license)
is the reference test suite for this algorithm. The relevant sections:

| Test module | Content |
|---|---|
| `test_lr.py` (SECTION 9) | Basic left recursion: simple chains (`1+2+3`, 5- and 10-term chains), mixed precedence (`1+2*3`), parentheses (`(1+2)*3`, `((1+2))`), direct recursion `S <- S "x" / "y"` |
| `test_monotonic.py` (SECTION 10) | 50 tests for the monotonic-improvement invariant: direct, indirect, hidden, multi-step, interwoven and interlocking cycles, plus operator precedence and error recovery — the patterns from the Pegged wiki (<https://github.com/PhilippeSigaud/Pegged/wiki/Left-Recursion>) |
| `test_lr_figure.py` (SECTION 12) | Verifies **tree shape** (left-associativity, rule depth, operator counts) against the figures of Hutchinson's left-recursion-types paper (`LeftRecTypes.pdf`) |
| `test_tread_mill.py` | Zero-width ("water-treading") recursions |
| `test_stress.py` (SECTION 11) | Stress tests with long chains (termination and performance) |
| `test_all_fixes_monotonic.py` (SECTION 11) | Error-recovery fixes combined with the monotonic invariant, i.e. backtracking through `versions` |

The grammars in these tests are written in DHParser's EBNF flavor and parsed
with `create_parser()` (`test_utils.py`), which compiles each rule containing
left recursion into a `Forward` — the same mechanism shown in the
`Arithmetic` example of the `Forward` docstring.

## 8. Summary

- **Problem:** ordered-choice PEG parsers loop forever on left-recursive
  grammars because the cycle consumes no input.
- **Solution (Hutchinson's squirrel-parser / seed-and-grow):** the `Forward`
  parser iteratively re-invokes its sub-parser at the same location, plants a
  `SEED` sentinel to break the cycle on the first pass, and keeps every
  strictly longer intermediate result; the longest one wins.
- **Why it works:** growth is monotonic (each iteration strictly advances the
  match), so the loop terminates; memoization is suppressed during growing and
  restored afterwards, preserving packrat linearity; the algorithm works at
  the level of parser calls, so direct, indirect, interwoven, interlocking and
  hidden (monotonic) recursion are all handled uniformly; intermediate
  versions are kept for backtracking, so error recovery and overspill
  correction remain possible.
- **Credit:** algorithm and test suite by **Luke Hutchinson** (squirrelparser);
  DHParser adapts it into its memoizing, error-recovering PEG runtime.

## References

1. Luke Hutchinson, *SquirrelParser* — <https://github.com/lukehutch/squirrelparser>
   (and the accompanying `LeftRecTypes.pdf` paper referenced by
   `test_lr_figure.py`).
2. Guido van Rossum, *Left-Recursive PEG Grammars* —
   <https://medium.com/@gvanrossum_83706/left-recursive-peg-grammars-65dab3c580e1>
3. Bryan Ford, *Packrat Parsing: Simple, Powerful, Lazy, Linear Time* —
   <https://tinlizzie.org/VPRIPapers/tr2007002_packrat.pdf>
4. Pegged wiki, *Left-Recursion* —
   <https://github.com/PhilippeSigaud/Pegged/wiki/Left-Recursion>