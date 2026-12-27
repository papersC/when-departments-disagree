"""Reruns the matched baselines (B2F, B4A), the rule order variants and the
replay check of Sections 4.2 and 4.3 on the first corpus."""
import copy, json, os, random
from build import build
from agents import failure_vector
from corpus import SEED
from metrics import score_scenario, aggregate
from reconcile import Reconciler
import extra_systems as X
HERE = os.path.dirname(os.path.abspath(__file__))
FV = failure_vector(0.6)
_, ledger, lat, _, r = build(seed=SEED, n_scenarios=400, k=24)
S = r.corpus.scenarios
run = lambda fn, base=5000: aggregate([score_scenario(s, fn(s, random.Random(base + i))) for i, s in enumerate(S)])
out = {"B2F": run(lambda s, g: X.b2f(r, s, FV, g)), "B4A": run(lambda s, g: X.b4a(r, s, FV, g))}
for name, flags in [("V0", {}), ("V1", dict(c5_subject_scoped=True)), ("V2", dict(c5_prepass=True)),
                    ("V3", dict(c5_subject_scoped=True, c5_prepass=True))]:
    out[name] = run(lambda s, g: r.b5(s, FV, g, rules_enabled=flags))
same = 0
for i, s in enumerate(S):
    _, served, claims = r._departmental(s, FV, random.Random(5000 + i), True, False)
    probe = lambda d, t, u, q: r.agents[d].probe(t, u, q)
    res = [Reconciler(lat, ledger).reconcile(s, copy.deepcopy(served), copy.deepcopy(claims), r.artefact_by_id, probe=probe)
           for _ in range(2)]
    same += all(res[0][k] == res[1][k] for k in ("obligations", "escalations", "rule_trace"))
out["replay_identical"] = same
json.dump(out, open(os.path.join(HERE, "..", "results", "remaining_checks.json"), "w"), indent=1)
for k, v in out.items():
    print(k, v if isinstance(v, int) else {q: v[q] for q in ("coverage", "spurious_rate", "attribution_rate", "silent_wrong_answer_rate", "escalation_precision", "escalation_recall")})
