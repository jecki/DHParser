# Left Recursion in DHParser

This document explains how DHParser's parsing-expression-grammar (PEG) parsers
handle left-recursive grammars, and why the method works. It is addressed to
readers who want to understand or modify the code.

The algorithm is spread over two methods that must be read together:

- `Forward.__call__()` in `DHParser/parse_combinators.py` detects recursion and
  grows the match.
- `Parser.__call__()` in `DHParser/parse_base.py` decides which results may be
  memoized while a match is still growing.

## Credits

The algorithm is an adaptation of the **squirrel parser** invented by
**Luke A. D. Hutchison**:

> Luke A. D. Hutchison: *The Squirrel Parser: A Linear-Time PEG Packrat Parser
> Capable of Left Recursion and Optimal Error Recovery*, 2026,
> [arXiv:2601.05012](https://arxiv.org/abs/2601.05012).
> Source code: <https://github.com/lukehutch/squirrelparser>

The central ideas are taken from this work: detect a cycle per rule and input
position, let the innermost recursive call fail, grow the match from the bottom
up, and keep results from earlier growth steps from being reused in later ones.
The tests in `tests/squirrel_tests` are adapted from Hutchison's test suite (MIT
License), and most grammars below come from there or from the paper.

DHParser's implementation differs from the original in several respects, see
[section 7](#7-differences-from-the-original-squirrel-parser). Any shortcomings
described under [Known limitations](#known-limitations) are DHParser's, not Hutchison's.

The "seed and grow" technique as such is older. See Warth, Douglass and
Millstein, [*Packrat Parsers Can Support Left
Recursion*](https://tinlizzie.org/VPRIPapers/tr2007002_packrat.pdf) (2008), and
Guido van Rossum's article on [left-recursive PEG
grammars](https://medium.com/@gvanrossum_83706/left-recursive-peg-grammars-65dab3c580e1),
which DHParser's earlier algorithms followed.

## 1. The problem

A recursive-descent parser turns each grammar rule into a function. A rule is
*left-recursive* if it can call itself again before any input has been consumed:

    A = A 'x' | 'x'

To parse `A` at position 0, the parser must first parse `A` at position 0, and
so on forever. The recursion can take several forms:

| Kind            | Example                                       | Why it is harder                                  |
|-----------------|-----------------------------------------------|---------------------------------------------------|
| direct          | `A = A 'x' \| 'x'`                            |                                                   |
| indirect        | `A = B \| 'x'`<br>`B = A 'y' \| A 'x'`        | the cycle runs through other rules                |
| input-dependent | `A = B \| 'z'`<br>`B = 'x' A \| A 'y'`        | whether `A` recurses on the left depends on the text |
| hidden          | `E = [F] E '+n' \| 'n'`<br>`F = 'f'`          | the item before the recursive call may be empty   |
| interwoven      | `L = P '.x' \| 'x'`<br>`P = P '(n)' \| L`     | several cycles share the same position            |

Memoization makes matters worse. A packrat parser assumes that a parser always
returns the same result at the same position. While a left-recursive match is
growing, this is not true: `A` at position 0 first yields `x`, then `xx`, then
`xxx`.

A solution therefore has to do three things:

1. **break the infinite recursion**,
2. **find the right number of recursions**, and
3. **keep the memo tables free of preliminary results**.

## 2. The basic idea: plant a seed and let it grow

Start by pretending that the recursive call fails. Then only a non-recursive
alternative can match. Its result is the first *seed*. Now parse the rule again
at the same position, but answer the recursive call with the seed. If the match
becomes longer, it is the new seed. Stop as soon as the match no longer grows.

For `A = A 'x' | 'x'` and the text `xxx`:

| Iteration | recursive call `A` yields | body of `A` yields | consequence        |
|-----------|---------------------------|--------------------|--------------------|
| 0         | fail                      | `x`                | seed is `x`        |
| 1         | `x`                       | `xx`               | grown, new seed    |
| 2         | `xx`                      | `xxx`              | grown, new seed    |
| 3         | `xxx`                     | `x`                | shorter: stop      |

The result is `xxx`. In iteration 3 the first alternative fails, because no
further `x` follows, and the second one matches a single `x`. This shorter result
is discarded.

Each seed becomes the *first child* of the next match, so the tree is
left-associative, as the grammar suggests:

    (A (A (A "x") (:Text "x")) (:Text "x"))

## 3. The data involved

`Forward` keeps the following data, all indexed by the location in the document:

| Field       | Meaning                                                                                      |
|-------------|----------------------------------------------------------------------------------------------|
| `seed`      | list of `(result, iteration)` pairs; the first is always `(SEED, 0)`, which means "fail"     |
| `iteration` | number of the current growth step, or -1 when the call at this location has finished         |
| `visited`   | memoized final results (inherited from `Parser`)                                             |
| `versions`  | the seeds left over from a finished growth process, i.e. shorter matches (see section 6)     |
| `farthest`  | the farthest location for which this parser has recorded `versions` (a single number)        |

The `Grammar` object holds state shared by all parsers:

| Field                   | Meaning                                                                                 |
|-------------------------|-----------------------------------------------------------------------------------------|
| `suspend_memoization__` | `False`: results may be memoized. Otherwise the `id` of the `Forward` parser whose seed was used, or `True` if a context-sensitive parser is responsible |
| `use_memo__`            | `0`: disregard memoized results (see section 6). Any other value: normal operation      |
| `ff_pos__`              | "farthest fail", the farthest location at which a parser has failed                     |

A result is a pair `(node, next_location)`. A failed match is `(None, location)`.

### Why it suffices to handle recursion in `Forward`

DHParser grammars are Python classes, in which a parser can only refer to
parsers defined before it. If rules refer to each other in a circle, at least
one of them must be declared in advance with `Forward()`. Hence **every cycle
passes through at least one `Forward` parser**, and it is enough to detect
recursion there. For Figure (b) of the paper, `A = B | 'x'`, `B = A 'y' | A 'x'`,
the generated parser contains only one, for `A`.

## 4. `Forward.__call__`: detecting and growing

Leaving out tracing, the rollback of captured variables, and the
version-handling of section 6, the method amounts to this:

```python
def __call__(self, location):
    # (1) The final result is already known
    if location in self.visited:
        return self.visited[location]

    # (2) Recursion: this parser is already running at this location
    if seed_of_current_iteration_exists:
        grammar.suspend_memoization__ = id(self)   # "my preliminary result was used"
        return latest_seed                         # the first seed means: fail

    # (3) First call at this location: plant the failing seed
    save = grammar.suspend_memoization__
    grammar.suspend_memoization__ = False
    self.seed[location] = [(SEED, 0)]
    self.iteration[location] = 0
    result = (None, location)
    next_result = self.parser(location)

    # (4) Grow as long as the match becomes longer
    while next_result[1] > result[1]:
        result = next_result
        grammar.suspend_memoization__ = False
        self.iteration[location] += 1
        self.seed[location].append((result, self.iteration[location]))
        next_result = self.parser(location)

    # (5) Memoize, unless the result depends on another parser's seed
    if grammar.suspend_memoization__ in (id(self), True, False):
        grammar.suspend_memoization__ = save
    if not grammar.suspend_memoization__:
        self.visited[location] = result
    self.iteration[location] = -1
    return result
```

Some details deserve attention:

- **Cycle detection (2).** A seed is only used if its number equals
  `self.iteration[location]`. When a call has finished, `iteration` is set to -1.
  Leftover seeds are then ignored, and a later call starts afresh.
- **Every recursive call in one iteration gets the same seed.** In
  `A = A 'x' | A 'y' | B`, both references to `A` see the same match.
- **Non-recursive use.** Not every `Forward` parser is left-recursive. In that
  case no seed is requested, and the second pass merely repeats the first result
  and ends the loop. This costs little, since the sub-parsers have memoized
  their results.
- **Empty matches.** If the body matches without consuming anything, the match
  does not "grow", yet it is not a failure. The full code accepts the empty match
  explicitly. An example is `loop = { '(' loop ')' }` with the text `()`, where the
  inner `loop` is empty (see `test_tread_mill.py`).
- **Early exit.** Growing also stops once some parser has failed at the end of
  the document (`ff_pos__ >= document_length__`). This saves a pass, but it is a
  heuristic (see section 8).
- **Captured variables.** The last pass is discarded. Changes that `Capture` or
  `Pop` parsers made during this pass are therefore rolled back.
- **No regress.** If a longer result is already memoized for this location, the
  longer one is returned.

## 5. `Parser.__call__`: keeping the memo tables clean

Between a `Forward` parser and its recursive call lie ordinary parsers, such as
sequences and alternatives. In the example of section 2, the sequence `A 'x'`
matches `xx` in iteration 1. Were this memoized, iteration 2 would get `xx`
again and the growth would come to a halt.

This is why the method in `parse_base.py` belongs to the algorithm. Its essential
part is:

```python
save_suspend_memoization = grammar.suspend_memoization__
grammar.suspend_memoization__ = False

node, next_location = self._parse_proxy(location)      # the actual parsing

if not grammar.suspend_memoization__:
    visited[location] = (node, next_location)
    grammar.suspend_memoization__ = save_suspend_memoization
```

The flag works like a stain:

- Before parsing, each parser clears the flag, because nothing is known yet about
  its own result.
- When a `Forward` parser hands out a seed, it sets the flag.
- On the way back up the call stack, each parser that finds the flag set does not
  memoize its result, *and leaves the flag set* for its caller.
- A parser that finds the flag cleared did not use a seed. Its result is final. It
  is memoized, and the caller's previous flag is restored.

The stain ends at the `Forward` parser whose seed caused it. Once that parser has
finished growing, its result is no longer preliminary. That is why the flag
carries the `id` of the responsible parser and not just `True`: a `Forward` parser
may only remove its *own* stain.

The effect is selective. In `E = E '+' T | T`, all results for `T` are
memoized normally and reused in each pass. Only results that contain a
preliminary `E` are computed again.

### Interwoven recursion

The `id` matters where cycles share a position. Consider Figure (f) of the paper:

    L = P '.x' | 'x'
    P = P '(n)' | L

For the text `x(n).x`, starting with `L`, the following happens at position 0:

| `L` iteration | seed of `L` | growth of `P` within this iteration   | `L` yields |
|---------------|-------------|---------------------------------------|------------|
| 0             | fail        | fail                                  | `x`        |
| 1             | `x`         | `x`, then `x(n)`                      | `x(n).x`   |
| 2             | `x(n).x`    | `x(n).x`                              | `x`: stop  |

In each case the final pass of `P` ends by consulting `L`, so the flag carries the
`id` of `L`. `P` recognizes that the stain is not its own and does not memoize its
result. In the next iteration of `L`, `P` therefore *grows again from scratch*, now
based on the longer `L`. If `P` had been memoized as "fail" in iteration 0, `L`
would never have got beyond `x`. The older algorithms (`SimpleForwardRecursive`,
`SimpleForwardIterative`) are documented as failing on interwoven recursion.

The resulting tree is:

    (L (P (P (L "x")) (:Text "(n)")) (:Text ".x"))

## 6. Backtracking to shorter matches

Growing is greedy: it returns the *longest* match. Sometimes this is too long.
Take the hidden left recursion from `test_monotonic.py`

    E = [F] E '+n' | 'n'
    F = 'f'

and the text `fn+n`. After `f`, the inner `E` at position 1 grows to `n+n`. Then
nothing is left for the `'+n'` of the outer `E`. The text could be matched if the
inner `E` were content with `n`.

Strict PEG semantics does not allow this, since PEGs never reconsider a successful
match. DHParser goes a step further and gives a shorter version a chance:

1. When a parser has finished growing, the shorter seeds are kept in `versions`.
   For `E` at position 1 this is `[SEED, n]`. The longest match, `n+n`, is in
   `visited`.
2. If a `Forward` parser fails, and the same parser has recorded versions at a
   later location, it sets `use_memo__ = 0` and parses its body once more.
3. While `use_memo__` is 0, `Parser.__call__` disregards memoized results, so the
   body is really evaluated anew. A `Forward` parser with recorded versions
   returns the next shorter one and moves it to the front of the list.
4. When the list is used up, that is, when `SEED` comes up, `use_memo__` is set to
   a value other than 0, which ends the version mode.
5. Any `Forward` parser that starts a new growth process sets `use_memo__` to -1
   and restores the old value at the end. The version mode is thus limited to the
   parsers that are retried.

In the example, the second attempt receives `n` for the inner `E`, and the outer
`E` matches the whole text:

    (E (F "f") (E "n") (:Text "+n"))

## 7. Differences from the original squirrel parser

| Aspect               | Squirrel parser (Fig. 1 of the paper)                 | DHParser                                                        |
|----------------------|-------------------------------------------------------|-----------------------------------------------------------------|
| Where cycles are detected | in the memo entry of every rule                  | only in `Forward` parsers                                       |
| Cycle marker         | flags in the memo entry (`inRecPath`, `inLeftRecCycle`) | `seed` and `iteration`                                        |
| What is memoized     | rules only                                            | the results of nearly all parsers, including anonymous ones     |
| Outdated results     | are stored with a version number, one counter per position; an outdated entry is recomputed | are not stored in the first place (`suspend_memoization__`) |
| Regrowth of inner cycles | starts from the previous match                    | starts from scratch                                             |
| Shorter matches      | are not considered                                    | one is tried if parsing fails (section 6)                       |
| Error recovery       | integral part of the algorithm                        | independent mechanism, not covered here                         |

The most important difference is how outdated results are kept out. Hutchison
*invalidates* them after the fact: every growth step increments a counter for the
position, and entries with an older number no longer count. DHParser *prevents*
them from being stored. Both serve the same purpose: no growth step may see a
result that rests on an earlier seed.

## 8. Why it works

**There is no infinite left recursion.** Every cycle contains a `Forward` parser
(section 3). If it is called a second time at the same location, it returns a seed
and does not descend any further.

**Growth comes to an end.** The loop only continues if the match has become
longer. A match cannot extend beyond the end of the document. With *n* characters
there are therefore at most *n* successful growth steps per call.

**The number of recursions is right.** How often a rule has to recurse depends on
the text and cannot be known beforehand. Working from the bottom up avoids the
question: iteration *k* yields the match with at most *k* nested recursions. When
another level no longer makes the match longer, the process stops.

**Stopping at the first match that is not longer defines the semantics.** It is
not claimed that no longer match could exist for some higher number of recursions.
An example is `test_indirect_left_recursion4_expansion_sematnics` in
`tests/test_parse.py`:

    A = (B !'y') | 'x'
    B = A 'x'

With the text `xxxy`, `A` grows to `x` and then `xx`. The next candidate, `xxx`,
is ruled out by the negative lookahead. `A` falls back to the alternative `'x'`,
which is shorter, and the result is `xx`.

**Memoized results are final.** A result can only be preliminary if a seed went
into it. Handing out a seed sets the flag, and the flag remains set on the whole
way back to the parser that owns the seed. All results in between are not
memoized. Conversely, whatever is memoized did not depend on a seed, or only on
one whose growth is complete. This argument presupposes that the flag records
*every* seed involved. This is not always the case, as described below.

**Associativity follows from the grammar.** `E = E '+' N | N` yields a
left-associative tree, because the seed always becomes the leftmost child.
`E = N '+' E | N` is not left-recursive and yields a right-associative one. With
the ambiguous rule `E = E '+' E | N`, the right-hand `E` starts at a new position
and grows there as far as it can before the left-hand one gets another turn. The
tree is therefore right-associative. This agrees with the paper (Figure i).

### Run time

For typical left-recursive grammars the effort grows linearly with the length of
the text. This is the number of times the body of a `Forward` parser was evaluated:

| Grammar                                          | 20 | 40  | 80   | 160 characters (approx.) |
|--------------------------------------------------|----|-----|------|--------------------------|
| `A = A 'x' \| 'x'`                               | 21 | 41  | 81   | 161   |
| `E = E '+' T \| T`, `T = T '*' F \| F`, ...      | 20 | 40  | 80   | 160   |
| `L = P '.x' \| 'x'`, `P = P '(n)' \| L`          | 21 | 37  | 69   | 133   |
| `S = &E 'x' S \| 'x'`, `E = E 'x' \| 'x'`        | 250| 900 | 3400 | 12953 |

The last grammar shows that this is not guaranteed. `E` grows to the end of the
text at every single position, which results in quadratic effort. A transcription
of the pseudocode in Fig. 1 of the paper showed the same quadratic growth for this
grammar.

### Known limitations

The adapted squirrel tests pass. A comparison with a transcription of the paper's
pseudocode on randomly generated, mostly pathological grammars showed agreement
in the great majority of cases, but also some deviations. The following
limitations were reproduced with the code as of December 2026.

1. **Only one foreign seed is remembered.** `suspend_memoization__` has room for a
   single `id`. If a parser uses the seeds of two `Forward` parsers, the second
   overwrites the first. The flag also only reflects the last growth step. With

       L = P '.x' | 'x'
       P = L '(n)' | P '(n)' | 'x'

   and the text `x.x(n).x`, `P` first consults `L` and then itself. The flag then
   carries the `id` of `P`, so `P` memoizes `x`, although this result depends on
   `L`. `L` stops at `x.x`, whereas the original algorithm matches the whole text.
   Here it helps to change the order: `P = P '(n)' | L`. Remembering a *set* of
   ids cured this example in an experiment.

2. **The early exit at the end of the document can be premature.** With
   `S = S 'x' | 'xxx' 'y' | 'x'` and the text `xxx`, the attempt to match `'y'`
   fails at the end of the document. Growth stops after the first `x`. If another
   character follows, `xxx` is matched as expected. For the same reason a
   `Forward` parser that is called at the end of the document can fail although it
   could match the empty string: `S = 'x' ('y' | B)`, `B = { '(' B ')' }` does not
   match `x`.

3. **Only one shorter version is tried.** Once `use_memo__` is 0, a further
   failure no longer leads to another attempt. `E = 'f' E '+n!' | E '+n' | 'n'`
   matches `fn+n+n+n!`, because the inner `E` has to give up one step. With
   `'+n+n!'` in place of `'+n!'` it would have to give up two, and the text is not
   matched.

4. **Backtracking requires that the retried parser is a `Forward` parser and the
   same one that recorded the versions.** `S = E '+n'`, `E = E '+n' | 'n'` does
   not match `n+n`, because `S` is not a `Forward` parser. This is the regular PEG
   behavior and also that of the original algorithm.

5. **The retry loop can run forever.** The end of the version mode is marked by
   `use_memo__ = location or -1`. At location 0 this is -1, the value for normal
   operation. If another `Forward` parser sets this marker, the retry condition is
   fulfilled over and over again. An example is the text `bbcb` with

       S = S 'b' | 'b' 'c' | B A
       A = S 'b' | 'a' 'c' | 'b' 'b'
       B = 'c' 'b' 'b' | A S | 'b' S

   If the same rules are applied from location 1 on, the parser terminates.

## 9. Configuration, tests and debugging

The algorithm is selected with the configuration value `left_recursion` *when the
grammar is compiled*. It determines which class is written into the generated
parser and has no effect on existing parsers:

| Value                     | Class                    | Scope                                       |
|---------------------------|--------------------------|---------------------------------------------|
| `"full"` (default)        | `Forward`                | the algorithm described here                |
| `"simple"`                | `SimpleForwardIterative` | direct and indirect recursion               |
| `"classic"`               | `SimpleForwardRecursive` | direct and indirect recursion (older)       |
| `"none"`                  | `ForwardBase`            | none; ends with an error at Python's recursion limit |

The most useful tests for getting acquainted with the algorithm are:

- `tests/squirrel_tests/test_squirrel_paper.py`: the examples of the paper with
  their complete syntax trees
- `tests/squirrel_tests/test_lr_figure.py`: the same grammars with further inputs
- `tests/squirrel_tests/test_monotonic.py`: hidden, interwoven and multi-step
  recursion
- `TestInfiLoopsAndRecursion` in `tests/test_parse.py`: DHParser's own tests

A quick way to try out a grammar:

```python
from DHParser.dsl import create_parser

parser = create_parser("""
    L = P '.x' | 'x'
    P = P '(n)' | L
    """)
print(parser('x(n).x').as_sxpr())
```

To watch a match grow, wrap `Forward._parse()`. It is called exactly once per
growth step, and `self.iteration[location]` contains the number of the step.
