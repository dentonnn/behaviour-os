// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import { Test } from "forge-std/Test.sol";

import { BehaviourVault } from "../src/BehaviourVault.sol";

contract VaultHandler is Test {
    BehaviourVault public vault;
    address public depositor;
    address public payee;
    address public settler;

    uint256 public nextNonce = 1;
    uint256 public rewardId = 1;
    uint256[] public openNonces;

    constructor() {
        depositor = makeAddr("handler-depositor");
        payee = makeAddr("handler-payee");
        settler = makeAddr("handler-settler");
        vault = new BehaviourVault(depositor, payee, settler);
        vm.deal(depositor, 1e24);
    }

    function deposit(uint256 amountSeed) public {
        uint256 amount = bound(amountSeed, 1, 1 ether);
        uint256 nonce = nextNonce++;
        vm.prank(depositor);
        vault.deposit{ value: amount }(nonce);
        openNonces.push(nonce);
    }

    function settle(uint256 indexSeed, uint8 outcomeSeed) public {
        if (openNonces.length == 0) return;
        uint256 index = bound(indexSeed, 0, openNonces.length - 1);
        uint256 nonce = openNonces[index];
        openNonces[index] = openNonces[openNonces.length - 1];
        openNonces.pop();
        BehaviourVault.Outcome outcome = BehaviourVault.Outcome(bound(outcomeSeed, 1, 3));
        vm.prank(settler);
        vault.settle(nonce, outcome);
    }

    function claim(uint256 amountSeed) public {
        uint256 available = vault.claimable(payee);
        if (available == 0) return;
        uint256 amount = bound(amountSeed, 1, available);
        vm.prank(address(0xCAFE));
        vault.claim(amount);
    }

    function allocate(uint256 amountSeed) public {
        uint256 pot = vault.unallocatedPot();
        if (pot == 0) return;
        uint256 amount = bound(amountSeed, 1, pot);
        vm.prank(settler);
        vault.allocateReward(rewardId++, amount);
    }

    function donate(uint256 amountSeed) public {
        uint256 amount = bound(amountSeed, 1, 1 ether);
        address donor = address(0xD0);
        vm.deal(donor, amount);
        vm.prank(donor);
        (bool ok,) = address(vault).call{ value: amount }("");
        require(ok, "donation rejected");
    }
}

contract BehaviourVaultInvariantTest is Test {
    VaultHandler internal handler;
    BehaviourVault internal vault;

    function setUp() public {
        handler = new VaultHandler();
        vault = handler.vault();
        targetContract(address(handler));
    }

    function invariant_nativeBalanceIsFullyBacked() public view {
        uint256 backed =
            vault.totalOpenPrincipal() + vault.unallocatedPot() + vault.totalOutstandingClaims();
        assertGe(address(vault).balance, backed, "solvency invariant");
        assertEq(vault.surplus(), address(vault).balance - backed, "surplus identity");
    }

    function invariant_ClaimsMatchFixedPayeeEntitlement() public view {
        assertEq(vault.claimable(vault.payee()), vault.totalOutstandingClaims());
    }

    function invariant_OpenPrincipalEqualsSumOfOpenRounds() public view {
        uint256 sum;
        uint256 last = vault.lastRoundNonce();
        for (uint256 nonce = 1; nonce <= last; nonce++) {
            sum += vault.getRound(nonce).openPrincipal;
        }
        assertEq(sum, vault.totalOpenPrincipal());
    }

    function invariant_SettledRoundsRetainPrincipalAndZeroOpen() public view {
        uint256 last = vault.lastRoundNonce();
        for (uint256 nonce = 1; nonce <= last; nonce++) {
            BehaviourVault.Round memory round = vault.getRound(nonce);
            if (round.settled) {
                assertEq(round.openPrincipal, 0);
                assertGt(round.principal, 0);
            }
        }
    }
}
