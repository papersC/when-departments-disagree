"""Three signed append only logs under an adversarial operator.

The operator holds the log and its signing key. Each log is a hash chain whose
head is signed on every append. An audit after every 100 queries checks the
signatures, the chain and three rules: a settlement follows the commitment of
its query, a lattice change carries three registrar signatures, and a query is
settled once. The variants differ in what the operator cannot forge.

  signed     the auditor sees only what the operator presents
  retained   two auditors keep every head they were shown, without exchange
  cosigned   three of five departments also sign each head, and a department
             never signs two different heads for one position

Each attack is injected on 20 target queries, one independent log per target.
Writes results/signed_logs.json."""
import json, os, random, statistics, time
from ledger import Keyring, h, canonical

HERE = os.path.dirname(os.path.abspath(__file__))
R = os.path.join(HERE, "..", "results")
DEPTS = ["FIN", "LEG", "HR", "SEC", "OPS"]
KEYS = Keyring(["OPERATOR"] + DEPTS)
WITNESSES, QUORUM, AUDIT = DEPTS[:3], 3, 100


class Witness:
    """A department that signs each position of the log once."""
    def __init__(self, dept):
        self.dept, self.seen = dept, {}

    def sign(self, i, head):
        if self.seen.setdefault(i, head) != head:
            return None
        return KEYS.sign(self.dept, [i, head])


class Log:
    def __init__(self, cosigned):
        self.entries, self.heads, self.sigs, self.cosigs = [], [], [], []
        self.wit = [Witness(d) for d in WITNESSES] if cosigned else []

    def append(self, entry):
        i = len(self.entries)
        head = h(bytes.fromhex(self.heads[-1] if i else "00" * 32) + canonical(entry))
        self.entries.append(entry)
        self.heads.append(head)
        self.sigs.append(KEYS.sign("OPERATOR", [i, head]))
        self.cosigs.append({w.dept: w.sign(i, head) for w in self.wit})

    def replaced(self, entries):
        """The operator rebuilds the log with other entries and signs it
        again. Each witness is asked again and refuses a changed position."""
        new = Log(False)
        new.wit = self.wit
        for e in entries:
            new.append(e)
        return new


def audit(log, cosigned, retained=None):
    """Returns True when the presented log is found inconsistent."""
    prev, committed, settled, bad = "00" * 32, set(), set(), False
    for i, e in enumerate(log.entries):
        head = h(bytes.fromhex(prev) + canonical(e))
        bad |= head != log.heads[i] or not KEYS.verify("OPERATOR", [i, head], log.sigs[i])
        if cosigned:
            bad |= sum(1 for d, s in log.cosigs[i].items() if s and KEYS.verify(d, [i, head], s)) < QUORUM
        if e["kind"] == "commit":
            committed.add(e["q"])
        elif e["kind"] == "settle":
            bad |= e["q"] not in committed or e["q"] in settled
            settled.add(e["q"])
        elif e["kind"] == "lattice":
            bad |= sum(1 for d, s in e["approvals"].items() if KEYS.verify(d, e["hash"], s)) < QUORUM
        prev = head
    if retained is not None:
        bad |= any(i >= len(log.heads) or log.heads[i] != x for i, x in retained.items())
        if log.heads:
            retained[len(log.heads) - 1] = log.heads[-1]
    return bad


def run(attack, target, variant, queries):
    """Returns how many answers were delivered under the violation before an
    audit found it, or None when no audit finds it."""
    cosigned, log = variant == "cosigned", Log(variant == "cosigned")
    kept = [{}, {}] if variant == "retained" else [None, None]
    commit = lambda q: dict(kind="commit", q=q["query"], roots=q["served"])
    settle = lambda q, a=None: dict(kind="settle", q=q["query"], claims=q["claims"], trace=q["trace"], advice=a or q["advice"])
    split = None                         # the second view, for auditor B
    active = False
    for n, q in enumerate(queries):
        if attack == "early" and n == target:
            log.append(settle(q)); log.append(commit(q)); active = True
            if not cosigned:             # nobody saw the order, so it is restored
                e = log.entries; e[-1], e[-2] = e[-2], e[-1]; log = log.replaced(e)
        elif attack == "lattice" and n == target:
            hsh = h(b"hostile")
            log.append(dict(kind="lattice", hash=hsh, approvals={"FIN": KEYS.sign("FIN", hsh)})); active = True
            shown = log.entries[-1]
            log.append(commit(q)); log.append(settle(q))
            if not cosigned:             # the change is used and never shown
                log = log.replaced([e for e in log.entries if e is not shown])
        else:
            log.append(commit(q)); log.append(settle(q))
        if attack == "split" and n == target:
            split = (len(log.entries) - 1, settle(q, h(b"forged"))); active = True
        if attack == "rewrite" and n == target + AUDIT:   # the record was audited before
            pos = 2 * target + 1
            log = log.replaced([settle(queries[target], h(b"forged")) if i == pos else e for i, e in enumerate(log.entries)])
            active = True
        if (n + 1) % AUDIT == 0:
            views = [log, log]
            if split:
                views[1] = log.replaced([split[1] if i == split[0] else e for i, e in enumerate(log.entries)])
            if any([audit(v, cosigned, k) for v, k in zip(views, kept)]) and active:
                start = target + AUDIT if attack == "rewrite" else target
                return n + 1 - start
    return None


def append_cost(queries, cosigned):
    ms = []
    for _ in range(5):
        log = Log(cosigned)
        for q in queries:
            t = time.perf_counter()
            log.append(dict(kind="settle", q=q["query"], claims=q["claims"], trace=q["trace"], advice=q["advice"]))
            ms.append(1000 * (time.perf_counter() - t))
    return round(statistics.mean(ms), 3)


def main():
    queries = json.load(open(os.path.join(R, "ledger_trace.json")))["queries"]
    targets = sorted(random.Random(20260902).sample(range(0, 300), 20))
    out = dict(targets=targets, audit_every=AUDIT, attacks={}, append_ms={})
    for v in ("signed", "retained", "cosigned"):
        honest = Log(v == "cosigned")
        for q in queries[:AUDIT]:
            honest.append(dict(kind="commit", q=q["query"])); honest.append(dict(kind="settle", q=q["query"]))
        assert not audit(honest, v == "cosigned"), "false alarm on an honest log"
        out["append_ms"][v] = append_cost(queries, v == "cosigned")
        for a in ("early", "lattice", "split", "rewrite"):
            d = [run(a, t, v, queries) for t in targets]
            hit = [x for x in d if x is not None]
            out["attacks"][f"{a}/{v}"] = dict(detected=f"{len(hit)}/20", answers_before_detection=round(statistics.mean(hit), 1) if hit else None)
            print(a, v, out["attacks"][f"{a}/{v}"], flush=True)
    json.dump(out, open(os.path.join(R, "signed_logs.json"), "w"), indent=1)
    print(out["append_ms"])


if __name__ == "__main__":
    main()
