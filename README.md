# When Departments Disagree: Mandate-Aware Reconciliation of Agentic AI Guidance over a Permissioned Ledger

Code and results for the paper by Khaled Almi'ani, Nedal Ababneh, Camille Zufferey, Ruiyi Zhao and Omar Alqaryouti.

The framework is named **BRAIN** (Blockchain Reconciled Agentic Institutional Network). Each department has its own agent over its own anchored partition. An authority lattice on the ledger states which department owns which class of claim. A fixed rule order (R0 to R7) reconciles the departmental drafts into one attributable answer, a partial answer with an escalation, or an escalation. A settlement record binds the served context, the claim set, the rule trace and the advice, which allows an auditor to recompute the outcome.

## What each script produces

Run everything from `code/`. The global seed is 20260902.

| Script | Output in `results/` | Paper |
|---|---|---|
| `run_experiments.py` | `results.json` | Sections 4.1 to 4.3, Supplementary S1 to S5 |
| `robustness.py` | `robustness.json` | noise realisations, ablation floor, modality drift |
| `remaining_checks.py` | `remaining_checks.json` | B2F, B4A, rule order variants, replay check |
| `revision_analyses.py` | `revision_analyses.json` | ten corpora, sensitivity sweeps, dependence, corpus level tests |
| `rebuilt_analyses.py` | `rebuilt_analyses.json` | registration errors, B2FL, incomplete tagging |
| `export_ledger_trace.py` | `ledger_trace.json` | input of the ledger runs |
| `ledger/run_hardhat.js` | `ledger_hardhat.json` | gas, write time violations, single node latency |
| `ledger/run_geth.js` | `ledger_geth.json` | four sealers, attacks on the ledger |
| `signed_logs.py` | `signed_logs.json` | attacks on three signed logs |
| `run_gpt41.py` | `gpt41/*.json` | GPT-4.1 arm, generated text and prose |
| `make_figures.py` | `../figures/` | figures |

`score_llm_batches.py` recomputes the operating point from the stored returns in `results/llm_returns/`.

## Requirements

- Python 3.11 with `numpy`, `scipy`, `matplotlib` and `cryptography`
- Node 20 or later for the ledger runs: `cd code/ledger && npm install`
- `geth` 1.13.15 for the four node run: `GETH=/path/to/geth node run_geth.js`
- An Azure OpenAI deployment of GPT-4.1 for `run_gpt41.py`. The endpoint and key are read from the environment and are never stored.

The simulated analyses are deterministic apart from timings. Gas is deterministic. Latency depends on the machine.

## Limitations

- **The corpus is synthetic.** The 47.5 per cent prevalence of unresolved conflict is a property of the generator and not an estimate of any real organisation. No manual inspection of the corpus for realism was documented.
- **Part of the advantage is definitional.** The ground truth is computed from the corpus and the lattice, and the framework computes the same function through a lossy pipeline.
- **The departmental agent is simulated** in every analysis except the GPT-4.1 arm. The operating point does not bound modality drift, and GPT-4.1 exceeded it on four of six failure modes in the reported run.
- **Shared origin.** The language model `claude-opus-5` drafted the operating point sample, built the harness and the generator, and analysed the results.
- **Partitioning makes retrieval worse.** Pooled retrieval recovers the owner's rule for 0.983 of required pairs against 0.901 when partitioned.
- **Contradiction detection precision is 0.470** and definitional detection recall is 0.590.
- **A hostile lattice registration defeats the design.** Coverage falls from 0.870 to 0.595 and jurisdiction violations rise to 0.204.
- **At a retrieval depth of 4** the filtered pooled baseline (B2F) matches the framework on coverage, 0.897 against 0.899. Its attribution and silent wrong answer rates remain worse.
- **The default depth of 24** was a design choice without a recorded tuning procedure.
- **The contracts have not been audited**, and all ledger runs used one host. Clique is proof of authority and not Byzantine fault tolerant.

## Analyses rebuilt during revision

Some original scripts and outputs were not retained. The following were written again from the description in the paper.

- **Registration errors, B2FL and incomplete tagging.** The last two match the values first reported. The registration error values differ slightly because the random draws differ.
- **The ledger.** The contracts were completed to match the paper. Departmental keys, epoch sealing, write once context commitments and quorum approval of a staged lattice are now enforced on chain. The gas and latency values come from these contracts and replace those first reported.
- **The GPT-4.1 arm.** `run_gpt41.py` implements the arm as the paper describes it. The replies behind the values first reported were not retained. No GPT-4.1 result is included here until `results/gpt41/` is present.

`results/DATA_CARD.md` states which quantities are measured and which follow from the construction of the corpus.

## Licence

The contracts carry the Apache 2.0 identifier.
