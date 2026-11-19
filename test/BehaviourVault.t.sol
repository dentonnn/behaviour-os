// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import { Test } from "forge-std/Test.sol";

import { BehaviourVault } from "../src/BehaviourVault.sol";

contract RejectingPayee {
    receive() external payable {
        revert("NO_ETH");
    }
}

contract BehaviourVaultTest is Test {
    BehaviourVault internal vault;
    address internal payee;
    address internal settler;

    function setUp() public {
        payee = makeAddr("payee");
        settler = makeAddr("settler");
        vault = new BehaviourVault(address(this), payee, settler);
        vm.deal(address(this), 1_000 ether);
    }

    function _deposit(uint256 nonce, uint256 amount) internal {
        vault.deposit{ value: amount }(nonce);
    }

    function _settle(uint256 nonce, BehaviourVault.Outcome outcome) internal {
        vm.prank(settler);
        vault.settle(nonce, outcome);
    }

    // --- construction and identity ---------------------------------------

    function testConstructorBindsIdentityAndChain() public view {
        assertEq(vault.depositor(), address(this));
        assertEq(vault.payee(), payee);
        assertEq(vault.settler(), settler);
        assertEq(vault.chainId(), block.chainid);
        assertEq(vault.lastRoundNonce(), 0);
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(vault.unallocatedPot(), 0);
        assertEq(vault.totalOutstandingClaims(), 0);
    }

    function testConstructorRejectsZeroAddresses() public {
        vm.expectRevert(BehaviourVault.ZeroAddress.selector);
        new BehaviourVault(address(0), payee, settler);
        vm.expectRevert(BehaviourVault.ZeroAddress.selector);
        new BehaviourVault(address(this), address(0), settler);
        vm.expectRevert(BehaviourVault.ZeroAddress.selector);
        new BehaviourVault(address(this), payee, address(0));
    }

    // --- deposits ---------------------------------------------------------

    function testDepositRequiresConfiguredDepositor() public {
        address stranger = makeAddr("stranger");
        vm.deal(stranger, 10 ether);
        vm.prank(stranger);
        vm.expectRevert(BehaviourVault.NotDepositor.selector);
        vault.deposit{ value: 1 ether }(1);
    }

    function testZeroAndNonIncreasingDepositsFail() public {
        vm.expectRevert(BehaviourVault.ZeroDeposit.selector);
        vault.deposit{ value: 0 }(1);

        _deposit(1, 1 ether);
        vm.expectRevert(BehaviourVault.NonIncreasingNonce.selector);
        vault.deposit{ value: 1 ether }(1);
        vm.expectRevert(BehaviourVault.NonIncreasingNonce.selector);
        vault.deposit{ value: 1 ether }(0);
    }

    function testDepositRecordsRoundAndEmitsIdentity() public {
        vm.expectEmit(true, true, true, true, address(vault));
        emit BehaviourVault.RoundDeposited(1, address(this), 7 ether, block.chainid);
        _deposit(1, 7 ether);

        BehaviourVault.Round memory round = vault.getRound(1);
        assertTrue(round.exists);
        assertEq(round.nonce, 1);
        assertEq(round.principal, 7 ether);
        assertEq(round.openPrincipal, 7 ether);
        assertEq(round.payee, payee);
        assertEq(uint8(round.outcome), 0);
        assertFalse(round.settled);
        assertEq(vault.lastRoundNonce(), 1);
        assertEq(vault.totalOpenPrincipal(), 7 ether);
        assertEq(address(vault).balance, 7 ether);
        assertEq(vault.surplus(), 0);
    }

    // --- settlement -------------------------------------------------------

    function testOnlySettlerMaySettle() public {
        _deposit(1, 1 ether);
        vm.expectRevert(BehaviourVault.NotSettler.selector);
        vault.settle(1, BehaviourVault.Outcome.HIT);
    }

    function testSettlementRejectsUnknownRoundAndInvalidOutcome() public {
        vm.prank(settler);
        vm.expectRevert(BehaviourVault.UnknownRound.selector);
        vault.settle(1, BehaviourVault.Outcome.HIT);

        _deposit(1, 1 ether);
        vm.prank(settler);
        vm.expectRevert(BehaviourVault.InvalidOutcome.selector);
        vault.settle(1, BehaviourVault.Outcome.NONE);

        uint8 rawOutcome = 9;
        vm.prank(settler);
        (bool ok,) =
            address(vault).call(abi.encodeWithSelector(vault.settle.selector, 1, rawOutcome));
        assertFalse(ok, "out-of-range outcome must fail");
    }

    function testHitZeroesOpenPrincipalAndCreditsRefundClaim() public {
        _deposit(1, 3 ether);

        vm.expectEmit(true, true, true, true, address(vault));
        emit BehaviourVault.RoundSettled(
            1, BehaviourVault.Outcome.HIT, 3 ether, payee, block.chainid
        );
        _settle(1, BehaviourVault.Outcome.HIT);

        BehaviourVault.Round memory round = vault.getRound(1);
        assertTrue(round.settled);
        assertEq(round.principal, 3 ether, "event/getter retain deposited principal");
        assertEq(round.openPrincipal, 0);
        assertEq(uint8(round.outcome), uint8(BehaviourVault.Outcome.HIT));
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(vault.unallocatedPot(), 0);
        assertEq(vault.claimable(payee), 3 ether);
        assertEq(vault.totalOutstandingClaims(), 3 ether);
        assertEq(address(vault).balance, 3 ether);
        assertEq(vault.surplus(), 0);
    }

    function testVoidCreditsRefundClaimAndLeavesPotUntouched() public {
        _deposit(1, 2 ether);
        _settle(1, BehaviourVault.Outcome.VOID);

        assertEq(vault.unallocatedPot(), 0);
        assertEq(vault.claimable(payee), 2 ether);
        assertEq(vault.totalOutstandingClaims(), 2 ether);
    }

    function testMissCreditsUnallocatedPotAndCreatesNoClaim() public {
        _deposit(1, 5 ether);
        _settle(1, BehaviourVault.Outcome.MISS);

        assertEq(vault.unallocatedPot(), 5 ether);
        assertEq(vault.claimable(payee), 0);
        assertEq(vault.totalOutstandingClaims(), 0);
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(address(vault).balance, 5 ether);
        assertEq(vault.surplus(), 0);
    }

    function testRepeatedSettlementHasNoDuplicateEffect() public {
        _deposit(1, 1 ether);
        _settle(1, BehaviourVault.Outcome.MISS);

        vm.prank(settler);
        vm.expectRevert(BehaviourVault.AlreadySettled.selector);
        vault.settle(1, BehaviourVault.Outcome.MISS);

        assertEq(vault.unallocatedPot(), 1 ether);
    }

    function testSettlementNeverCallsOrNeedsThePayee() public {
        RejectingPayee rejecter = new RejectingPayee();
        BehaviourVault rejectingVault =
            new BehaviourVault(address(this), address(rejecter), settler);
        rejectingVault.deposit{ value: 4 ether }(1);

        vm.prank(settler);
        rejectingVault.settle(1, BehaviourVault.Outcome.HIT);

        assertEq(rejectingVault.claimable(address(rejecter)), 4 ether);
        assertEq(rejectingVault.totalOutstandingClaims(), 4 ether);
    }

    // --- claims -----------------------------------------------------------

    function testAnyoneMayTriggerWithdrawalToTheFixedPayee() public {
        _deposit(1, 9 ether);
        _settle(1, BehaviourVault.Outcome.HIT);
        address caller = makeAddr("caller");

        uint256 before = payee.balance;
        vm.prank(caller);
        vault.claim(9 ether);

        assertEq(payee.balance - before, 9 ether);
        assertEq(vault.claimable(payee), 0);
        assertEq(vault.totalOutstandingClaims(), 0);
        assertEq(address(vault).balance, 0);
        assertEq(caller.balance, 0, "caller only triggers; it receives nothing");
    }

    function testExactWeiClaimAndOverdrawGuard() public {
        uint256 odd = 1_000_000_000_000_000_001;
        _deposit(1, odd);
        _settle(1, BehaviourVault.Outcome.VOID);

        vm.expectRevert(BehaviourVault.InvalidClaimAmount.selector);
        vault.claim(0);
        vm.expectRevert(BehaviourVault.InvalidClaimAmount.selector);
        vault.claim(odd + 1);

        vault.claim(odd);
        assertEq(payee.balance, odd);
        assertEq(vault.claimable(payee), 0);

        vm.expectRevert(BehaviourVault.InvalidClaimAmount.selector);
        vault.claim(1);
    }

    function testRejectingPayeeClaimPreservesEntitlementAndOtherRoundsContinue() public {
        RejectingPayee rejecter = new RejectingPayee();
        BehaviourVault rejectingVault =
            new BehaviourVault(address(this), address(rejecter), settler);
        rejectingVault.deposit{ value: 3 ether }(1);
        vm.prank(settler);
        rejectingVault.settle(1, BehaviourVault.Outcome.HIT);

        vm.expectRevert(BehaviourVault.ClaimTransferFailed.selector);
        rejectingVault.claim(3 ether);

        assertEq(rejectingVault.claimable(address(rejecter)), 3 ether, "claim survives");
        assertEq(rejectingVault.totalOutstandingClaims(), 3 ether);

        rejectingVault.deposit{ value: 2 ether }(2);
        vm.prank(settler);
        rejectingVault.settle(2, BehaviourVault.Outcome.MISS);
        assertEq(rejectingVault.unallocatedPot(), 2 ether);
        assertEq(rejectingVault.totalOpenPrincipal(), 0);
    }

    // --- many rounds ------------------------------------------------------

    function testManyRoundsPreservePrincipalPotAndClaimIsolation() public {
        _deposit(1, 100);
        _deposit(2, 200);
        _deposit(3, 300);
        _deposit(4, 400);

        _settle(1, BehaviourVault.Outcome.HIT);
        _settle(2, BehaviourVault.Outcome.MISS);
        _settle(3, BehaviourVault.Outcome.VOID);

        assertEq(vault.getRound(1).principal, 100);
        assertEq(vault.getRound(2).principal, 200);
        assertEq(vault.getRound(3).principal, 300);
        assertEq(vault.getRound(4).openPrincipal, 400);
        assertEq(vault.totalOpenPrincipal(), 400);
        assertEq(vault.unallocatedPot(), 200);
        assertEq(vault.claimable(payee), 400);
        assertEq(vault.totalOutstandingClaims(), 400);
        assertEq(address(vault).balance, 1000);
        assertEq(vault.surplus(), 0);

        _settle(4, BehaviourVault.Outcome.HIT);
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(vault.claimable(payee), 800);

        vault.claim(600);
        assertEq(payee.balance, 600);
        assertEq(vault.claimable(payee), 200);
        assertEq(address(vault).balance, 400, "200 claim + 200 pot remain");
    }

    // --- rewards ----------------------------------------------------------

    function testRewardAllocationIsSettlerOnlyBoundedAndReplaySafe() public {
        _deposit(1, 10 ether);
        _settle(1, BehaviourVault.Outcome.MISS);

        vm.expectRevert(BehaviourVault.NotSettler.selector);
        vault.allocateReward(1, 1 ether);

        vm.prank(settler);
        vm.expectRevert(BehaviourVault.RewardExceedsPot.selector);
        vault.allocateReward(1, 10 ether + 1);

        vm.prank(settler);
        vm.expectRevert(BehaviourVault.ZeroReward.selector);
        vault.allocateReward(1, 0);

        vm.prank(settler);
        vault.allocateReward(1, 4 ether);
        assertEq(vault.unallocatedPot(), 6 ether);
        assertEq(vault.claimable(payee), 4 ether);
        assertEq(vault.totalOutstandingClaims(), 4 ether);

        vm.prank(settler);
        vm.expectRevert(BehaviourVault.RewardAlreadyAllocated.selector);
        vault.allocateReward(1, 1 ether);
        assertEq(vault.unallocatedPot(), 6 ether, "replay moved nothing");
    }

    function testRewardAllocationEmitsTraceAndLeavesOddWeiInThePot() public {
        _deposit(1, 5);
        _settle(1, BehaviourVault.Outcome.MISS);

        vm.expectEmit(true, true, true, true, address(vault));
        emit BehaviourVault.RewardAllocated(9, 2, 3, payee, block.chainid);
        vm.prank(settler);
        vault.allocateReward(9, 2);

        assertEq(vault.unallocatedPot(), 3);
        assertEq(vault.claimable(payee), 2);
        assertEq(vault.totalOutstandingClaims(), 2);
        assertTrue(vault.rewardAllocated(9));
        assertEq(address(vault).balance, 5);
        assertEq(vault.surplus(), 0);
    }

    function testRewardNeverSpendsOpenPrincipalOrExistingClaims() public {
        _deposit(1, 10 ether);
        _settle(1, BehaviourVault.Outcome.MISS);
        _deposit(2, 7 ether);
        _settle(2, BehaviourVault.Outcome.HIT);
        assertEq(vault.totalOpenPrincipal(), 0);

        _deposit(3, 9 ether);
        assertEq(vault.totalOpenPrincipal(), 9 ether);

        vm.prank(settler);
        vault.allocateReward(77, 10 ether);

        // Only the pot moved; open round 3 and the pre-existing refund survive.
        assertEq(vault.totalOpenPrincipal(), 9 ether);
        assertEq(vault.getRound(3).openPrincipal, 9 ether);
        assertEq(vault.claimable(payee), 17 ether);
        assertEq(vault.unallocatedPot(), 0);
        assertEq(address(vault).balance, 26 ether);
        assertEq(vault.surplus(), 0);
    }

    // --- surplus and accounting ------------------------------------------

    function testUnsolicitedFundsAreSurplusNotEntitlement() public {
        address donor = makeAddr("donor");
        vm.deal(donor, 5 ether);
        vm.prank(donor);
        (bool ok,) = address(vault).call{ value: 5 ether }("");
        assertTrue(ok);

        assertEq(address(vault).balance, 5 ether);
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(vault.unallocatedPot(), 0);
        assertEq(vault.totalOutstandingClaims(), 0);
        assertEq(vault.surplus(), 5 ether);

        vm.prank(settler);
        vm.expectRevert(BehaviourVault.RewardExceedsPot.selector);
        vault.allocateReward(1, 1);
    }

    function testOrdinaryFlowsKeepExactWeiEquality() public {
        _deposit(1, 1_234_567_890_123_456_789);
        _settle(1, BehaviourVault.Outcome.MISS);
        _deposit(2, 2_000_000_000_000_000_003);
        _settle(2, BehaviourVault.Outcome.HIT);

        vm.prank(settler);
        vault.allocateReward(1, 34_567_890_123_456_789);

        vault.claim(500_000_000_000_000_001);

        uint256 backed =
            vault.totalOpenPrincipal() + vault.unallocatedPot() + vault.totalOutstandingClaims();
        assertEq(address(vault).balance, backed);
        assertEq(vault.surplus(), 0);
        assertEq(vault.totalOpenPrincipal(), 0);
        assertEq(vault.unallocatedPot(), 1_200_000_000_000_000_000);
        assertEq(vault.totalOutstandingClaims(), 1_534_567_890_123_456_791);
    }

    function testRoundNoncesAreMonotonicAcrossGaps() public {
        _deposit(5, 1 ether);
        assertEq(vault.lastRoundNonce(), 5);
        vm.expectRevert(BehaviourVault.NonIncreasingNonce.selector);
        vault.deposit{ value: 1 ether }(4);
        _deposit(6, 1 ether);
        assertEq(vault.lastRoundNonce(), 6);
    }
}
