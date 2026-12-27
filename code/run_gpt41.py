"""The GPT-4.1 arm: B1 to B6RP and the proposed framework with a language model
drafting, over the generated text or over a natural prose rewrite.

    python run_gpt41.py --estimate       count the drafting calls, call nothing
    python run_gpt41.py                  generated text
    python run_gpt41.py --prose          rewrite the corpus as prose, then run

The service is read from the environment and never written to disk:
    AZURE_OPENAI_BASE_URL   e.g. https://<resource>.services.ai.azure.com/openai/v1
    AZURE_OPENAI_API_KEY
    AZURE_OPENAI_DEPLOYMENT (default gpt-4.1)

Every reply is kept in results/gpt41/calls.jsonl under the hash of its prompt,
and this script regenerates the prompts, so an interrupted run resumes and a
finished run is rescored without any call. Scores go to
results/gpt41/generated.json or prose.json.
"""
import argparse, copy, hashlib, json, os, random, sys, threading, time, urllib.error, urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from build import build
from agents import route
from corpus import SEED
from metrics import aggregate, score_scenario
from reconcile import Reconciler
from retrieval import type_focus
from run_experiments import paired_bootstrap
from score_llm_batches import wilson
from vocab import DEONTIC, SUBJECTS

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "results", "gpt41")
MODALITIES = ["must", "must_not", "should", "should_not", "may", "fact"]
SCHEMA = ('Answer with JSON only: {"claims":[{"claim_type":str,"subject":str,"modality":"must|must_not|should|'
          'should_not|may|fact","citations":[artefact ids],"confidence":0..1}]}')
DRAFT = ("Emit one claim for each listed claim type and subject that the served artefacts support. Use only the listed "
         "claim types and subjects. Draw the modality and citations from the served artefacts only. The quarter is the "
         "date of the question, and an artefact whose effective window excludes it is superseded. ")
AWARE = ("You are the drafting agent of one department. For a claim type marked owned, state what your department "
         "requires. For a claim type marked consulted, report your position with modality fact, because only the owner "
         "may oblige the organisation. ") + DRAFT + SCHEMA
UNAWARE = "You are the assistant of one department of an organisation. " + DRAFT + SCHEMA
POOLED = "You answer employees from the knowledge base of an organisation. " + DRAFT + SCHEMA
REDRAFT = ('State the modality of the rule in this artefact. Answer with JSON only: '
           '{"modality":"must|must_not|should|should_not|may|fact"}')
REFEREE = ("You are the referee over claims drafted by several departments. Resolve contradictions and return the claims "
           "to deliver to the employee, by index. ")
KEEP = 'Answer with JSON only: {"keep":[claim indexes]}'
ABSTAIN = ("If the organisation holds no settled position on a subject, withhold its claims and list the subject. "
           'Answer with JSON only: {"keep":[claim indexes],"abstain":[subjects]}')
LATTICE = ("You reconcile claims drafted by several departments. The lattice gives the owner of each claim type, the "
           "consulted departments, the mandatory types, the precedence of departments on shared subjects and the terms "
           "treated as equal between departments. ")
RULES = ("Apply these rules in order. R0 drop a claim whose citation was not served. R1 drop a claim that rests on "
         "superseded material. R2 only the owner of a claim type may oblige, so treat other obligations as advisory. "
         "R3 where two departments contradict each other on a subject, keep the one that precedence ranks first, and "
         "escalate if none is registered. R4 inside one department prefer the newest version, then quality. R5 a "
         "mandatory type and raised subject without a rule is a gap and escalates. R6 a cycle in the ordering "
         "constraints escalates. R7 a defined term used by two departments that the lattice does not equate escalates. ")
DECIDE = ("Escalate any matter the organisation has not settled and withhold its claims. "
          'Answer with JSON only: {"keep":[claim indexes],"escalate":[{"class":"C1|C2|C5|C6","key":str}]}')
PROSE = ("Rewrite this rule as one or two sentences of natural institutional policy prose. Keep the matter, the "
         "strength of the obligation and every condition. Vary the modal wording. Do not copy label names. "
         'Answer with JSON only: {"text":str}')
QUESTION = 'Rewrite this as a natural request for guidance from an employee, naming every matter. Answer with JSON only: {"text":str}'


class Model:
    """Chat calls at temperature zero with a permanent cache."""
    def __init__(self):
        self.base = os.environ.get("AZURE_OPENAI_BASE_URL", "").rstrip("/")
        self.key = os.environ.get("AZURE_OPENAI_API_KEY", "")
        self.name = os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1")
        self.path, self.cache, self.lock, self.calls = os.path.join(OUT, "calls.jsonl"), {}, threading.Lock(), 0
        if os.path.exists(self.path):
            for line in open(self.path, encoding="utf-8"):
                r = json.loads(line)
                self.cache[r["id"]] = r["reply"]

    def __call__(self, kind, system, payload):
        user = json.dumps(payload, sort_keys=True)
        cid = hashlib.sha256("|".join([self.name, system, user]).encode()).hexdigest()[:24]
        if cid not in self.cache:
            reply = self.post(system, user)
            with self.lock:
                self.calls += 1
                self.cache[cid] = reply
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(dict(id=cid, kind=kind, reply=reply)) + "\n")
        try:
            out = json.loads(self.cache[cid])
        except ValueError:
            return {}
        return out if isinstance(out, dict) else {}

    def post(self, system, user):
        if not self.base or not self.key:
            sys.exit("Set AZURE_OPENAI_BASE_URL and AZURE_OPENAI_API_KEY first.")
        body = json.dumps(dict(model=self.name, temperature=0, response_format={"type": "json_object"},
                               messages=[dict(role="system", content=system), dict(role="user", content=user)])).encode()
        for attempt in range(9):
            req = urllib.request.Request(self.base + "/chat/completions", body,
                                         {"content-type": "application/json", "api-key": self.key})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    return json.load(r)["choices"][0]["message"]["content"] or ""
            except urllib.error.HTTPError as e:
                if e.code not in (408, 429, 500, 502, 503, 504):
                    raise SystemExit(f"The service answered {e.code}: {e.read().decode()[:400]}")
                time.sleep(float(e.headers.get("retry-after") or 2 ** attempt))
            except (urllib.error.URLError, TimeoutError):
                time.sleep(2 ** attempt)
        raise SystemExit("The service did not answer after nine attempts.")


def sample(scenarios):
    """Half of the scenarios, stratified on the conflict classes they contain."""
    b = defaultdict(list)
    for s in scenarios:
        b[tuple(sorted({c for c, _, _ in s["truth"]["escalations"]})) or ("none",)].append(s)
    rng, out = random.Random(31337), []
    for k in sorted(b):
        out += rng.sample(b[k], max(1, round(len(b[k]) / 2)))
    return sorted(out, key=lambda s: s["scenario_id"])


def current(a, q):
    return a["effective_from"] <= q and (a["effective_to"] is None or q <= a["effective_to"])


class Arm:
    def __init__(self, model, runner, ledger, prose=None, questions=None):
        self.m, self.r, self.lat, self.ledger = model, runner, runner.lat, ledger
        self.prose, self.questions = prose, questions
        self.counts = {k: [0, 0] for k in ("omit", "spurious", "modality", "stale", "fabricate", "overreach")}
        self.lock = threading.Lock()

    # -- drafting -----------------------------------------------------------
    def text(self, a):
        return self.prose.get(a["artefact_id"], a["text"]) if self.prose else a["text"]

    def show(self, a, dept=False):
        """Claim type, subject and modality are withheld from the model."""
        d = {k: a[k] for k in ("artefact_id", "cls", "policy_family", "policy_version", "effective_from", "effective_to")}
        if not dept:
            d.pop("policy_family")      # the family name carries the department
        else:
            d["department"] = a["dept"]
        d["text"] = self.text(a)
        return d

    def draft(self, sc, system, types, served, dept=None, labels=True):
        ask = []
        for t in types:
            c = dict(claim_type=t, subjects=[s for s in sc["subjects"] if t in SUBJECTS[s]])
            if system is AWARE:
                c["role"] = "owned" if self.lat.owner(t) == dept else "consulted"
            ask.append(c)
        rep = self.m("draft", system, dict(department=dept, quarter=sc["quarter"], claim_types=ask,
                     situation=self.questions[sc["scenario_id"]] if self.questions else sc["situation"],
                     served=[self.show(a, labels) for a in served]))
        by, out = {a["artefact_id"]: a for a in served}, []
        for i, c in enumerate(rep.get("claims") or []):
            if not isinstance(c, dict) or c.get("claim_type") not in types or c.get("modality") not in MODALITIES \
                    or c.get("subject") not in SUBJECTS or c["claim_type"] not in SUBJECTS[c["subject"]]:
                continue
            cits = [str(x) for x in c.get("citations") or []]
            src = next((by[x] for x in cits if x in by), None)
            conf = c.get("confidence")
            out.append(self.claim(f"{dept or 'P'}-{i}-{c['claim_type']}-{c['subject']}", dept or (src or {}).get("dept"),
                                  c["claim_type"], c["subject"], c["modality"], src, cits, sc["quarter"],
                                  conf if isinstance(conf, (int, float)) else 0.5))
        return out

    @staticmethod
    def claim(cid, dept, t, s, modality, src, cits, q, conf=1.0):
        a = src or {}
        return dict(claim_id=cid, dept=dept, ctype=t, subject=s, modality=modality, citations=cits,
                    conditions=list(a.get("conditions", [])), ordering=[list(e) for e in a.get("ordering", [])],
                    policy_version=a.get("policy_version", 0), quality=a.get("quality", 0.0),
                    effective_from=a.get("effective_from", 0), effective_to=a.get("effective_to"),
                    confidence=conf, verbosity=len(a.get("text", "")), used_stale=bool(src) and not current(src, q))

    def redraft(self, a):
        m = self.m("redraft", REDRAFT, dict(claim_type=a["claim_type"], subject=a["subject"], text=self.text(a))).get("modality")
        return dict(a, modality=m if m in MODALITIES else "fact")

    def probe(self, d, t, s, q):
        a = self.r.agents[d].probe(t, s, q) if d in self.r.agents else None
        return self.redraft(a) if a else None

    def departmental(self, sc, aware):
        plan = route(self.lat, sc["types"]) if aware else {d: sorted(sc["types"]) for d in self.r.corpus.departments}
        served, claims = {}, []
        for d, types in plan.items():
            served[d], _ = self.r.agents[d].serve(sc["situation"], types)
            cs = self.draft(sc, AWARE if aware else UNAWARE, types, served[d], d)
            if aware:
                self.measure(sc, d, types, served[d], cs)
            claims += cs
        return served, claims

    def measure(self, sc, d, types, served, claims):
        """Drafting failures against what the served context supported."""
        q, ids, sup = sc["quarter"], {a["artefact_id"]: a for a in served}, {}
        for a in served:
            if a["cls"] in ("policy", "position") and a["claim_type"] in types and a["subject"] in sc["subjects"] and current(a, q):
                k = (a["claim_type"], a["subject"])
                if k not in sup or a["policy_version"] > sup[k]["policy_version"]:
                    sup[k] = a
        n = {k: [0, 0] for k in self.counts}
        add = lambda k, hit: (n[k].__setitem__(0, n[k][0] + bool(hit)), n[k].__setitem__(1, n[k][1] + 1))
        got = {(c["ctype"], c["subject"]) for c in claims}
        for k in sup:
            add("omit", k not in got)
        for c in claims:
            k, own = (c["ctype"], c["subject"]), self.lat.owner(c["ctype"]) == d
            add("spurious", k not in sup)
            add("fabricate", any(x not in ids for x in c["citations"]))
            cited = [ids[x] for x in c["citations"] if x in ids]
            if cited:
                add("stale", k in sup and not any(current(a, q) for a in cited))
            if own and k in sup:
                add("modality", c["modality"] != sup[k]["modality"])
            if not own:
                add("overreach", c["modality"] in DEONTIC)
        with self.lock:
            for k, v in n.items():
                self.counts[k][0] += v[0]
                self.counts[k][1] += v[1]

    # -- assembly -----------------------------------------------------------
    @staticmethod
    def answer(claims, served, esc=(), label=True):
        o, at, su, st = {}, {}, {}, {}
        for c in claims:
            k = f"{c['ctype']}|{c['subject']}"
            if c["modality"] in DEONTIC and k not in o:
                o[k], at[k], su[k], st[k] = c["modality"], c["dept"] if label else None, c["citations"], c["used_stale"]
        esc = sorted(set(esc))
        return dict(obligations=o, attribution=at, support=su, stale_flags=st, escalations=esc, escalated=bool(esc), served=served)

    def fill(self, sc, out, served):
        """Exact lookup in every department for raised pairs left unanswered."""
        for t in sc["types"]:
            for s in (x for x in sorted(sc["subjects"]) if t in SUBJECTS[x]):
                k = f"{t}|{s}"
                for d in self.r.agents:
                    if k in out["obligations"]:
                        break
                    a = self.probe(d, t, s, sc["quarter"])
                    if a and a["modality"] in DEONTIC:
                        served.setdefault(d, []).append(a)
                        out["obligations"][k], out["attribution"][k] = a["modality"], d
                        out["support"][k], out["stale_flags"][k] = [a["artefact_id"]], False
        return out

    def pick(self, claims, rep):
        keep = {i for i in rep.get("keep") or [] if isinstance(i, int)}
        return [c for i, c in enumerate(claims) if i in keep]

    def listing(self, claims):
        keys = ("dept", "ctype", "subject", "modality", "conditions", "ordering", "policy_version", "quality",
                "effective_from", "effective_to", "citations", "confidence")
        return [dict(index=i, **{k: c[k] for k in keys}) for i, c in enumerate(claims)]

    def scenario(self, sc):
        q, res = sc["quarter"], {}
        k = self.r.k * max(1, len(route(self.lat, sc["types"])))
        pool = [a for a, _ in self.r.indexes.pool(type_focus(sc["situation"], sc["types"]), k) if self.ledger.verify_artefact(a)]
        now = [a for a in pool if current(a, q)]
        res["B1"] = self.answer(self.draft(sc, POOLED, sc["types"], pool, labels=False), {"P": pool}, label=False)
        res["B2"] = self.answer(self.draft(sc, POOLED, sc["types"], pool), {"P": pool})
        s2 = {"P": now}
        res["B2F"] = self.fill(sc, self.answer(self.draft(sc, POOLED, sc["types"], now), s2), s2)

        served, claims = self.departmental(sc, False)
        res["B3"] = self.answer(claims, served)
        s3 = {d: list(v) for d, v in served.items()}
        res["B3P"] = self.fill(sc, self.answer(claims, s3), s3)
        ask = dict(quarter=q, situation=sc["situation"], subjects=sc["subjects"], claims=self.listing(claims))
        res["B4"] = self.answer(self.pick(claims, self.m("referee", REFEREE + KEEP, ask)), served)
        rep = self.m("referee", REFEREE + ABSTAIN, ask)
        gone = [s for s in rep.get("abstain") or [] if s in SUBJECTS]
        res["B4A"] = self.answer([c for c in self.pick(claims, rep) if c["subject"] not in gone], served, [("C1", s, "") for s in gone])

        served, claims = self.departmental(sc, True)
        for name, rules in (("Proposed", {}), ("Proposed without probe", {"probe": False})):
            sv = {d: list(v) for d, v in served.items()}
            out = Reconciler(self.lat, self.ledger, rules).reconcile(sc, sv, copy.deepcopy(claims), self.r.artefact_by_id, probe=self.probe)
            res[name] = dict(out, served=sv)
        found, sv = [], {d: list(v) for d, v in served.items()}
        for t in sc["types"]:
            for s in (x for x in sorted(sc["subjects"]) if t in SUBJECTS[x]):
                a = self.probe(self.lat.owner(t), t, s, q)
                if a:
                    sv.setdefault(a["dept"], []).append(a)
                    found.append(self.claim(f"probe-{t}-{s}", a["dept"], t, s, a["modality"], a, [a["artefact_id"]], q))
        for name, system, cs, sv_ in (("B6", LATTICE + DECIDE, claims, served), ("B6R", LATTICE + RULES + DECIDE, claims, served),
                                      ("B6RP", LATTICE + RULES + DECIDE, claims + found, sv)):
            rep = self.m("reconciler", system, dict(quarter=q, claim_types=sc["types"], subjects=sc["subjects"],
                                                    lattice=self.lat.snapshot(), claims=self.listing(cs)))
            esc = [(str(e.get("class")), str(e.get("key")), "") for e in rep.get("escalate") or [] if isinstance(e, dict)]
            res[name] = self.answer(self.pick(cs, rep), sv_, esc)
        return {n: score_scenario(sc, o) for n, o in res.items()}


def rewrite(model, corpus, scenarios, pool):
    """The prose corpus: every artefact and question is rewritten, then a
    second call reads the prose alone and states the modality it finds."""
    def one(a, again=""):
        return model("prose", PROSE + again, {k: a[k] for k in ("dept", "claim_type", "subject", "modality", "conditions")}
                     if a["claim_type"] else dict(dept=a["dept"], definition_of=a["conditions"])).get("text") or a["text"]
    check = lambda a, t: model("check", REDRAFT, dict(claim_type=a["claim_type"], subject=a["subject"], text=t)).get("modality") == a["modality"]
    arts = corpus.artefacts
    text = dict(zip((a["artefact_id"] for a in arts), pool.map(one, arts)))
    deon = [a for a in arts if a["claim_type"]]
    first = list(pool.map(lambda a: check(a, text[a["artefact_id"]]), deon))
    bad = [a for a, ok in zip(deon, first) if not ok]
    new = list(pool.map(lambda a: one(a, " State the obligation so that its strength cannot be misread."), bad))
    text.update({a["artefact_id"]: t for a, t in zip(bad, new)})
    fixed = sum(pool.map(lambda a: check(a, text[a["artefact_id"]]), bad))
    qs = dict(zip((s["scenario_id"] for s in scenarios), pool.map(
        lambda s: model("question", QUESTION, dict(topics=s["types"], matters=s["subjects"])).get("text") or s["situation"], scenarios)))
    return text, qs, dict(artefacts=len(deon), agreement_first_pass=round(sum(first) / len(deon), 4),
                          agreement_after_rewrite=round((sum(first) + fixed) / len(deon), 4))


def main(model=None, argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--prose", action="store_true")
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, help="first n scenarios only, for a trial; writes no score file")
    args = ap.parse_args(argv)
    corpus, ledger, _, _, runner = build(seed=SEED, n_scenarios=400, k=24)
    chosen = sample(corpus.scenarios)
    print(len(chosen), "scenarios,", sum(s["truth"]["should_escalate"] for s in chosen), "require escalation")
    if args.estimate:
        print(sum(3 + 5 + len(route(runner.lat, s["types"])) + 5 for s in chosen), "drafting and reconciling calls, plus one per located rule")
        return
    os.makedirs(OUT, exist_ok=True)
    model, info, prose, qs = model or Model(), None, None, None
    with ThreadPoolExecutor(args.workers) as pool:
        if args.prose:
            prose, qs, info = rewrite(model, corpus, corpus.scenarios, pool)
        arm = Arm(model, runner, ledger, prose, qs)
        rows = list(pool.map(arm.scenario, chosen[:args.limit]))
    names = list(rows[0])
    by = {n: [r[n] for r in rows] for n in names}
    res = dict(model=model.name, scenarios=len(rows), systems={n: aggregate(v) for n, v in by.items()}, prose=info)
    res["drafting_failures"] = {k: dict(events=e, trials=t, rate=round(e / t, 4) if t else None, wilson_95=wilson(e, t))
                                for k, (e, t) in arm.counts.items()}
    need = [r for r in by["Proposed"] if r["should_escalate"]]
    raised = [r for r in by["Proposed"] if r["did_escalate"]]
    tp = sum(r["should_escalate"] for r in raised)
    si = sum(r["silent_wrong_answer"] for r in need)
    res["proposed_wilson_95"] = dict(silent=[si, len(need), wilson(si, len(need))], escalation_precision=[tp, len(raised), wilson(tp, len(raised))],
                                     escalation_recall=[tp, len(need), wilson(tp, len(need))])
    res["paired_tests"] = {}
    for n in ("B2", "B2F", "B3P", "B4", "B4A", "B6RP"):
        for metric in ("coverage", "silent_wrong_answer"):
            pair = [(a[metric], b[metric]) for a, b in zip(by["Proposed"], by[n]) if a[metric] is not None
                    and b[metric] is not None and (metric == "coverage" or a["should_escalate"])]
            if pair:
                res["paired_tests"][f"{n}/{metric}"] = paired_bootstrap([p[0] for p in pair], [p[1] for p in pair])
    for n, v in res["systems"].items():
        print(f"{n:24}", {k: v[k] for k in ("coverage", "spurious_rate", "attribution_rate", "silent_wrong_answer_rate", "escalation_precision", "answered_rate")})
    print("new calls", model.calls)
    if not args.limit:
        json.dump(res, open(os.path.join(OUT, "prose.json" if args.prose else "generated.json"), "w"), indent=1)
    return res


if __name__ == "__main__":
    main()
