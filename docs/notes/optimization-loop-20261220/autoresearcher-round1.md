# Optimization loop, round 1: crypto-autoresearcher (plain-Python tools)

Branch `claude/fervent-wright-raszdx`. Scope: `tools/token_usage.py` (targeted),
`tools/exp_dreg_dd668d.py` `count_solutions` (optional).

## Scope limit (read first)

Most of this repository is vault-encrypted (files start with the bytes `VLT1`),
and was not inspected or optimized. The vault was not unlocked and
`tools/vault/vaultctl.py` was not run. Only plain-text Python files were
touched, and each was checked with `head -c 4` before editing. The
`git`-level `filter=vault` is a storage filter: the working tree is plaintext
for these files, and the commit goes through that filter unchanged.

## 1. token_usage.py: parse the main transcript once

Target: `session_record` called `_responses(main)` and `_agent_results(main)`,
so the main transcript was read and JSON-decoded twice.

Change: `session_record` now reads `main` once into `main_rows`, and both
`_responses` and `_agent_results` take parsed records instead of a path.
Subagent transcripts are streamed as before (`_responses(_read_jsonl(sub))`).

A first attempt, an `lru_cache` keyed by path, mtime and size, was rejected:
it kept about 11.7k parsed dicts alive until interpreter exit, and that
release cost about 13 ms in the CLI. It was reverted.

Verification of work removed (cProfile of one run):
JSON decode calls went from 20,731 to 11,721. That is the 9,010 main lines
parsed once instead of twice, and nothing else.

### Fixture

Synthetic session transcript, generated with `random.Random(20261220)`:
9,010 main lines, plus three subagent files of about 900 lines each
(2,710 lines). The generator is `ca1/gen_fixture.py` in the scratch directory
(not committed). Scratch: `/tmp/claude-0/s/566102080974/scratchpad/ca1/`.

### Output identity

`sha256` of stdout of `python3 -I tools/token_usage.py session <fixture>`:

- before: `69f7f08be93a6f4cfa0093612efbc929eb43aa1708d015058170abb0d3c944ad`
- after (single parse): `69f7f08be93a6f4cfa0093612efbc929eb43aa1708d015058170abb0d3c944ad`

Identical across all runs of both versions. Unit tests:
`python3 tools/test_token_usage.py` gives OK, and
`python3 -m pytest --noconftest -c /dev/null -q tools/test_token_usage.py`
gives 22 passed. (Plain `pytest` fails before collection because the root
`conftest.py` is vault-encrypted; `--noconftest` bypasses it.)

### Timing

Method: `cold.py` runs `main(["session", fixture])` in a fresh process and times
only `main()`, excluding interpreter start. 21 interleaved runs per arm. `base`
is the HEAD file, `base2` is an unchanged copy of it (the A/A control).

| arm | median ms | min | max |
|---|---|---|---|
| base (HEAD) | 158.4 | 113.4 | 174.7 |
| new (single parse) | 152.4 | 107.9 | 188.0 |
| base2 (A/A copy) | 151.7 | 107.1 | 182.5 |

A/B difference 6.0 ms; A/A difference 6.7 ms. Null: the wall-clock difference
is inside the A/A band.

CLI wall and CPU, 7 interleaved runs per arm, `resource.getrusage` for CPU:

| arm | wall median ms | CPU median ms |
|---|---|---|
| base | 237.3 | 234.2 |
| new | 227.2 | 224.0 |
| base2 (A/A) | 240.8 | 234.6 |

Also null. The A/A spread is about the same size as the A/B difference.

Earlier runs of this fixture (before the cache version was dropped) gave
inconsistent CLI numbers on a machine with load average about 3 on 4 cores.
They are not used here.

Result: the duplicate parse is removed, output is identical, and the wall-clock
change is not distinguishable from noise at this fixture size. Counted as a
null speedup. The change is kept because it removes real work and adds no
complexity.

## 2. exp_dreg_dd668d.py: count_solutions

`count_solutions(gens, nvars=8)` was a brute force over 2^nvars points with a
generator-sum per generator. The new form tracks the parity of the monomials
in a loop and stops at the first odd generator. Same count: a point is a zero
when every generator has an even number of monomials that are submasks of the
point.

Output identity:
- 1,200 checks against the HEAD module (`git show HEAD:...`), with random
  systems of 0 to 12 generators on nvars 3, 5 and 8. All equal.
- Edge cases: `[]` gives 256 for nvars 8, and `[{1}]` gives 4 for nvars 3.
- Unit tests: `tools/test_exp_dreg_dd668d.py`, 22 passed and 4 failed. The
  four failures are `ModuleNotFoundError: sympy` and also occur on the HEAD
  version, so they are environmental and pre-existing.

Timing: in-process, 15 interleaved rounds on 20 random systems of the
synthetic kind (`ca1/cs_ab.py`).

| arm | median ms |
|---|---|
| A (HEAD) | 11.07 |
| B (new) | 7.43 |
| A' (HEAD, A/A) | 12.48 |

B/A = 0.67, which is about 1.5x. The A/A ratio is 1.13, so the 0.67 clears the
band. Caveat: the workload is synthetic, not the tool's own default arguments.
`main()` could not be run end-to-end here because `sympy` is not installed in
this environment, so there is no end-to-end hash for this file.

## Not done

- No vault-encrypted file was read, edited or measured.
- No benchmark record under `benchmarks/` and no `bench.record/v1` entry: the
  changes are workflow tooling and a helper function, not an experiment result.
- The synthetic fixtures and scripts stay in the scratch directory.

