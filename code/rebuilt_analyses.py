"""Reimplementation of three simulated analyses of Section 4.4.

The original scripts for these analyses were not retained. This file
implements them again from their description in the paper, therefore the random
draws differ from those behind the published values.

R1 registration errors: k claim types of the registered lattice go to a wrong
   owner drawn from their consulted departments, while the ground truth keeps
   the true allocation. Three draws per k above zero and per corpus.
R2 B2FL: B2F with the jurisdiction projection of R2 and an owner only lookup,
   without partitions, precedence or escalation.
R3 incomplete tags: a fraction f of the artefacts is hidden from the exact
   lookup only, while its text remains retrievable.
"""
import json, math, os, random, sys
from multiprocessing import Pool
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np
from build import build
from agents import failure_vector
from lattice import AuthorityLattice
from metrics import score_scenario, aggregate
from vocab import SUBJECTS, TYPES, owner
import extra_systems as X

SEEDS = [20260902 + 1000 * i for i in range(10)]
FV = failure_vector(0.6)
KEY = ["coverage", "spurious_rate", "attribution_rate",
       "silent_wrong_answer_rate", "escalation_precision", "escalation_recall"]


def score(fn, scen):
    a = aggregate([score_scenario(s, fn(s, random.Random(5000 + i)))
                   for i, s in enumerate(scen)])
    return {k: a[k] for k in KEY}


def misregistered(lat, k, rng):
    ct = {t: dict(v) for t, v in lat.claim_types.items()}
    for t in rng.sample([t for t in TYPES if ct[t]["consulted"]], k):
        wrong = rng.choice(ct[t]["consulted"])
        ct[t] = dict(owner=wrong, mandatory=ct[t]["mandatory"],
                     consulted=[d for d in ct[t]["consulted"] if d != wrong] + [ct[t]["owner"]])
    out = AuthorityLattice(ct, lat.precedence, lat.term_map)
    out.no_projection = False
    return out


def b2fl(r, s, rng):
    out = X.b2f(r, s, FV, rng)
    for key in [k for k in out["obligations"]
                if out["attribution"][k] != r.lat.owner(k.split("|")[0])]:
        for f in ("obligations", "attribution", "support", "stale_flags"):
            out[f].pop(key, None)
    for t in s["types"]:
        for sub in sorted(x for x in s["subjects"] if t in SUBJECTS[x]):
            key = f"{t}|{sub}"
            if key in out["obligations"]:
                continue
            art = r.agents[r.lat.owner(t)].probe(t, sub, s["quarter"])
            if art:
                out["obligations"][key] = art["modality"]
                out["attribution"][key] = art["dept"]
                out["support"][key] = [art["artefact_id"]]
                out["stale_flags"][key] = False
    return out


def job(seed):
    c, _, lat, _, r = build(seed=seed, n_scenarios=400, k=24)
    S = c.scenarios
    o = dict(seed=seed, errors={}, untagged={})
    for k in [0, 1, 2, 3, 5, 8]:
        o["errors"][k] = [score(lambda s, g, L=misregistered(lat, k, random.Random(seed * 100 + 10 * k + d)):
                                r.b5(s, FV, g, lattice=L), S) for d in range(1 if k == 0 else 3)]
    o["B2FL"] = score(lambda s, g: b2fl(r, s, g), S)
    for f in [0.0, 0.1, 0.2, 0.4]:
        g = random.Random(seed + int(f * 100))
        hidden = {a["artefact_id"] for a in c.artefacts if g.random() < f}
        for ag in r.agents.values():
            ag.probe = (lambda t, sub, q, _d=ag.dept: next(
                (a for a in c.rules.get((_d, q), ()) if a["claim_type"] == t and a["subject"] == sub
                 and a["artefact_id"] not in hidden), None))
        o["untagged"][f] = dict(proposed=score(lambda s, g2: r.b5(s, FV, g2), S),
                                B2F=score(lambda s, g2: X.b2f(r, s, FV, g2), S))
    return o


def ms(rows):
    out = {}
    for k in KEY:
        v = [x[k] for x in rows if x[k] is not None]
        if v:
            out[k] = [round(float(np.mean(v)), 3),
                      round(1.96 * float(np.std(v, ddof=1)) / math.sqrt(len(v)), 3)]
    return out


if __name__ == "__main__":
    with Pool() as p:
        J = p.map(job, SEEDS, chunksize=1)
    res = dict(seeds=SEEDS, interval="mean and half width of a 95 per cent normal interval",
               errors={str(k): ms([x for j in J for x in j["errors"][k]]) for k in J[0]["errors"]},
               B2FL=ms([j["B2FL"] for j in J]),
               untagged={str(f): {n: ms([j["untagged"][f][n] for j in J]) for n in ("proposed", "B2F")}
                         for f in J[0]["untagged"]}, per_corpus=J)
    json.dump(res, open(os.path.join(HERE, "..", "results", "rebuilt_analyses.json"), "w"), indent=1)
    for k in ("errors", "untagged"):
        for a, b in res[k].items():
            print(k, a, b)
    print("B2FL", res["B2FL"])
