"""Exports what the ledger experiment replays: the lattice, the epoch roots and,
for each of the 400 scenarios of the first corpus, the served roots, the claim
set, the rule trace, the advice and the outcome of the proposed framework."""
import json, os, random
from build import build
from agents import failure_vector
from corpus import SEED
from ledger import MerkleTree, canonical, h, leaf_hash, signable

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "results", "ledger_trace.json")


def main():
    fv = failure_vector(0.6)
    corpus, ledger, lat, _, runner = build(seed=SEED, n_scenarios=400, k=24)
    rows = []
    for i, sc in enumerate(corpus.scenarios):
        out = runner.b5(sc, fv, random.Random(5000 + i))
        served, proof = {}, None
        for d, arts in sorted(out["served"].items()):
            leaves = [leaf_hash(signable(a)) for a in arts]
            t = MerkleTree(leaves)
            served[d] = t.root
            if proof is None and leaves:
                proof = dict(dept=d, leaf=leaves[0],
                             siblings=[s for s, _ in t.proof(0)],
                             left=[bool(side) for _, side in t.proof(0)])
        rows.append(dict(
            query=h(b"salt-%d|" % i + sc["scenario_id"].encode()), served=served, proof=proof,
            claims=h(canonical(out["claims"])),
            trace=h(canonical([out["rule_trace"], out["escalations"]])),
            advice=h(canonical([out["obligations"], out["attribution"], out["support"]])),
            outcome=(0 if not out["escalated"] else 1 if out["obligations"] else 2)))
    snap = lat.snapshot()
    trace = dict(
        departments=corpus.departments,
        types=[dict(name=t, owner=v["owner"], mandatory=v["mandatory"],
                    consulted=h(canonical(v["consulted"]))) for t, v in snap["claim_types"].items()],
        precedence=[dict(subject=s, chain=h(canonical(c))) for s, c in snap["precedence"].items()],
        epochs=[dict(epoch=e, commitment=c,
                     roots={d: ledger.dept_roots.get((d, e), h(b"")) for d in corpus.departments})
                for e, c in sorted(ledger.epoch_commitment.items())],
        queries=rows)
    json.dump(trace, open(OUT, "w"), indent=0)
    n = [len(r["served"]) for r in rows]
    print(len(rows), "queries,", sum(n) / len(n), "departments routed on average,",
          len(trace["types"]), "types,", len(trace["precedence"]), "chains,", len(trace["epochs"]), "epochs")


if __name__ == "__main__":
    main()
