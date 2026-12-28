# Adding a score algorithm (server side)

The worker runs an algorithm; this server declares it, under the same name, so it can queue runs
for it, check what comes back and store and publish the result. The worker's half, and the full
walk-through, is `docs/adding-an-algorithm.md` in brainstorm_graperank_algorithm.

## What to add

One `AlgorithmDescriptor` in `app/services/algorithm_descriptors.py`, added to `_DESCRIPTORS`:

| Field | Meaning |
|---|---|
| `name` | The worker's name for it, exactly. |
| `params_model` | The Pydantic model a run's params are checked against, as it is now. |
| `builtin_presets` | The names of its built-in presets. |
| `honours_designations` | The same as the worker's declaration. Compromised keys are not declared: every algorithm must hold them at 0, and the server publishes each at rank 0 whatever arrived. |
| `extras` | The counts on each Scorecard beyond Influence and hops, by the worker's names. |
| `persisted_extras` | Which of them the Scorecard database stores. |
| `published_tags` | extra -> the Trusted Assertion tag it is published as. |
| `flagged` | How many trusted reporters flag an account at or below the verified line (`ReporterRule`); `None` flags nobody. |
| `alerts` | How many raise a network alert for a followed account, with the allowance for popular accounts; `None`: no alerts. |
| `cutoffs` | The follower / muter / reporter verified cutoffs, read from a run's params. |

`graperank_jacobi` shows the short form: `replace(GRAPERANK, name="graperank_jacobi")`, for an
algorithm that differs only in how the worker computes.

## What the server does with it

- **A run** snapshots the Observer's algorithm (`brainstorm_nsec.score_algorithm`) and params onto
  the request and names both in the queue message. Lanes are shared by every algorithm.
- **The standard scoring**: an Observer on `graperank` (everyone not moved) is scored with
  `STANDARD_SCORE_ALGORITHM`, `graperank` by default. Setting it moves them all from their next run,
  with nothing rewritten, and setting it back undoes that. Runs in flight at the change are dropped
  (`SUPERSEDED_ALGORITHM`). A new algorithm's name goes in that setting's type too (`app/core/config.py`).
- **A result** names its algorithm, revision and extras. `result_extras.check_declared_extras`
  fails the stage when a declared extra is missing, the columns are uneven, or the server has no
  declaration of that algorithm. The revision is stored on the request.
- **Scores** arrive as columns by User id and are written by id.
- **Tiers** are the same for every algorithm; only the flagged rule is declared.

## What is not built

- Presets and custom params are stored in GrapeRank's tables. An algorithm with other params
  needs its own storage.
- The reads use GrapeRank's reporter rules
  for everyone.
- A Trusted Assertion always carries `followers`, `reporters` and `muters`.

## Deploying one

Server and worker together (the worker before `STANDARD_SCORE_ALGORITHM` names it), with the result queues drained first: a message from a worker that
does not name its extras fails its stage.

## Tests

`tests/test_algorithm_descriptors.py` holds each declaration against the code that acts on it (the
tier classifier, the SQL and graph filters, network alerts, the TA tags);
`tests/test_result_extras.py` and `tests/test_scorecard_write.py` cover what arrives.
