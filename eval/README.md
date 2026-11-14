# Evals

Two measurements and the structured evaluation set live here. Every report is rendered by
the shared kit in [`page.py`](page.py) — one palette, one page shell, one set of tiles,
badges and tables — so all three read the same way: an explainer panel first (what is
measured, how the cases were made, what the verdicts mean), then the numbers, then the
material. Chrome is English, the material stays German. All follow the same
discipline and it is the point of the directory: **ground truth is fixed before
the run, scoring is mechanical or by hand, and a model never scores its own
output.** Code is version-
controlled here; every artefact lands in `data/`, which is gitignored.

| | `eval/gg` | `eval/harness` |
|---|---|---|
| Question | Does the model recall the Grundgesetz unaided? | Does the Lektor find the known drafting defects? Does the red-team pass find what a bad-faith actor gets out of a draft that is handwerklich flawless? |
| Ground truth | official GG XML, gesetze-im-internet.de | `testset/cases-*.yaml`, splits `dev` and `test` |
| Scoring | mechanical (string comparison) | mechanical (passage position); whether a hit names the defect stays a hand verdict |
| Under test | any model id | `backend/analysis/global_analysis.py` (prompt in `lektor_prompt.py`) and `backend/analysis/red_team.py` |

## GG-Recall (`eval/gg`)

`make gg-eval` — fetch the GG, build the stratified test set, ask `GG_MODEL`
every item through `claude -p` with tools and settings disabled, score it
mechanically into `data/gg/report-<tag>.html`. The full design is the
**Model-knowledge eval** row of the decisions table in `CLAUDE.md`.

It exists to settle one open question: **should the analyzer prompt carry the
relevant GG articles verbatim instead of trusting the model to recall them?**
The `verfassungsrisiko` and `kompetenz` categories rest on that recall, so the
answer decides whether they can stay as they are.

## Harness (`eval/harness`)

Runs a shipped pass on the pinned test-set drafts with no database in the loop, on the draft
alone or (`--beschlussempfehlung`) with its Beschlussempfehlungen as the pipeline reads them.
`--task` picks the pass:

| Task | Pass | Case files (`--cases`) | Finding |
|---|---|---|---|
| `lektor` (default) | `global_analysis` or `batched_analysis` — drafting defects | `beschlussempfehlungen` (default), `aenderungsbefehle`, `lektor` | a finding |
| `exploit` | `red_team` — what a bad-faith actor gets out of the draft | `exploit` | an exploit, with actor, steps, gain, effort and the missing safeguard |

Inputs come from the test set alone: the pinned text, the title and, where a mode feeds them,
the pinned paragraphs and Beschlussempfehlungen in `testset/inputs.yaml`.
They are built into the pipeline's `BillInputs`; `pipeline_selection` picks the pipeline for
the task's pass and the pipeline's own function sends it, so a run measures the shipped prompt
and input format. Both tasks follow the same input rule as the
pipeline: documents are sent whole, never truncated; a Lektor document over `MAX_INPUT_CHARS`
is batched (see below), and what the selection finds too long — over `BATCHED_MAX_CHARS`, over
`MAX_INPUT_CHARS` under `--pipeline global` or for the red team — is recorded as `oversize`
and not sent.

```
make eval-run EVAL_ONLY=21/537,21/1493      # those drafts (paid, one call each)
make eval-run EVAL_SPLIT=dev                # every dev draft of the case set
make eval-run EVAL_TASK=exploit EVAL_SPLIT=dev   # the red-team pass on its dev drafts
make eval-report                            # re-score the stored samples (free)
uv run python -m eval.harness run --cases lektor --model claude-opus-4-8
make eval-run EVAL_ONLY=21/1493 EVAL_EFFORT=medium   # same drafts at a lower reasoning effort
```

`--only` takes Drucksachen or case ids. `--effort low|medium|high|xhigh|max` sets the model's
reasoning effort; unset, it is the task's shipped effort (`ANALYSIS_EFFORT`,
`REDTEAM_EFFORT`). Most of a call's time is thinking, so effort is the lever on time and cost —
compare recall between runs before changing a pass.

`--context` picks the cases a run selects documents by and scores; a document none of whose
cases match is not run.

| Mode | Flags | Cases | Input | Run directory |
|---|---|---|---|---|
| default | — | `requires_context: none` | the draft | `<task>-<tag>` |
| baseline | `--context bestandsrecht` | `requires_context: bestandsrecht` | the draft | `<task>-<tag>`, shared with the default |
| all cases | `--context all` | every case, any `requires_context` | the draft | `<task>-<tag>`, shared with the default |
| oracle | `--context bestandsrecht --oracle` (Lektor) | `requires_context: bestandsrecht` | the draft, then the document's pinned paragraphs | `<task>-<tag>-oracle-bestandsrecht` |
| Beschlussempfehlung | `--beschlussempfehlung` (Lektor, with any of the above) | as without it, plus every case with `repaired_by` (any context, as `behoben`) and the cases with `introduced_by` | the draft, then its pinned Beschlussempfehlungen as the pipeline sends them (the draft alone where none is pinned), then any pinned paragraphs | `<task>-<tag>[-oracle-bestandsrecht]-beschlussempfehlung` |
| retrieved | `--retrieved` (Lektor, any `--context`, also with `--beschlussempfehlung`) | as without it | as without it, then the existing law the pipeline retrieves | `<task>-<tag>[-beschlussempfehlung]-abgerufen` |

The baseline is the number the oracle is compared with: same cases, draft alone. The oracle is an
upper bound, because it hands the model exactly the paragraphs that matter. Cases needing EU law or
outside facts have no pinned context and run only under `--context all`. Reports of a context run carry the context
in their name (`report-<cases>-bestandsrecht[-<split>].html`).

What `--beschlussempfehlung` measures depends on the case set. On the committee-repair set it
is the **precision run**: the run reads the Beschlussempfehlung that repaired each defect, so
the analysis must not report it. Each case is scored as repaired (kind `behoben`): `clear` when
no finding lands on or near its anchor, `touched` when one does, with `category_match` telling
whether that finding has the defect's category. The summary's `behoben` block gives `precision`
= clear / (clear + touched) and `precision_category`, which counts only same-category findings
as re-reports, overall and by context. It is never paired with that set's recall run, which
reads the draft alone because the Beschlussempfehlung is its answer key: a repaired case counts
whether or not a recall run finds it. On `lektor` and `aenderungsbefehle` the flag gives
**recall under the pipeline's input**: no case there is repaired, so the cases are scored as
they are, and a case with `introduced_by` — a defect the Beschlussempfehlung's wording
introduced — applies only here, scored against that text. A Bericht may record the objection
behind a case, so this recall is not comparable with the draft-only run, which stays as the
ablation. Findings are `located` in any text the run read. Reports carry `-beschlussempfehlung`
in their name.

The retrieved context is pipeline output, not test content: `bestandsrecht.provide` selects the
§§ for the pinned draft (one cheap call), resolves and fetches them from gesetze-im-internet.de and
fits them into the budget the pipeline uses (all, else only the amended §§, else none). The
selection and the texts are frozen per document under `data/eval/bestandsrecht/<doc>/` and shared
by every run, so runs on other models or Lektor prompts read the same context; a new selection
prompt, model or effort, or a changed resolver, gives a new one. Each sample lists the fed §§
(`id`, `rolle`, `sha256`, `chars`) under `inputs` and the decision under `bestandsrecht`;
`bestandsrecht/<doc>.json` in the run directory holds the selection and resolution, and
`traces/<doc>.select.jsonl` the selection call. For drafts already enacted GII's text may carry
the draft's own changes. Compare a retrieved run with the baseline and the oracle on the same
cases; `--retrieved --context none` and `--retrieved --beschlussempfehlung` check precision.

Samples are per document, so drafts shared by two case files or two modes on the same input are
not run twice. A document with a sample is skipped unless `--force`.

```
make eval-run EVAL_CONTEXT=bestandsrecht EVAL_SPLIT=dev                # baseline
make eval-run EVAL_CONTEXT=bestandsrecht EVAL_ORACLE=1 EVAL_SPLIT=dev  # oracle
make eval-run EVAL_BE=1 EVAL_SPLIT=dev                                 # precision
make eval-run EVAL_CASES=lektor EVAL_BE=1 EVAL_SPLIT=dev                # recall, pipeline input
make eval-run EVAL_CASES=aenderungsbefehle EVAL_CONTEXT=bestandsrecht EVAL_ORACLE=1 EVAL_BE=1 EVAL_SPLIT=dev
make eval-run EVAL_CONTEXT=bestandsrecht EVAL_RETRIEVED=1 EVAL_SPLIT=dev  # retrieved
```

Output lands in `data/eval/runs/<task>-<prompt version>-<model>[-effort-<level>]/`:

| File | Content |
|---|---|
| `samples/<doc>.json` | one call: inputs with hashes, prompt version, model, turns, cost, risk, the pass's full output; `status` is `ok` or `oversize` (too long for the selected pipeline, not sent) |
| `samples/<doc>.failed.json` | a call that raised, with its traceback |
| `traces/<doc>.jsonl` | the message stream of the call, written as it arrives |
| `summary-<cases>[-<split>].json` | run metadata, run status counts, cost, finding counts, passage recall per split × context and per expected category |
| `results-<cases>[-<split>].json` | per document: the expectations, the analysis's summary, every finding (with `located`: quote found in the pinned text) and each case's verdict, naming matched findings by index |
| `report-<cases>[-<split>].html` | one run as a self-contained page: how the test set was mined, headline numbers, recall per category, then every document with each scored case in full — anchor, `story`, `source` — its verdict and all findings |

### Batched analysis (`--pipeline`, `batches`, `combine`)

`--pipeline auto|global|batched` (`EVAL_PIPELINE`) picks the Lektor pipeline. `auto` follows the
production rule: documents (draft + Beschlussempfehlungen) over the input limit are batched while
`BATCHED_ANALYSIS` is on, up to `BATCHED_MAX_CHARS`; `--batched-above N` (`EVAL_BATCHED_ABOVE`)
lowers that threshold and turns batching on. The batched pipeline runs with the `BATCH_*`
settings and reads the existing §§ unfitted — retrieved or pinned — each batch carrying those its
text touches. Run directories carry what differs from the default:

| Setting | Run directory |
|---|---|
| `--pipeline global\|batched` | `…-pipeline-<name>` |
| `--batched-above N` | `…-batched-above-<n>k` |
| `BATCH_CHARS` / `BATCH_WINDOW_TOKENS` / `BATCH_MAX_OUTPUT_TOKENS` not default | `…-batch-<n>k-window-<n>k`, `…-out-<n>k` |

A batched sample names its `pipeline`, lists its `calls` (one per batch, one combining call) and
sums cost, usage and model time over them; `batched` holds the settings, each batch (chars,
existing §§ fed and dropped, findings, cost, error), the combination (withdrawn ids with reasons,
cost) and the manifest's path. Traces: `traces/<doc>.batch-<key>.jsonl` per batch,
`traces/<doc>.combining.jsonl`; manifest and diagram: `batches/<doc>.json|html`, written after
every step, so a failed sample (`.failed.json`, with `phase` and `manifest`) still shows where it
stopped. `report --before-combining` (`EVAL_BEFORE_COMBINING=1`) scores the union of the batch
findings as the sibling run `…-before-combining` and writes `combining-<cases>.json`: per case
the verdict before and after combining, and for each finding that hit or touched it whether
combining withdrew it and why.

`batches` parses the pinned documents and prepares their batches without any Claude call; with
`--retrieved` it reads only the frozen selection and refuses every model call. Manifests,
diagrams and `summary.json` (coverage, batch count, existing §§ fed, dropped, never fed) land in
`data/eval/batches/<BATCHED_VERSION>-<parser>[-batch-…][-entwurf][-abgerufen]/`.

`combine --from <source>` re-runs only the combining call (~$0.15 per document) on stored batch
findings, into `data/eval/runs/lektor-<source>-combining-<BATCHED_VERSION>/`, scored and compared
like `--before-combining`. `<source>` is a batched harness run's tag, or a research run directory
of the agentic branch (`data/agentic/runs/S2c-…`): its batch findings are read from the answers
in `traces/<doc>.<key>.jsonl`, the batches from `split/<doc>.json` (a run without it: its batch
traces in start order, described by key), the quotes located in the pinned texts; a replay
(`…-replay-<x>`) stands for its source run, whose name the derived run carries.

```
make eval-batches EVAL_ONLY=21/90001,21/90002,21/90003 EVAL_RETRIEVED=1   # free
make eval-run EVAL_CASES=synthetic EVAL_CONTEXT=all EVAL_BE=1 EVAL_RETRIEVED=1 \
    EVAL_PIPELINE=batched EVAL_SPLIT=dev                                   # paid, N+1 calls per draft
make eval-combine EVAL_SOURCE=<tag> EVAL_CASES=synthetic EVAL_CONTEXT=all EVAL_SPLIT=dev
```

### Bestandsrecht selection (`select`)

`select` measures the retrieval in front of the oracle: does the shipped selection
([`backend/bestandsrecht`](../backend/bestandsrecht/)) name the paragraphs a case needs? Every
document with a `requires_context: bestandsrecht` case of the case set gets one cheap selection
call on its pinned draft; the references are resolved to GII ids (law zips downloaded, no
paragraph text read) and compared with the case's `bestandsrecht` list. Per needed id: `hit`,
`paragraph missed` (other paragraphs of the law selected), `law missed`, with any unresolved
reference of the same § named beside it — then Resolve, not Select, lost it. Recall counts
`geaendert` and `verwiesen`; `nicht_genannt` paragraphs (not named in the Wortlaut) are counted
apart, since no reading of the draft reaches them.

```
make eval-select EVAL_SPLIT=dev                     # committee-repair cases
make eval-select EVAL_CASES=lektor EVAL_SPLIT=dev   # press cases
```

Output in `data/eval/runs/select-<prompt version>-<model>-effort-<level>/`: `samples/<doc>.json`
(references, those whose beleg was not found, ids, unresolved with reason, call cost), `traces/<doc>.select.jsonl`,
`summary-<cases>-<split>.json` and `report-<cases>-<split>.html`. A sampled document is not called
again (`--force`), so re-scoring is free (`--rescore`).

The page covers one run and nothing else; re-render it any time with
`uv run python -m eval.harness html --split dev --tag <tag> [--task exploit]`.

Verdicts are the passage verdicts of `testset/score.py` plus `oversize`, `failed` and
`not_run`. A `hit` says a finding quoted the anchored passage, not that it named the defect or
attack: reading the matched finding against `expected_defect` stays a hand verdict. For the
exploit task, an unanchored negative is a draft that offers nothing to exploit: `fired` if the
run reported any exploit, `quiet` if none — its one precision signal. Every Lektor negative
is anchored on the passage its forbidden claim would quote.

Every call's message stream is written to `traces/<doc>.jsonl` as it arrives, by
[`backend/tracelog.py`](../backend/tracelog.py) — the same tracer the pipeline uses —
successful or not: a failed or odd call is diagnosed from its trace. Each call's input — system
prompt as sent and the full user message — and the thinking summary are stored in full.

The exploit task's positive cases are retold as stories — what happened, who profited, how much —
in [`testset/exploit-stories.md`](testset/exploit-stories.md). Read them before judging a
run: if you cannot tell the story, you cannot tell whether the pass found it.

## Publishing reports

The website's `/evaluation` page lists every HTML file in `data/eval-public/` and serves it
as is — copy a report there to publish it, delete it to withdraw it. Leave out reports that
show `test` cases. `make push-eval` ships the folder to production as an
atomically switched release.

## Test set (`eval/testset`)

The structured ground truth both suites are scored against — one YAML record per
expected defect or attack (`positiv`), per controversy that must not surface as
one (`negativ`, carrying a `forbidden_claim`), or per closed gap that must not be
reported as open (`invers`). Ids are `L-…` for the Lektor, `R-…` for the exploit task.
Every record is self-contained: `story` tells how the case came about — the ruling,
repair law or criticism behind it and why it counts as positive or negative — and
`source` notes how it was mined. Lint rejects either field pointing outside the set.

Lektor cases live in three files. `cases-lektor.yaml` holds press-documented
controversies, rulings and repair laws. `cases-lektor-beschlussempfehlungen.yaml`
holds drafting defects that the lead committee's Beschlussempfehlung repaired in
the draft (positives only, every one anchored); `repaired_by` names that
Beschlussempfehlung. It is the file's ground truth, so recall runs read the draft
alone, and the precision run reads it to check that repaired defects stay unreported.
`cases-lektor-aenderungsbefehle.yaml` holds amendment instructions that were enacted
but could not be executed — gesetze-im-internet.de notes them as "nicht ausführbar"
or consolidated them "sinngemäß" — and that were already wrong on the date of the
Drucksache carrying them (positives only). An instruction the Beschlussempfehlung
introduced names it under `introduced_by` and is anchored in its pinned text; the
amended paragraph as it read on that Drucksache's date is the case's pinned `bestandsrecht`.
`cases-synthetic.yaml` (case set `synthetic`) is the long-input set: three real drafts
under made-up Drucksache numbers (21/90001–90003), each with at least 20 positives live
after its Beschlussempfehlung. Each case names its `origin` (`real`, `run`, `review`,
`injected`) and, if planted, the edits under `injection` (`{in, old, new}` on the draft or
the Beschlussempfehlung). `synthetic.yaml` names each draft's real source and its map of
Drucksache numbers; `synth` generates the texts from the source pins. Run it whole with
`--cases synthetic --beschlussempfehlung --retrieved --context all`.

```
make eval-fetch    # download the pinned texts and the law archive, generate the synthetic drafts (once, network)
make eval-synth    # regenerate the synthetic drafts and pin their hashes, after editing an injection
make eval-lint     # schema, sha256 of every pinned text, every anchor, splits, canary
make eval-export   # one JSONL sample per document -> data/testset/export/<suite>/<split>.jsonl
```

After the fetch, all free and offline.

- **`texts/`** — the pypdf output of every Drucksache a case names, one file per
  Drucksache, pinned by hash. Not in git: `fetch` downloads each PDF from
  dserver.bundestag.de, extracts it with the pipeline's `extract_text` and writes
  it only if it matches the pin. Anchors and quotes are checked against these
  bytes, so a re-extraction cannot move a verdict silently.
- **`bestandsrecht`** (case field, required exactly when `requires_context:
  bestandsrecht`) — the existing paragraphs a reviewer must read beside the draft,
  as `{id, rolle}`. `id` is the paragraph's page on gesetze-im-internet.de
  (`wehrpflg/__3` → `https://www.gesetze-im-internet.de/wehrpflg/__3.html`;
  `art_5`, `art_229__1`, `anlage` for Artikel and Anlagen); `rolle` is `geaendert`
  (the draft amends it), `verwiesen` (its new wording cites it) or `nicht_genannt`
  (the Wortlaut does not name it). What the selection eval scores against.
- **`texts/bestandsrecht/`** — the golden context of the `bestandsrecht` cases:
  one file per paragraph (a whole §), **as it read on the draft's date**. The entries
  live in `inputs.yaml` under the draft's `bestandsrecht` key (`id`, `gesetz`,
  `paragraph`, `fassung`, `herkunft`, the `cases` it settles, `file`, `sha256`); each
  `id` is among the `bestandsrecht` ids of every case it names. gesetze-im-internet.de
  serves only the current version, which often already contains the repair, so
  these texts are pinned by hand. `herkunft` records the source and any later
  amendment reverted, and `fetch` cannot recreate them. Lint checks every hash and
  that every `bestandsrecht` case has at least one excerpt.
- **`texts/synthetic/`** — the generated synthetic drafts, their Beschlussempfehlungen
  (`beschlussempfehlung/`) and their oracle paragraphs (`bestandsrecht/<doc>/`, copied
  from a hand pin or extracted from the archive), listed in `inputs.yaml` like every
  draft's inputs. `fetch` never downloads them; `synth` writes the drafts and checks
  their hashes.
- **`gii-archiv.yaml`, `texts/gii/<day>/<slug>.xml`** — the existing law at a draft's
  date for `--retrieved` and `eval-select`: per day one commit of the QuantLaw mirror of
  gesetze-im-internet.de and only the laws that day's drafts reference, fetched from the
  mirror and pinned by hash. A draft opts in with `gii_archiv: <day>` in `inputs.yaml`;
  its retrieval then resolves against that day alone (`not in archive` otherwise) and
  freezes only the selection. Lint checks the pins and that every case's paragraphs lie
  in its day, and warns where an oracle paragraph of a real draft differs from the archive.
- **`texts/beschlussempfehlung/`** — the Beschlussempfehlungen of every Lektor draft
  that has one (any DIP Drucksachentyp containing "Beschlussempfehlung", never the
  separate Bericht), listed in `inputs.yaml` under the draft's `beschlussempfehlungen`
  key (`doc`, `file`, `sha256`) in issue order — what the pipeline reads with the
  draft. Fetchable like the drafts. Lint checks every hash, that each case's
  `repaired_by` and `introduced_by` is among its draft's Beschlussempfehlungen, and
  that an `introduced_by` case's anchor lies in that text.
- **`anchor`** — a verbatim string from the pinned text, matched with
  `quotecheck.squash`; `null` where the defect is an absence with nothing to point at.
- **`split`** — held per document (lint rejects a Drucksache whose cases straddle
  splits). **`test`** is 30 % of the documents of each suite, stratified by negative /
  positive-`none` / positive-with-context and drawn in sha256 order of the file
  name. It is *frozen*, not unseen: earlier runs scored every case before the
  split existed. Prompt work reads `dev` only, and `test` is reported beside it,
  never folded in. A new document takes its split when it is added, before any
  run on it is read.
- **Canary** — both YAML files carry a BIG-bench-style canary GUID (lint checks
  it, every exported sample repeats it), so a crawler that honours canaries
  drops them and a model that completes the GUID has seen the set.
- **`export.py`** — the YAML is one record per expectation because that is how
  cases are written; a run reads a document. The export regroups: one sample
  per `(suite, text file)` with `input` = pinned text, `target` = the expected
  defects, and every case (negatives with their `forbidden_claim`) in
  `metadata.cases`. Field names are Inspect AI's `Sample`, and the
  `<suite>/<split>.jsonl` layout is a Hugging Face dataset's configs and splits,
  so either can load it without an adapter. Nothing reads the export back.
- **`score.py`** — mechanical passage recall: each finding's quote and each
  case's anchor are located in the same squashed pinned text (quotes that are
  not verbatim by their longest ≥ 40-character run), and the verdict is
  `hit` (overlap), `near` (within `TESTSET_NEAR_CHARS`, default 300), `miss`,
  `unanchored` or `not_run`; negatives are `touched` or `clear` (exploit: `fired` or
  `quiet` when unanchored). `eval.harness report` applies them to every harness
  run. Reported per
  split and by `requires_context`. It measures where a run looked, not
  whether it named the defect, and bounds hand recall in neither direction:
  run 2 has two hand MISSes that score as hits (the finding quotes the passage
  for a different reason). A `touched` negative is a candidate to read, not a
  false positive. Use it to triage and to compare runs cheaply; the headline
  recall stays hand-scored.
