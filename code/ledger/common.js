// Shared by both ledger runs: compilation, keys, transactions and the workload.
const fs = require("fs"), path = require("path"), solc = require("solc");
const { Wallet, Interface, AbiCoder, id, keccak256, toUtf8Bytes, ContractFactory } = require("ethers");
const ROOT = path.join(__dirname, "..", "..");
const trace = JSON.parse(fs.readFileSync(path.join(ROOT, "results", "ledger_trace.json")));
const GAS_PRICE = 10n ** 10n, sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const key = (n) => new Wallet(keccak256(toUtf8Bytes("brain-ledger-" + n)));
const authority = key("authority"), outsider = key("outsider");
const depts = Object.fromEntries(trace.departments.map((d) => [d, key(d)]));
const D = trace.departments;

function compile(evmVersion) {
  const sources = {};
  for (const f of ["AuthorityLattice", "SettlementRegistry"])
    sources[f + ".sol"] = { content: fs.readFileSync(path.join(__dirname, "..", "contracts", f + ".sol"), "utf8") };
  const out = JSON.parse(solc.compile(JSON.stringify({ language: "Solidity", sources, settings: {
    evmVersion, optimizer: { enabled: true, runs: 200 }, outputSelection: { "*": { "*": ["abi", "evm.bytecode.object"] } } } })));
  const bad = (out.errors || []).filter((e) => e.severity === "error");
  if (bad.length) throw new Error(bad.map((e) => e.formattedMessage).join("\n"));
  const g = (n) => ({ abi: out.contracts[n + ".sol"][n].abi, bin: "0x" + out.contracts[n + ".sol"][n].evm.bytecode.object });
  return { L: g("AuthorityLattice"), S: g("SettlementRegistry") };
}

// One or more RPC endpoints. Transactions are sent round robin and receipts
// are awaited on every endpoint in `watch`, which covers propagation.
class Chain {
  constructor(rpcs, chainId, art) {
    Object.assign(this, { rpcs, chainId, nonces: {}, turn: 0, art });
    this.L = new Interface(art.L.abi); this.S = new Interface(art.S.abi);
  }
  rpc(m, p = [], i = 0) { return this.rpcs[i](m, p); }
  async send(w, to, data, gas = 600000) {
    // reserve the nonce before any await, since many queries are in flight
    if (this.nonces[w.address] === undefined) this.nonces[w.address] = 0;
    const nonce = this.nonces[w.address]++;
    const raw = await w.signTransaction({ type: 0, to, data, nonce, gasLimit: gas, gasPrice: GAS_PRICE, chainId: this.chainId });
    const i = this.live ? this.live[this.turn++ % this.live.length] : this.turn++ % this.rpcs.length;
    await this.rpc("eth_sendRawTransaction", [raw], i);
    return keccak256(raw);
  }
  async receipt(hash, all = false) {
    const idx = all ? this.rpcs.map((_, i) => i) : [0];
    const got = await Promise.all(idx.map(async (i) => {
      for (;;) { const r = await this.rpc("eth_getTransactionReceipt", [hash], i); if (r) return r; await sleep(all ? 40 : 60); }
    }));
    return { ok: BigInt(got[0].status) === 1n, gas: Number(BigInt(got[0].gasUsed)), block: Number(BigInt(got[0].blockNumber)), addr: got[0].contractAddress };
  }
  async tx(w, to, data, gas) { return this.receipt(await this.send(w, to, data, gas)); }
  async call(iface, to, fn, args, i = 0) {
    return iface.decodeFunctionResult(fn, await this.rpc("eth_call", [{ to, data: iface.encodeFunctionData(fn, args) }, "latest"], i));
  }
  l(w, fn, args) { return this.tx(w, this.lat, this.L.encodeFunctionData(fn, args)); }
  s(w, fn, args) { return this.tx(w, this.reg, this.S.encodeFunctionData(fn, args)); }
  must(r, what) { if (!r.ok) throw new Error(what + " was reverted"); return r; }

  async deploy() {
    const f = (a) => new ContractFactory(a.abi, a.bin);
    const regs = D.map((d) => depts[d].address);
    let t = await f(this.art.L).getDeployTransaction(regs, 3);
    this.lat = this.must(await this.tx(authority, null, t.data, 5000000), "lattice deployment").addr;
    t = await f(this.art.S).getDeployTransaction(this.lat);
    this.reg = this.must(await this.tx(authority, null, t.data, 5000000), "registry deployment").addr;
    this.gas = { key: [], rule: [], chain: [], approval: [], root: [], commitment: [] };
    for (const d of D) this.gas.key.push(this.must(await this.s(authority, "registerDepartment", [depts[d].address]), "key").gas);
    for (const t of trace.types) this.gas.rule.push(this.must(await this.l(depts[D[0]], "setTypeRule",
      [id(t.name), depts[t.owner].address, "0x" + t.consulted, t.mandatory]), "rule").gas);
    for (const p of trace.precedence) this.gas.chain.push(this.must(await this.l(depts[D[0]], "setPrecedence", [id(p.subject), "0x" + p.chain]), "chain").gas);
    const [h] = await this.call(this.L, this.lat, "draftHash", []);
    for (const d of D.slice(0, 3)) this.gas.approval.push(this.must(await this.l(depts[d], "approve", [h]), "approval").gas);
    for (const e of trace.epochs) {
      for (const d of D) this.gas.root.push(this.must(await this.s(depts[d], "anchorEpoch", [e.epoch, "0x" + e.roots[d]]), "root").gas);
      this.gas.commitment.push(this.must(await this.s(authority, "sealEpoch", [e.epoch, "0x" + e.commitment]), "seal").gas);
    }
  }
  qid(q, tag = "") { return id(tag + q.query); }
  settleData(q, tag, over = {}) {
    return this.S.encodeFunctionData("settle", [this.qid(q, tag), Object.keys(q.served).map((d) => depts[d].address),
      "0x" + q.claims, "0x" + q.trace, over.advice || "0x" + q.advice, over.version || 1, q.outcome]);
  }
  // Commits every served context, waits for them to be mined, then settles.
  async query(q, tag = "", all = false) {
    const t0 = performance.now();
    const hs = await Promise.all(Object.entries(q.served).map(([d, r]) =>
      this.send(depts[d], this.reg, this.S.encodeFunctionData("commitContext", [this.qid(q, tag), "0x" + r]))));
    const c = await Promise.all(hs.map((h) => this.receipt(h)));
    c.forEach((r) => this.must(r, "commit"));
    const s = this.must(await this.receipt(await this.send(authority, this.reg, this.settleData(q, tag)), all), "settle");
    return { ms: performance.now() - t0, commits: c.map((r) => r.gas), settle: s.gas, block: s.block };
  }
  async burst(tag) {
    const t0 = performance.now();
    const r = await Promise.all(trace.queries.map((q) => this.query(q, tag)));
    return { ...lat(r.map((x) => x.ms)), throughput_qps: +(r.length / ((performance.now() - t0) / 1000)).toFixed(1),
      settle_gas: stat(r.map((x) => x.settle)).mean, first: Math.min(...r.map((x) => x.block)), last: Math.max(...r.map((x) => x.block)) };
  }
}
const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;
const stat = (a) => ({ mean: Math.round(mean(a)), max: Math.max(...a), n: a.length });
const lat = (ms) => { const s = [...ms].sort((a, b) => a - b); return { mean_s: +(mean(ms) / 1000).toFixed(2),
  p95_s: +(s[Math.ceil(0.95 * s.length) - 1] / 1000).toFixed(2), n: ms.length }; };
const save = (name, o) => { fs.writeFileSync(path.join(ROOT, "results", name), JSON.stringify(o, null, 1)); console.log(JSON.stringify(o, null, 1)); };
module.exports = { trace, compile, Chain, key, authority, outsider, depts, D, id, sleep, stat, lat, mean, save, ROOT };
