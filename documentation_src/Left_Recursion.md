# Left Recursion in DHParser

This document explains how DHParser's parsing-expression-grammar (PEG) parsers
handle left-recursive grammars, and why the method works. It is addressed to
readers who want to understand or modify the code.

The algorithm is spread over two methods that must be read together, and it relies
on an analysis of the grammar at compile time:

- `Forward.__call__()` in `DHParser/parse_combinators.py` detects recursion and
  grows the match.
- `Parser.__call__()` in `DHParser/parse_base.py` decides which results may be
  memoized while a match is still growing.
- `left_recursive_symbols()` in `DHParser/ebnf.py` determines which rules must be
  `Forward` parsers.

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
| `previous`  | the last match that could not be memoized because it depended on foreign seeds, with their `id`s |
| `versions`  | the seeds left over from a finished growth process, i.e. shorter matches (see section 6)     |
| `farthest`  | the farthest location for which this parser has recorded `versions` (a single number)        |

The `Grammar` object holds state shared by all parsers:

| Field                   | Meaning                                                                                 |
|-------------------------|-----------------------------------------------------------------------------------------|
| `suspend_memoization__` | a set with the `id`s of all `Forward` parsers whose seeds were used, plus the marker `CONTEXT_SENSITIVE` if variables were changed. Results may only be memoized if it is empty (`NO_SUSPENSION`) |
| `use_memo__`            | `0`: disregard memoized results (see section 6). Any other value: normal operation      |
| `ff_pos__`              | "farthest fail", the farthest location at which a parser has failed                     |

A result is a pair `(node, next_location)`. A failed match is `(None, location)`.

### Why recursion is handled in `Forward`

DHParser grammars are Python classes, in which a parser can only refer to
parsers defined before it. If rules refer to each other in a circle, at least
one of them must be declared in advance with `Forward()`. Hence every cycle
passes through at least one `Forward` parser. This is enough to rule out infinite
recursion, but not to find the right match. Consider the text `f()` and

    statement = call
    primary   = call | name
    call      = primary '()'
    name      = /[a-z]+/

If only `primary` were a `Forward` parser, it would grow on its own when `call` is
parsed, until it has consumed all of `f()`. Nothing would be left for the `'()'` of
`call`. The rule at which the cycle is entered must grow, and any rule of the cycle
can be the entry. Therefore, the compiler turns **every left-recursive rule** into a
`Forward` parser, here `primary` and `call`. (This applies to `left_recursion = "full"`
only. The other algorithms get by with the declarations that Python requires.)

### How left-recursive rules are found

A rule is left-recursive if it can reach itself without any text being consumed.
`left_recursive_symbols()` determines this in three steps:

1. **Which parsers are nullable**, i.e. can match without consuming text? Options,
   repetitions and lookaheads always are, a sequence is if all its parts are, an
   alternative if at least one is, and a regular expression if its minimum length is
   zero. Since rules refer to each other, the step is repeated until no further
   nullable rule is found.
2. **Which rules can a rule call at its own starting position?** In a sequence, this
   is the first item and each following item, as long as everything before it is
   nullable. For all other parsers it is their entire content.
3. **Which rules can reach themselves** by following these calls?

In case of doubt, for example with custom parsers or retrieved variables, a parser counts
as nullable. A superfluous `Forward` parser only costs a little time, while a missing one
can lead to wrong matches. Recursion in brackets, as in `group = '(' expr ')'`, is not
left-recursive, because the bracket consumes text.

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
        grammar.suspend_memoization__ |= {id(self)}   # "my preliminary result was used"
        return latest_seed                         # the first seed means: fail

    # (3) First call at this location: plant the failing seed
    save = grammar.suspend_memoization__
    grammar.suspend_memoization__ = NO_SUSPENSION
    seeds_used = NO_SUSPENSION
    self.seed[location] = [(SEED, 0)]
    self.iteration[location] = 0
    result = (None, location)
    if location in self.previous:              # continue from the previous match
        result, previous_seeds = self.previous[location]
        seeds_used = seeds_of_parsers_still_growing_here(previous_seeds)
        self.seed[location].append((result, 0))
    next_result = self.parser(location)
    if previous_match_was_used and next_result[1] <= result[1]:
        result = (None, location)              # no progress: start afresh
        self.seed[location] = [(SEED, 0)]
        next_result = self.parser(location)

    # (4) Grow as long as the match becomes longer
    while next_result[1] > result[1]:
        result = next_result
        if own_seed_was_not_used_in_first_pass:
            break
        seeds_used |= grammar.suspend_memoization__
        grammar.suspend_memoization__ = NO_SUSPENSION
        self.iteration[location] += 1
        self.seed[location].append((result, self.iteration[location]))
        next_result = self.parser(location)

    # (5) Memoize, unless the result depends on another parser's seed
    seeds_used |= grammar.suspend_memoization__
    foreign_seeds = seeds_used - {id(self), CONTEXT_SENSITIVE}
    if not foreign_seeds:
        self.visited[location] = result
    elif result[0] is not None:
        self.previous[location] = (result, foreign_seeds)
    grammar.suspend_memoization__ = save | foreign_seeds
    self.iteration[location] = -1
    return result
```

Some details deserve attention:

- **Cycle detection (2).** A seed is only used if its number equals
  `self.iteration[location]`. When a call has finished, `iteration` is set to -1.
  Leftover seeds are then ignored, and a later call starts afresh.
- **Every recursive call in one iteration gets the same seed.** In
  `A = A 'x' | A 'y' | B`, both references to `A` see the same match.
- **Non-recursive use.** Not every `Forward` parser is left-recursive at every
  location. If the parser's own `id` is not in `suspend_memoization__` after the first
  pass, its seed was not used. The match cannot grow then, and the loop ends. (Only
  if variables were captured, a second pass follows, because it clears away
  variables left over after errors.)
- **Empty matches.** If the body matches without consuming anything, the match
  does not "grow", yet it is not a failure. The full code accepts the empty match
  explicitly. An example is `loop = { '(' loop ')' }` with the text `()`, where the
  inner `loop` is empty (see `test_tread_mill.py`).
- **All growth steps count.** Each seed goes into the next match. The final result
  therefore depends on every foreign seed that was used in *any* of the steps, and
  not just in the last one. This is why they are collected in `seeds_used`.
- **Continuing from the previous match.** If the result depends on foreign seeds, it
  cannot be memoized, but it is kept in `previous`. When the parser is called again,
  because the other parser's match has grown, it continues from there (see
  "Interwoven recursion" below). If this yields no progress, it starts afresh, because
  the previous match may be out of date. There are two exceptions: The previous match is not
  used during a retry (section 6), because then a shorter match is wanted, and it is
  not kept if variables were captured.
- **Only seeds of parsers that are still growing count.** The previous match may depend
  on the seed of a parser that has finished growing at this location in the meantime. Its
  `id` is dropped. Otherwise, the result would never be memoized, and the run time could
  increase exponentially.
- **Recursion limit.** If Python's recursion limit has been hit, the result is
  unusable. Growing then stops (`recursion_limit_hit__`), because further attempts
  could take exponentially long.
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
grammar.suspend_memoization__ = NO_SUSPENSION

node, next_location = self._parse_proxy(location)      # the actual parsing

if grammar.suspend_memoization__:
    grammar.suspend_memoization__ |= save_suspend_memoization
else:
    visited[location] = (node, next_location)
    grammar.suspend_memoization__ = save_suspend_memoization
```

The set works like a stain:

- Before parsing, each parser starts with an empty set, because nothing is known yet
  about its own result.
- When a `Forward` parser hands out a seed, it adds its `id`.
- On the way back up the call stack, each parser that finds the set non-empty does
  not memoize its result. It *passes the set on* to its caller, together with what
  the caller had collected before.
- A parser that finds the set empty did not use a seed. Its result is final. It is
  memoized, and the caller's previous set is restored.

The stain ends at the `Forward` parser whose seed caused it. Once that parser has
finished growing, its result is no longer preliminary. That is why the set
contains the `id`s of the responsible parsers instead of being a mere flag: a
`Forward` parser may only remove its *own* stain.

The effect is selective. In `E = E '+' T | T`, all results for `T` are
memoized normally and reused in each pass. Only results that contain a
preliminary `E` are computed again.

### Interwoven recursion

The `id`s matter where cycles share a position. Consider Figure (f) of the paper:

    L = P '.x' | 'x'
    P = P '(n)' | L

For the text `x(n).x`, starting with `L`, the following happens at position 0:

| `L` iteration | seed of `L` | growth of `P` within this iteration   | `L` yields |
|---------------|-------------|---------------------------------------|------------|
| 0             | fail        | fail                                  | `x`        |
| 1             | `x`         | `x`, then `x(n)`                      | `x(n).x`   |
| 2             | `x(n).x`    | continues from `x(n)`: `x(n).x`       | `x`: stop  |

Each time `P` consults `L`, so the set contains the `id` of `L`. `P` recognizes
that this stain is not its own and does not memoize its result. In the next iteration
of `L`, `P` therefore *grows again*, now based on the longer `L`. If `P` had been memoized as "fail" in iteration 0, `L`
would never have got beyond `x`. The older algorithms (`SimpleForwardRecursive`,
`SimpleForwardIterative`) are documented as failing on interwoven recursion.

When `P` grows again, it does not start from scratch but from its previous match. This
is not just a matter of speed. With

    S = B
    B = S 'c' 'b' | B 'a' | 'b'

and the text `bcba`, `B` first yields `b`, and then `bcb`, based on the seed `b` of
`S`. In the next iteration of `S`, `B` starts with `bcb` and can append the `a`.
Starting from scratch, `B` would only get back to `b`, since no `c` follows after the
new seed `bcb` of `S`, and the match would end at `bcb`.

Conversely, the previous match can be a dead end. With

    primary = call | attr | name
    call    = primary '()'
    attr    = primary '.' name

and the text `a().b`, `call` first yields `a()`, based on the seed `a` of `primary`. In
the next iteration the seed of `primary` is `a()`, and a `'.'` follows. `call` does not
match any more. If it kept returning its previous match `a()`, `primary` would never try
`attr`. This is why `call` starts afresh if the previous match does not grow. It then
fails, and `attr` gets its turn.

It does not matter in which order the seeds are used. With
`P = L '(n)' | P '(n)' | 'x'`, `P` consults `L` first and itself afterwards. The set
then contains both `id`s. `P` removes its own, that of `L` remains, and `P` is not
memoized.

The resulting tree for the grammar above is:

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
   body is really evaluated anew. A `Forward` parser with recorded versions returns
   the longest of the shorter matches, no matter how often it is called.
4. Any `Forward` parser that starts a new growth process sets `use_memo__` to -1
   and restores the old value at the end. The version mode is thus limited to the
   parsers that are retried.

In the example, the second attempt receives `n` for the inner `E`, and the outer
`E` matches the whole text:

    (E (F "f") (E "n") (:Text "+n"))

**Backtracking is deliberately limited to a single step.** There is exactly one
retry, and it uses the next shorter match only. The rule
`E = 'f' E '+n!' | E '+n' | 'n'` matches `fn+n+n+n!`, because the inner `E` has to
give up one step. With `'+n+n!'` in place of `'+n!'` it would have to give up two,
and the text is not matched. This is a design decision:

- PEGs do not backtrack into successful matches at all. The single step is a
  concession to hidden left recursion, not a general search.
- The cost is bounded: the body is evaluated at most one additional time per call,
  and the retry cannot lead to an endless loop.
- The behavior is easy to predict. It does not depend on how often a parser is
  called during the retry.

The behavior is pinned down by
`test_backtracking_to_shorter_match_is_limited_to_a_single_step` in
`tests/test_parse.py`.

## 7. Differences from the original squirrel parser

| Aspect               | Squirrel parser (Fig. 1 of the paper)                 | DHParser                                                        |
|----------------------|-------------------------------------------------------|-----------------------------------------------------------------|
| Where cycles are detected | in the memo entry of every rule                  | in `Forward` parsers; the compiler makes every left-recursive rule one |
| Cycle marker         | flags in the memo entry (`inRecPath`, `inLeftRecCycle`) | `seed` and `iteration`                                        |
| What is memoized     | rules only                                            | the results of nearly all parsers, including anonymous ones     |
| Outdated results     | are stored with a version number, one counter per position; an outdated entry is recomputed | are not stored in the first place (`suspend_memoization__`) |
| Regrowth of inner cycles | starts from the previous match                    | the same (`previous`), but starts afresh if there is no progress; not during a retry or after capturing variables |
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
into it. Handing out a seed adds the owner's `id` to the set, and it remains there on the
whole way back to the owner. All results in between are not
memoized. Conversely, whatever is memoized did not depend on a seed, or only on
one whose growth is complete.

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
| `E = E '+' T \| T`, `T = T '*' F \| F`, ...      | 21 | 41  | 81   | 161   |
| `L = P '.x' \| 'x'`, `P = P '(n)' \| L`          | 21 | 37  | 69   | 133   |
| `S = &E 'x' S \| 'x'`, `E = E 'x' \| 'x'`        | 252 | 902 | 3402 | 13202 |

If a cycle contains several rules, each of them grows. The effort is higher by a
constant factor, about 1.5 growth steps per character for `primary`, `call` and `attr`
above, but it remains linear.

The last grammar in the table shows that this is not guaranteed. `E` grows to the end of the
text at every single position, which results in quadratic effort. A transcription
of the pseudocode in Fig. 1 of the paper showed the same quadratic growth for this
grammar.

### Known limitations

The adapted squirrel tests pass. A comparison with a transcription of the paper's
pseudocode on randomly generated, mostly pathological grammars showed agreement
in nearly all cases: In two samples with 729 usable grammars altogether, the results
differed for 6 grammars. In all of these cases DHParser matched more text than the original
algorithm, either because it starts afresh if a previous match does not grow (section 5),
or because of backtracking (section 6). The limitations were reproduced with the code as
of December 2026.

- **The order of alternatives matters if a cycle is entered in the middle.** With
  `statement = call` and `primary = call | attr | name`, the text `a().b()` is not
  matched. While `call` grows, its seed `a()` always satisfies the first alternative of
  `primary`, so that `attr` is never tried. With `primary = attr | call | name` the text is
  matched, and so it is with `statement = primary`. This is the usual precedence of
  the first matching alternative in PEGs, and the original algorithm behaves in the same way.
- **Parsers must be regenerated.** Parsers that were generated by earlier versions
  contain fewer `Forward` parsers and can still fail on examples like `f()` in section 3.
- **Backtracking is limited to a single step.** This is intended, see
  [section 6](#6-backtracking-to-shorter-matches).
- **Backtracking requires that the retried parser is a `Forward` parser and the
  same one that recorded the versions.** `S = E '+n'`, `E = E '+n' | 'n'` does
  not match `n+n`, because `S` is not a `Forward` parser. This is the regular PEG
  behavior and also that of the original algorithm.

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
