// Single node run: gas from receipts, write time violations and latency under
// interval mining. Writes results/ledger_hardhat.json.
process.env.HARDHAT_CONFIG = require("path").join(__dirname, "hardhat.config.js");
const hre = require("hardhat"), C = require("./common");
async function fresh() {
  const p = hre.network.provider;
  await p.request({ method: "hardhat_reset", params: [] });
  await p.request({ method: "evm_setAutomine", params: [true] });
  for (const w of [C.authority, C.outsider, ...Object.values(C.depts)])
    await p.request({ method: "hardhat_setBalance", params: [w.address, "0x3635c9adc5dea00000"] });
  const ch = new C.Chain([(method, params) => p.request({ method, params })], 31337, C.compile("shanghai"));
  await ch.deploy();
  return ch;
}
(async () => {
  let ch = await fresh();
  const out = { network: "Hardhat Network 2.22.17", hardfork: "shanghai", solc: "0.8.20", optimizer_runs: 200 };
  const rows = [];
  for (const q of C.trace.queries) rows.push({ q, ...(await ch.query(q)) });
  const g = ch.gas, sum = (a) => a.reduce((x, y) => x + y, 0), epochs = C.trace.epochs.map((_, i) => sum(g.root.slice(i * 5, i * 5 + 5)) + g.commitment[i]);
  out.gas = { key_registration: C.stat(g.key), type_rule: C.stat(g.rule), precedence_chain: C.stat(g.chain), approval: C.stat(g.approval),
    lattice_total: sum(g.rule) + sum(g.chain) + sum(g.approval), epoch_root: C.stat(g.root), cross_commitment: C.stat(g.commitment), epoch_total: C.stat(epochs),
    context_commitment: C.stat(rows.flatMap((r) => r.commits)), settlement: C.stat(rows.map((r) => r.settle)), query_total: C.stat(rows.map((r) => r.settle + sum(r.commits))) };
  out.settlement_by_departments = {};
  for (const n of [1, 2, 3, 4, 5]) { const x = rows.filter((r) => r.commits.length === n); if (x.length) out.settlement_by_departments[n] = C.stat(x.map((r) => r.settle)); }
  out.departments_routed_mean = +C.mean(rows.map((r) => r.commits.length)).toFixed(2);
  out.queries_per_30M_block = Math.floor(3e7 / out.gas.query_total.mean);

  // every attempt must be reverted by the contracts
  const q = C.trace.queries[0], h32 = C.id("x"), a = C.depts[C.D[0]], rule = [C.id(C.trace.types[0].name), a.address, h32, true];
  const enc = (f, x) => ch.S.encodeFunctionData(f, x);
  const attempts = {
    context_commitment_unregistered_key: [C.outsider, ch.reg, enc("commitContext", [h32, h32])],
    epoch_root_unregistered_key: [C.outsider, ch.reg, enc("anchorEpoch", [999, h32])],
    settlement_without_context: [C.authority, ch.reg, ch.settleData(q, "never-committed")],
    second_settlement: [C.authority, ch.reg, ch.settleData(q, "", { advice: h32 })],
    type_rule_non_registrar: [C.outsider, ch.lat, ch.L.encodeFunctionData("setTypeRule", rule)],
    rewrite_sealed_epoch: [a, ch.reg, enc("anchorEpoch", [C.trace.epochs[0].epoch, h32])],
    context_commitment_rewrite: [C.depts[Object.keys(q.served)[0]], ch.reg, enc("commitContext", [ch.qid(q), h32])],
    settlement_by_non_authority: [C.outsider, ch.reg, ch.settleData(C.trace.queries[1], "")],
  };
  out.violations = {};
  for (const [k, v] of Object.entries(attempts)) out.violations[k] = (await ch.tx(...v)).ok ? "ACCEPTED" : "reverted";
  // one registrar stages and approves a hostile rule alone
  const before = (await ch.call(ch.L, ch.lat, "ownerOf", [rule[0]]))[0];
  const hostile = C.depts[C.D.find((d) => C.depts[d].address !== before)];
  await ch.l(hostile, "setTypeRule", [rule[0], hostile.address, h32, true]);
  await ch.l(hostile, "approve", (await ch.call(ch.L, ch.lat, "draftHash", [])).toArray());
  const after = (await ch.call(ch.L, ch.lat, "ownerOf", [rule[0]]))[0];
  out.violations.lattice_change_by_one_registrar = after === before && (await ch.call(ch.L, ch.lat, "currentVersion", []))[0] === 1n ? "no effect" : "ACCEPTED";

  let ok = 0;   // inclusion proofs exported from the Python ledger
  for (const r of C.trace.queries) ok += (await ch.call(ch.S, ch.reg, "citationAdmissible",
    [ch.qid(r), C.depts[r.proof.dept].address, "0x" + r.proof.leaf, r.proof.siblings.map((s) => "0x" + s), r.proof.left]))[0] ? 1 : 0;
  out.citations_admitted = `${ok}/${C.trace.queries.length}`;

  out.latency = {};
  for (const period of [1, 2]) {
    ch = await fresh();
    await hre.network.provider.request({ method: "evm_setAutomine", params: [false] });
    await hre.network.provider.request({ method: "evm_setIntervalMining", params: [period * 1000] });
    out.latency[period + "s"] = await ch.burst("burst");
  }
  C.save("ledger_hardhat.json", out);
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
