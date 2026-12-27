// Four geth sealers under Clique with a two second period on one host.
// Usage: GETH=/path/to/geth-1.13.15 node run_geth.js
// Writes results/ledger_geth.json.
const { spawn, execFileSync } = require("child_process"), fs = require("fs"), os = require("os"), path = require("path");
const C = require("./common"), GETH = process.env.GETH || "geth", CHAIN = 20260902, N = 4;
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "brain-geth-")), procs = [];
const rpcTo = (port) => { let n = 0; return async (method, params) => {
  const r = await (await fetch(`http://127.0.0.1:${port}`, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++n, method, params }) })).json();
  if (r.error) throw new Error(method + ": " + r.error.message); return r.result; }; };
const stop = () => procs.forEach((p) => p.kill("SIGKILL"));
process.on("exit", stop);
async function start() {
  const sealers = [...Array(N)].map((_, i) => C.key("sealer" + i)).sort((a, b) => (a.address.toLowerCase() < b.address.toLowerCase() ? -1 : 1));
  const alloc = {};
  for (const w of [C.authority, C.outsider, ...Object.values(C.depts), ...sealers]) alloc[w.address] = { balance: "0x3635c9adc5dea00000" };
  const zero = Object.fromEntries(["homesteadBlock", "eip150Block", "eip155Block", "eip158Block", "byzantiumBlock", "constantinopleBlock", "petersburgBlock", "istanbulBlock", "berlinBlock", "londonBlock"].map((k) => [k, 0]));
  fs.writeFileSync(path.join(dir, "genesis.json"), JSON.stringify({ config: { chainId: CHAIN, ...zero, clique: { period: 2, epoch: 30000 } },
    difficulty: "1", gasLimit: "30000000", extradata: "0x" + "00".repeat(32) + sealers.map((s) => s.address.slice(2)).join("") + "00".repeat(65), alloc }));
  fs.writeFileSync(path.join(dir, "pw"), "x");
  const rpcs = [];
  for (let i = 0; i < N; i++) {
    const dd = path.join(dir, "n" + i), kf = path.join(dir, "k" + i);
    fs.writeFileSync(kf, sealers[i].privateKey.slice(2));
    execFileSync(GETH, ["--datadir", dd, "init", path.join(dir, "genesis.json")], { stdio: "ignore" });
    execFileSync(GETH, ["--datadir", dd, "account", "import", "--password", path.join(dir, "pw"), kf], { stdio: "ignore" });
    const log = fs.openSync(path.join(dir, `n${i}.log`), "w");
    procs.push(spawn(GETH, ["--datadir", dd, "--networkid", CHAIN, "--port", 31300 + i, "--authrpc.port", 8650 + i, "--http", "--http.port", 8745 + i,
      "--http.api", "eth,net,admin,miner,clique,txpool", "--nodiscover", "--ipcdisable", "--syncmode", "full", "--gcmode", "archive", "--mine", "--miner.etherbase", sealers[i].address,
      "--miner.gaslimit", "30000000", "--unlock", sealers[i].address, "--password", path.join(dir, "pw"), "--allow-insecure-unlock",
      "--txpool.accountslots", "4096", "--txpool.accountqueue", "4096", "--txpool.globalslots", "16384"].map(String), { stdio: ["ignore", log, log] }));
    rpcs.push(rpcTo(8745 + i));
  }
  for (const r of rpcs) for (let t = 0; ; t++) { try { await r("eth_blockNumber", []); break; } catch (e) { if (t > 60) throw e; await C.sleep(500); } }
  const enodes = await Promise.all(rpcs.map(async (r) => (await r("admin_nodeInfo", [])).enode.replace(/@.*?:/, "@127.0.0.1:")));
  for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) if (i !== j) await rpcs[i]("admin_addPeer", [enodes[j]]);
  for (let t = 0; ; t++) { const p = await Promise.all(rpcs.map((r) => r("net_peerCount", []))); if (p.every((x) => Number(x) === N - 1)) break; if (t > 60) throw new Error("peers " + p); await C.sleep(500); }
  return rpcs;
}
(async () => {
  const rpcs = await start(), art = C.compile("paris"), ch = new C.Chain(rpcs, CHAIN, art), Q = C.trace.queries;
  await ch.deploy();
  const out = { client: "geth 1.13.15", consensus: "Clique", sealers: N, period_s: 2, evm: "paris", hosts: 1 };
  const single = [];
  for (let i = 0; i < 40; i++) { await C.sleep((i * 370) % 2000); single.push(await ch.query(Q[i], "single", true)); }
  out.single_query = { ...C.lat(single.map((x) => x.ms)), note: "until the settlement is visible on all four nodes" };
  const b = await ch.burst("burst");
  const used = [];
  for (let n = b.first - 2; n <= b.last; n++) { const x = await ch.rpc("eth_getBlockByNumber", ["0x" + n.toString(16), false]); used.push(Number(x.gasUsed) / Number(x.gasLimit)); }
  delete b.first; delete b.last;
  out.burst_400 = { ...b, fullest_block: +Math.max(...used).toFixed(2) };

  // four attacks by the operator, twenty targets each
  const T = Q.slice(100, 120), h32 = C.id("forged"), hit = { settlement_before_commitment: 0, lattice_change_without_quorum: 0, split_view: 0, rewrite_of_settled_record: 0 };
  const rec = async (q, tag, i) => JSON.stringify((await ch.call(ch.S, ch.reg, "settlementOf", [ch.qid(q, tag)], i))[0].map(String));
  for (const [i, q] of T.entries()) {
    if (!(await ch.tx(C.authority, ch.reg, ch.settleData(q, "early"))).ok) hit.settlement_before_commitment++;
    const t = C.trace.types[i % 25], me = C.depts[C.D.find((d) => d !== t.owner)], own = async () => (await ch.call(ch.L, ch.lat, "ownerOf", [C.id(t.name)]))[0], was = await own();
    await ch.l(me, "setTypeRule", [C.id(t.name), me.address, h32, true]);
    await ch.l(me, "approve", (await ch.call(ch.L, ch.lat, "draftHash", [])).toArray());
    if ((await own()) === was && (await ch.call(ch.L, ch.lat, "currentVersion", []))[0] === 1n) hit.lattice_change_without_quorum++;
    // two conflicting settlements of one query are handed to two different sealers
    const v = "split"; await Promise.all(Object.entries(q.served).map(([d, r]) => ch.s(C.depts[d], "commitContext", [ch.qid(q, v), "0x" + r])));
    const pair = await Promise.all([ch.send(C.authority, ch.reg, ch.settleData(q, v)), ch.send(C.authority, ch.reg, ch.settleData(q, v, { advice: h32 }))]);
    const res = await Promise.all(pair.map((h) => ch.receipt(h, true))), views = await Promise.all(rpcs.map((_, k) => rec(q, v, k)));
    if (res.filter((r) => r.ok).length === 1 && new Set(views).size === 1) hit.split_view++;
    const old = await rec(q, "burst", 0);
    if (!(await ch.tx(C.authority, ch.reg, ch.settleData(q, "burst", { advice: h32 }))).ok && (await rec(q, "burst", 0)) === old) hit.rewrite_of_settled_record++;
  }
  out.attacks_prevented = Object.fromEntries(Object.entries(hit).map(([k, v]) => [k, `${v}/20`]));
  let same = 0;
  for (const q of Q) same += new Set(await Promise.all(rpcs.map((_, i) => rec(q, "burst", i)))).size === 1 ? 1 : 0;
  out.records_identical_on_all_nodes = `${same}/400`;

  // the sealer held by the operator stops sealing
  await rpcs[N - 1]("miner_stop", []); ch.live = [0, 1, 2];
  const w = []; for (const q of T) w.push(await ch.query(q, "withheld", true));
  out.one_sealer_stopped = { settled: `${w.length}/20`, ...C.lat(w.map((x) => x.ms)) };
  C.save("ledger_geth.json", out);
  stop(); fs.rmSync(dir, { recursive: true, force: true }); process.exit(0);
})().catch((e) => { console.error(e, "logs in", dir); stop(); process.exit(1); });
