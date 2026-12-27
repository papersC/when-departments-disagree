// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.20;

/// @title AuthorityLattice
/// @notice The versioned allocation of mandate. Registrars stage type rules
/// and precedence chains into a draft. A running hash commits to every staged
/// entry, and the draft becomes the version in force only once a quorum of
/// registrars has approved that exact hash. Staging a further entry changes
/// the hash, which voids earlier approvals. No single registrar can therefore
/// change a rule that is in force.
/// @dev The contract has not been audited.
contract AuthorityLattice {
    struct TypeRule {
        address owner;          // the owning department's registered identity
        bool mandatory;
        bytes32 consultedHash;  // commitment to the consulted set
    }

    uint8 public immutable quorum;
    mapping(address => bool) public registrar;

    uint256 public currentVersion;              // 0 until the first quorum
    bytes32 public draftHash;                   // commits to the staged draft
    mapping(uint256 => bytes32) public latticeHash;
    mapping(uint256 => mapping(bytes32 => TypeRule)) private rules;
    mapping(uint256 => mapping(bytes32 => bytes32)) private precedence;
    mapping(uint256 => mapping(bytes32 => mapping(address => bool))) private approved;
    mapping(uint256 => mapping(bytes32 => uint8)) private approvals;

    event LatticeApproved(uint256 indexed version, bytes32 indexed hash, address indexed by);
    event LatticeRegistered(uint256 indexed version, bytes32 indexed hash);

    error NotRegistrar();
    error AlreadyApproved();
    error DraftMismatch();
    error BadQuorum();

    constructor(address[] memory registrars, uint8 q) {
        if (q == 0 || q > registrars.length) revert BadQuorum();
        quorum = q;
        for (uint256 i = 0; i < registrars.length; i++) {
            registrar[registrars[i]] = true;
        }
    }

    modifier onlyRegistrar() {
        if (!registrar[msg.sender]) revert NotRegistrar();
        _;
    }

    /// @notice Stage a type rule for the next version. It has no effect on
    /// the version in force.
    function setTypeRule(bytes32 claimType, address owner_, bytes32 consultedHash,
                         bool mandatory) external onlyRegistrar {
        rules[currentVersion + 1][claimType] = TypeRule(owner_, mandatory, consultedHash);
        draftHash = keccak256(abi.encode(draftHash, claimType, owner_, consultedHash, mandatory));
    }

    /// @notice Stage a precedence chain for the next version.
    function setPrecedence(bytes32 subject, bytes32 chainHash) external onlyRegistrar {
        precedence[currentVersion + 1][subject] = chainHash;
        draftHash = keccak256(abi.encode(draftHash, subject, chainHash));
    }

    /// @notice Approve the staged draft. The version is registered when the
    /// quorum is reached.
    function approve(bytes32 hash) external onlyRegistrar {
        uint256 next = currentVersion + 1;
        if (hash != draftHash || hash == bytes32(0)) revert DraftMismatch();
        if (approved[next][hash][msg.sender]) revert AlreadyApproved();
        approved[next][hash][msg.sender] = true;
        uint8 n = ++approvals[next][hash];
        emit LatticeApproved(next, hash, msg.sender);
        if (n >= quorum) {
            latticeHash[next] = hash;
            currentVersion = next;
            draftHash = bytes32(0);
            emit LatticeRegistered(next, hash);
        }
    }

    function ownerOf(bytes32 claimType) external view returns (address) {
        return rules[currentVersion][claimType].owner;
    }

    function isMandatory(bytes32 claimType) external view returns (bool) {
        return rules[currentVersion][claimType].mandatory;
    }

    function precedenceOf(bytes32 subject) external view returns (bytes32) {
        return precedence[currentVersion][subject];
    }
}
