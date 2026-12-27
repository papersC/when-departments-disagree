module.exports = {
  solidity: "0.8.20",
  networks: { hardhat: { hardfork: "shanghai", chainId: 31337, blockGasLimit: 30000000,
    throwOnTransactionFailures: false, throwOnCallFailures: false,
    allowBlocksWithSameTimestamp: true, mining: { auto: true, mempool: { order: "fifo" } } } },
};
