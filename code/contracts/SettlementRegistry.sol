// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.20;

interface ILattice {
    function currentVersion() external view returns (uint256);
}

/// @title SettlementRegistry
/// @notice Registers the key of each department, anchors departmental epoch
/// roots, seals an epoch once its cross department commitment is written and
/// binds each settlement to served contexts that were committed beforehand.
/// Every record is written once.
/// @dev The contract has not been audited.
contract SettlementRegistry {
    enum Outcome { Settled, Partial, Escalated }

    struct Settlement {
        bytes32 claimSetHash;
        bytes32 ruleTraceHash;
        bytes32 adviceHash;
        uint64 latticeVersion;
        uint64 settledAt;
        Outcome outcome;
    }

    address public immutable authority;    // the reconciliation service
    ILattice public immutable lattice;
    mapping(address => bool) public department;
    mapping(uint256 => mapping(address => bytes32)) public epochRoot;
    mapping(uint256 => bytes32) public crossCommitment;    // non zero is sealed
    mapping(bytes32 => mapping(address => bytes32)) public servedRootOf;
    mapping(bytes32 => Settlement) private settlements;

    event DepartmentRegistered(address indexed department);
    event EpochAnchored(uint256 indexed epoch, address indexed department, bytes32 root);
    event EpochSealed(uint256 indexed epoch, bytes32 commitment);
    event ContextCommitted(bytes32 indexed queryId, address indexed department, bytes32 servedRoot);
    event Settled(bytes32 indexed queryId, Outcome outcome, uint64 latticeVersion, bytes32 adviceHash);

    error NotAuthority();
    error NotDepartment();
    error EpochIsSealed();
    error RootMissing();
    error AlreadyCommitted();
    error ContextMissing();
    error AlreadySettled();
    error StaleLattice();

    constructor(address lattice_) {
        authority = msg.sender;
        lattice = ILattice(lattice_);
    }

    modifier onlyAuthority() {
        if (msg.sender != authority) revert NotAuthority();
        _;
    }

    modifier onlyDepartment() {
        if (!department[msg.sender]) revert NotDepartment();
        _;
    }

    function registerDepartment(address d) external onlyAuthority {
        department[d] = true;
        emit DepartmentRegistered(d);
    }

    /// @notice Anchor the root of one department for one open epoch, once.
    function anchorEpoch(uint256 epoch, bytes32 root) external onlyDepartment {
        if (crossCommitment[epoch] != bytes32(0)) revert EpochIsSealed();
        if (epochRoot[epoch][msg.sender] != bytes32(0)) revert AlreadyCommitted();
        epochRoot[epoch][msg.sender] = root;
        emit EpochAnchored(epoch, msg.sender, root);
    }

    /// @notice Write the cross department commitment, which seals the epoch.
    function sealEpoch(uint256 epoch, bytes32 commitment) external onlyAuthority {
        if (crossCommitment[epoch] != bytes32(0)) revert EpochIsSealed();
        if (commitment == bytes32(0)) revert RootMissing();
        crossCommitment[epoch] = commitment;
        emit EpochSealed(epoch, commitment);
    }

    /// @notice Commit what a department was served, before it drafts, once.
    function commitContext(bytes32 queryId, bytes32 servedRoot) external onlyDepartment {
        if (servedRootOf[queryId][msg.sender] != bytes32(0)) revert AlreadyCommitted();
        servedRootOf[queryId][msg.sender] = servedRoot;
        emit ContextCommitted(queryId, msg.sender, servedRoot);
    }

    /// @notice Record a settlement under the lattice version in force. Reverts
    /// unless every named department committed its served context first.
    function settle(bytes32 queryId, address[] calldata departments,
                    bytes32 claimSetHash, bytes32 ruleTraceHash,
                    bytes32 adviceHash, uint64 latticeVersion, Outcome outcome)
        external onlyAuthority
    {
        if (settlements[queryId].settledAt != 0) revert AlreadySettled();
        if (latticeVersion == 0 || latticeVersion != lattice.currentVersion()) revert StaleLattice();
        if (departments.length == 0) revert ContextMissing();
        for (uint256 i = 0; i < departments.length; i++) {
            if (servedRootOf[queryId][departments[i]] == bytes32(0)) revert ContextMissing();
        }
        settlements[queryId] = Settlement(claimSetHash, ruleTraceHash, adviceHash,
                                          latticeVersion, uint64(block.timestamp), outcome);
        emit Settled(queryId, outcome, latticeVersion, adviceHash);
    }

    function settlementOf(bytes32 queryId) external view returns (Settlement memory) {
        return settlements[queryId];
    }

    /// @notice A citation is admissible only if the artefact lies under the
    /// root committed for that department before drafting. Leaves and nodes
    /// use SHA-256 with the domain prefixes of code/ledger.py.
    function citationAdmissible(bytes32 queryId, address dept, bytes32 leaf,
                                bytes32[] calldata proof, bool[] calldata siblingOnLeft)
        external view returns (bool)
    {
        bytes32 root = servedRootOf[queryId][dept];
        if (root == bytes32(0)) revert ContextMissing();
        bytes32 cur = leaf;
        for (uint256 i = 0; i < proof.length; i++) {
            cur = siblingOnLeft[i]
                ? sha256(abi.encodePacked(bytes1(0x01), proof[i], cur))
                : sha256(abi.encodePacked(bytes1(0x01), cur, proof[i]));
        }
        return cur == root;
    }
}
