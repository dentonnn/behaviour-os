// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import { ReentrancyGuard } from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

/// @title Behaviour OS local multi-round pull-claim vault
/// @notice One vault address holds per-round deposited principal, an unallocated
///         pot and outstanding pull-claims for one fixed entitled wallet.
/// @dev Library-first note: OpenZeppelin has no component for a three-fixed-party
///      round vault, so the depositor/payee/settler guards are the minimal custom
///      pattern. Settlement never sends ETH, so it cannot re-enter. `claim` is the
///      only ETH-sending function: it follows checks-effects-interactions and also
///      uses OpenZeppelin's audited {ReentrancyGuard} as defence in depth. No
///      library source is copied or embedded.
/// @dev Round identity is the deployment chain ID plus a strictly increasing
///      nonce. Reusing or decreasing a nonce can never create a second round.
contract BehaviourVault is ReentrancyGuard {
    enum Outcome {
        NONE,
        HIT,
        MISS,
        VOID
    }

    struct Round {
        uint256 nonce;
        uint256 principal;
        uint256 openPrincipal;
        address payee;
        Outcome outcome;
        bool settled;
        bool exists;
    }

    address public immutable depositor;
    address public immutable payee;
    address public immutable settler;
    uint256 public immutable chainId;

    uint256 public lastRoundNonce;
    uint256 public totalOpenPrincipal;
    uint256 public unallocatedPot;
    uint256 public totalOutstandingClaims;

    mapping(uint256 => Round) internal _rounds;
    mapping(address => uint256) public claimable;
    mapping(uint256 => bool) public rewardAllocated;

    event RoundDeposited(
        uint256 indexed roundNonce, address indexed depositor, uint256 principal, uint256 chainId
    );
    event RoundSettled(
        uint256 indexed roundNonce,
        Outcome outcome,
        uint256 principal,
        address indexed payee,
        uint256 chainId
    );
    event RewardAllocated(
        uint256 indexed rewardId,
        uint256 amount,
        uint256 potAfter,
        address indexed payee,
        uint256 chainId
    );
    event ClaimWithdrawn(address indexed account, address indexed recipient, uint256 amount);
    event SurplusReceived(address indexed sender, uint256 amount);

    error ZeroAddress();
    error NotDepositor();
    error NotSettler();
    error ZeroDeposit();
    error NonIncreasingNonce();
    error UnknownRound();
    error AlreadySettled();
    error InvalidOutcome();
    error NoOpenPrincipal();
    error InvalidClaimAmount();
    error ClaimTransferFailed();
    error ZeroReward();
    error RewardExceedsPot();
    error RewardAlreadyAllocated();

    constructor(address depositor_, address payee_, address settler_) {
        if (depositor_ == address(0) || payee_ == address(0) || settler_ == address(0)) {
            revert ZeroAddress();
        }
        depositor = depositor_;
        payee = payee_;
        settler = settler_;
        chainId = block.chainid;
    }

    /// @notice Deposits the principal for one round. Only the configured depositor
    ///         may fund, the value must be non-zero and the nonce must increase.
    function deposit(uint256 roundNonce) external payable {
        if (msg.sender != depositor) revert NotDepositor();
        if (msg.value == 0) revert ZeroDeposit();
        if (roundNonce <= lastRoundNonce) revert NonIncreasingNonce();

        lastRoundNonce = roundNonce;
        _rounds[roundNonce] = Round({
            nonce: roundNonce,
            principal: msg.value,
            openPrincipal: msg.value,
            payee: payee,
            outcome: Outcome.NONE,
            settled: false,
            exists: true
        });
        totalOpenPrincipal += msg.value;
        emit RoundDeposited(roundNonce, msg.sender, msg.value, chainId);
    }

    /// @notice Settles one funded round. Only the authorized settler may report the
    ///         engine's HIT/MISS/VOID result. HIT and VOID credit the fixed payee's
    ///         pull-claim; MISS credits the unallocated pot. The payee is never
    ///         called and no steps, streaks or multipliers are computed here.
    function settle(uint256 roundNonce, Outcome outcome) external {
        if (msg.sender != settler) revert NotSettler();
        Round storage round = _rounds[roundNonce];
        if (!round.exists) revert UnknownRound();
        if (round.settled) revert AlreadySettled();
        if (outcome != Outcome.HIT && outcome != Outcome.MISS && outcome != Outcome.VOID) {
            revert InvalidOutcome();
        }
        uint256 principal = round.openPrincipal;
        if (principal == 0) revert NoOpenPrincipal();

        round.openPrincipal = 0;
        round.outcome = outcome;
        round.settled = true;
        totalOpenPrincipal -= principal;

        if (outcome == Outcome.MISS) {
            unallocatedPot += principal;
        } else {
            claimable[payee] += principal;
            totalOutstandingClaims += principal;
        }
        emit RoundSettled(roundNonce, outcome, principal, payee, chainId);
    }

    /// @notice Anyone may trigger a withdrawal, but funds only ever go to the fixed
    ///         entitled payee. A failed transfer reverts, restoring the entitlement.
    function claim(uint256 amount) external nonReentrant {
        uint256 available = claimable[payee];
        if (amount == 0 || amount > available) revert InvalidClaimAmount();

        claimable[payee] = available - amount;
        totalOutstandingClaims -= amount;

        (bool ok,) = payable(payee).call{ value: amount }("");
        if (!ok) revert ClaimTransferFailed();
        emit ClaimWithdrawn(msg.sender, payee, amount);
    }

    /// @notice Allocates a uniquely identified reward from the unallocated pot into
    ///         the fixed payee's claim. Only the authorized settler may allocate and
    ///         never more than the pot, so open principal and existing claims are
    ///         untouched.
    function allocateReward(uint256 rewardId, uint256 amount) external {
        if (msg.sender != settler) revert NotSettler();
        if (rewardAllocated[rewardId]) revert RewardAlreadyAllocated();
        if (amount == 0) revert ZeroReward();
        if (amount > unallocatedPot) revert RewardExceedsPot();

        rewardAllocated[rewardId] = true;
        unallocatedPot -= amount;
        claimable[payee] += amount;
        totalOutstandingClaims += amount;
        emit RewardAllocated(rewardId, amount, unallocatedPot, payee, chainId);
    }

    /// @notice Accepts unsolicited funds. They are not entitlement and are reported
    ///         separately by {surplus}.
    receive() external payable {
        emit SurplusReceived(msg.sender, msg.value);
    }

    function getRound(uint256 roundNonce) external view returns (Round memory) {
        return _rounds[roundNonce];
    }

    /// @notice Open principal plus unallocated pot plus outstanding claims.
    function totalBacked() external view returns (uint256) {
        return totalOpenPrincipal + unallocatedPot + totalOutstandingClaims;
    }

    /// @notice Native balance above the fully backed amount. Non-zero only after
    ///         unsolicited funds; never treated as reward entitlement.
    function surplus() external view returns (uint256) {
        uint256 backed = totalOpenPrincipal + unallocatedPot + totalOutstandingClaims;
        uint256 balance = address(this).balance;
        return balance > backed ? balance - backed : 0;
    }
}
