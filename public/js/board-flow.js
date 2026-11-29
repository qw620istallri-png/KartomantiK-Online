// On-board targeting and payment flows for Stack choices and actions.
// Loaded before app.js: declarations only, nothing runs at load time.

function closeRulesActionPanel() {
  pendingRulesActionSource = null;
  $("#rulesActionPanel").classList.add("hidden");
}

function rulesTargetPayload(target) {
  if (target.kind === "player") return { kind: "player", playerId: target.playerId };
  if (["stack_action", "stack_effect", "stack_item"].includes(target.kind)) {
    return { kind: target.kind, actionId: target.actionId, cardId: target.cardId };
  }
  if (target.kind === "zone_card") {
    return { kind: "zone_card", containerId: target.containerId, zone: target.zone, cardId: target.cardId };
  }
  return { kind: "card", itemId: target.id, cardId: target.cardId };
}

function rulesTargetElement(target) {
  if (target.kind === "card") {
    return $$(".bf-card[data-item-id]").find((element) => element.dataset.itemId === target.id) || null;
  }
  if (target.kind === "player") {
    return $$('[data-field-pile]').find((element) => element.dataset.fieldPile === `${target.playerId}:receptacle`) || null;
  }
  if (["stack_action", "stack_effect", "stack_item"].includes(target.kind)) {
    return $$("#rulesStackList [data-stack-action-id]")
      .find((element) => element.dataset.stackActionId === target.actionId) || null;
  }
  if (target.kind === "zone_card" && target.zone === "hand") {
    return $$("[data-hand-card]").find(
      (element) => element.dataset.handCard === target.cardId,
    ) || null;
  }
  // only a card actually on screen: the pile browser keeps the last pile it showed
  // (often the opponent's Limbo) hidden in the page, and a hidden copy armed as the
  // target left that Limbo without any clickable card (Exile, Beta 153.51)
  return $$('[data-zone-card]').find((element) => {
    const value = element.dataset.zoneCard || "";
    return value === `${target.containerId}:${target.zone}:${target.cardId}`
      && element.getClientRects().length > 0;
  }) || null;
}

// A click on a pile while a target is being chosen: its legal cards open in the
// target picker instead of the pile browser, where they could not be chosen.
function rulesBoardPickFromPile(containerId, zone) {
  const flow = pendingRulesBoardFlow;
  if (!flow || flow.stage !== "target") return false;
  const pileKey = `${containerId}:${zone}`;
  if (!rulesBoardZoneCandidates.some((target) => target.kind === "zone_card" && `${target.containerId}:${target.zone}` === pileKey)) return false;
  flow.zonePickPile = pileKey;
  renderRulesBoardFlow();
  return true;
}

function clearRulesBoardTargets() {
  rulesBoardTargetCleanup.forEach((cleanup) => cleanup());
  rulesBoardTargetCleanup = [];
  rulesBoardArmedElements = [];
  rulesBoardZoneCandidates = [];
  if (rulesBoardPointerMove) document.removeEventListener("pointermove", rulesBoardPointerMove);
  rulesBoardPointerMove = null;
  const path = $("#rulesTargetArrow .rules-target-arrow-line");
  if (path) path.setAttribute("d", "");
}

// Closing a flow ends the solo interaction (back to Player 1). A choice that
// opens a new flow must be built for its own player, or the targets of
// Player 2's card are read from Player 1's side (Zombieswing in the Limbo).
function reopenRulesBoardFlowFor(choice) {
  closeRulesBoardFlow();
  if (choice?.playerId && soloControlsPlayer(choice.playerId)) beginSoloInteraction(choice.playerId);
}

function closeRulesBoardFlow() {
  clearTimeout(rulesFlowFlipTimer);
  rulesFlowFlipTimer = null;
  document.body.classList.remove("flow-uses-hand");
  clearRulesBoardTargets();
  pendingRulesBoardFlow = null;
  endSoloInteraction();
  $("#rulesBoardFlow")?.classList.add("hidden");
  $$('[data-hand-card]').forEach((element) => {
    element.classList.remove("is-tribute-candidate", "is-tribute-selected", "is-chain-candidate");
  });
  $$('[data-zone-card]').forEach((element) => element.classList.remove("is-chain-candidate"));
}

function cancelRulesBoardFlow() {
  const flow = pendingRulesBoardFlow;
  if (flow?.mode === "stack_payment") return;
  if (flow?.mode === "chain") {
    if (!flow.optional) return;
    send({ type: "resolve_rules_choice", choiceId: flow.choiceId, option: "decline" });
  }
  closeRulesBoardFlow();
  // a choice the server still waits for cannot be dismissed (Escape when leaving full screen): it comes back
  if (flow?.choiceId && flow.mode !== "chain") renderRulesBoardFlow();
}

function rulesChainChoice() {
  const choice = latestState?.rulesEngine?.pendingChoice;
  return choice?.kind === "chain_manifestation" && choice.playerId === myPlayerId && !isObserver
    ? choice
    : null;
}

function rulesChainCardEligible(cardId, choice = rulesChainChoice()) {
  return Boolean(
    choice
    && cardsById.get(cardId)?.type === "manifestation"
    && !rulesCardPlayRestrictedClient(cardId)
  );
}

function syncRulesChainBoardFlow() {
  const choice = rulesChainChoice();
  if (!choice) {
    if (pendingRulesBoardFlow?.mode === "chain") closeRulesBoardFlow();
    return;
  }
  if (
    choice.fromZone !== "hand"
    && Array.isArray(choice.cardIds)
  ) {
    if (pendingRulesBoardFlow?.mode === "chain") closeRulesBoardFlow();
    return;
  }
  if (pendingRulesBoardFlow?.mode === "chain" && pendingRulesBoardFlow.choiceId === choice.id) return;
  reopenRulesBoardFlowFor(choice);
  const source = { cardId: choice.sourceCardId, zone: "battlefield" };
  pendingRulesBoardFlow = {
    mode: "chain",
    choiceId: choice.id,
    fromZone: choice.fromZone,
    optional: Boolean(choice.optional),
    source,
    draft: {
      card: cardsById.get(choice.sourceCardId),
      encodedAbility: null,
      essencePlan: { spent: {}, remaining: {} },
      manifestations: [], structuredTargets: [], targetRules: null,
    },
    selectedPaymentIndexes: new Set(),
    stage: "choice",
  };
}

function rulesStackPaymentChoice() {
  const choice = latestState?.rulesEngine?.pendingChoice;
  return [
    "stack_counter_payment",
    "effect_memory_payment",
    "immediate_effect_payment",
    "effect_payment",
  ].includes(choice?.kind)
    && choice.playerId === myPlayerId && !isObserver
    ? choice
    : null;
}

function rulesStackPaymentDeclineLabel(choice) {
  return t(choice.kind === "effect_memory_payment" ? "rulesDeclineMemoryPayment"
    : choice.kind === "immediate_effect_payment" ? "rulesDeclineImmediatePayment"
      : choice.kind === "effect_payment" ? "rulesDeclineEffectPayment"
        : choice.mode === "cancel" ? "rulesLetEffectCancel" : "rulesLetCardNeutralize");
}

function syncRulesStackPaymentBoardFlow() {
  const choice = rulesStackPaymentChoice();
  if (!choice) {
    if (pendingRulesBoardFlow?.mode === "stack_payment") closeRulesBoardFlow();
    return;
  }
  if (pendingRulesBoardFlow?.mode === "stack_payment" && pendingRulesBoardFlow.choiceId === choice.id) return;
  reopenRulesBoardFlowFor(choice);
  const source = { cardId: choice.targetCardId || choice.relatedCardId || choice.sourceCardId, zone: "stack" };
  const encodedAbility = { tribute: choice.payment };
  const paymentDraft = rulesActionPaymentDraft(
    source,
    cardsById.get(source.cardId),
    encodedAbility,
  );
  pendingRulesBoardFlow = {
    mode: "stack_payment",
    choiceId: choice.id,
    choice,
    source,
    draft: {
      card: cardsById.get(source.cardId),
      encodedAbility,
      structuredTargets: [], targetRules: null,
      ...paymentDraft,
    },
    selectedPaymentIndexes: new Set(),
    stage: rulesInitialActionStage(paymentDraft) === "essence_allocation" ? "essence_allocation" : "payment",
  };
}

function rulesStackCopyChoice() {
  const choice = latestState?.rulesEngine?.pendingChoice;
  return choice?.kind === "stack_copy_targets" && choice.playerId === myPlayerId && !isObserver
    ? choice
    : null;
}

function rulesTriggerTargetChoice() {
  const choice = latestState?.rulesEngine?.pendingChoice;
  return choice?.kind === "trigger_targets"
    && choice.playerId === myPlayerId && !isObserver
    ? choice
    : null;
}

function syncRulesTriggerTargetBoardFlow() {
  const choice = rulesTriggerTargetChoice();
  if (!choice) {
    if (pendingRulesBoardFlow?.mode === "trigger_target") closeRulesBoardFlow();
    return;
  }
  if (
    pendingRulesBoardFlow?.mode === "trigger_target"
    && pendingRulesBoardFlow.choiceId === choice.id
  ) return;
  reopenRulesBoardFlowFor(choice);
  const encodedAbility = {
    targets: choice.targetRules || { min: 0, max: 0 },
  };
  pendingRulesBoardFlow = {
    mode: "trigger_target",
    choiceId: choice.id,
    choice,
    source: { cardId: choice.sourceCardId, zone: "battlefield" },
    draft: {
      card: cardsById.get(choice.sourceCardId),
      encodedAbility,
      ...rulesStructuredActionTargets(encodedAbility, {
        sourceItemId: choice.sourceItemId, sourceCardId: choice.sourceCardId, eventItemId: choice.eventItemId,
      }),
      essencePlan: { spent: {}, remaining: {} },
      manifestations: [],
    },
    selectedPaymentIndexes: new Set(),
    stage: "target",
  };
  // "another target ..." effects never offer their own card (Zombieswing in the Limbo)
  if (choice.targetRules?.excludeSource) {
    const draft = pendingRulesBoardFlow.draft;
    draft.structuredTargets = draft.structuredTargets.filter((target) => !(
      target.kind === "zone_card" && target.cardId === choice.sourceCardId
    ));
  }
}

function syncRulesStackCopyBoardFlow() {
  const choice = rulesStackCopyChoice();
  if (!choice) {
    if (pendingRulesBoardFlow?.mode === "stack_copy_target") closeRulesBoardFlow();
    return;
  }
  if (pendingRulesBoardFlow?.mode === "stack_copy_target" && pendingRulesBoardFlow.choiceId === choice.id) return;
  reopenRulesBoardFlowFor(choice);
  const encodedAbility = { targets: choice.targetRules || { min: 0, max: 0 } };
  pendingRulesBoardFlow = {
    mode: "stack_copy_target",
    choiceId: choice.id,
    choice,
    source: { cardId: choice.targetCardId, zone: "stack" },
    draft: {
      card: cardsById.get(choice.targetCardId),
      encodedAbility,
      ...rulesStructuredActionTargets(encodedAbility),
      essencePlan: { spent: {}, remaining: {} },
      manifestations: [],
    },
    selectedPaymentIndexes: new Set(),
    stage: "target",
  };
}

function resolveRulesStackCopyTargets(option, target = null) {
  const flow = pendingRulesBoardFlow;
  if (flow?.mode !== "stack_copy_target" || flow.stage === "committing") return;
  const chosen = [...(flow.selectedTargets || []), ...(target ? [target] : [])];
  const targetRules = flow.draft.targetRules || {};
  if (option === "retarget" && (
    chosen.length < Number(targetRules.min || 0)
    || chosen.length > Number(targetRules.max || 1)
  )) return;
  flow.previousStage = flow.stage;
  flow.stage = "committing";
  renderRulesBoardFlow();
  send({
    type: "resolve_rules_choice",
    choiceId: flow.choiceId,
    option,
    targets: option === "retarget" ? chosen.map(rulesTargetPayload) : [],
  });
}

function resolveRulesStackPayment(option) {
  const flow = pendingRulesBoardFlow;
  if (flow?.mode !== "stack_payment" || flow.stage === "committing") return;
  const paymentCardIds = option === "pay" ? rulesBoardSelectedPayments(flow) : [];
  if (option === "pay") {
    const remaining = rulesRemainingAfterManifestations(
      paymentCardIds, flow.draft.essencePlan.remaining,
    );
    if (Object.values(remaining).some((amount) => amount > 0)) return;
  }
  flow.previousStage = flow.stage;
  flow.stage = "committing";
  renderRulesBoardFlow();
  send({
    type: "resolve_rules_choice",
    choiceId: flow.choiceId,
    option,
    cardIds: paymentCardIds,
    ...(option === "pay" && flow.draft.transcendentPayment !== undefined
      ? { transcendentPayment: flow.draft.transcendentPayment } : {}),
  });
}

// The played card and the cards paid as its tribute are the "ingredients"
// of the action: they leave the Hand, so they can never be its Hand target.
function rulesBoardIngredientTarget(flow, target) {
  if (target?.kind !== "zone_card" || target.zone !== "hand") return false;
  const ingredients = new Set(
    [...rulesBoardSelectedPayments(flow), ...rulesBoardExtraTributeCards(flow).map((entry) => entry.cardId)]
      .map((ref) => String(ref || ""))
      .filter((ref) => !ref.includes("|") || ref.startsWith("hand|"))
      .map((ref) => ref.replace(/^hand\|/, "")),
  );
  if (flow?.source?.zone === "hand") ingredients.add(flow.source.cardId);
  return ingredients.has(target.cardId);
}

function rulesBoardSelectedPayments(flow = pendingRulesBoardFlow) {
  return [...(flow?.selectedPaymentIndexes || [])]
    .map((selectionKey) => flow?.draft?.manifestations?.find(
      (entry) => entry.selectionKey === selectionKey,
    )?.paymentValue)
    .filter(Boolean);
}

function rulesBoardExtraTributeCards(flow) {
  const chosen = flow?.extraTributeIndexes || new Set();
  return (flow?.draft?.extraTributeCards || []).filter((entry) => (
    chosen.has(entry.index) && !flow.selectedPaymentIndexes?.has(entry.index)
    && entry.index !== flow.costCardIndex
  ));
}

// What the printed Tribute's Manifestations pay beyond the cost: Rally turns
// it into Tokens by default instead of leaving it as floating Essence.
function rulesBoardTributeSurplus(flow) {
  const selectedPower = rulesBoardSelectedPayments(flow).reduce((sum, reference) => (
    sum + Number(rulesTributeCandidate(reference)?.power || 0)
  ), 0);
  const requiredPower = Object.values(flow.draft.essencePlan?.remaining || {})
    .reduce((sum, amount) => sum + Math.max(0, Number(amount || 0)), 0);
  return Math.max(0, selectedPower - requiredPower);
}

function rulesBoardOptionalExtraEssenceMax(flow) {
  const optional = flow.draft.encodedAbility?.optionalExtraEssence;
  if (!optional) return 0;
  const available = Number(flow.draft.optionalExtraEssenceMax || 0);
  // Only the part left after the printed Tribute becomes floating Essence.
  // A 4-power Stampeding Brood paying Rally's {G}{G} therefore contributes 2,
  // not its full power a second time.
  const surplus = rulesBoardTributeSurplus(flow);
  const extraCardsPower = rulesBoardExtraTributeCards(flow)
    .reduce((sum, entry) => sum + Math.max(0, Number(entry.power || 0)), 0);
  const cap = optional.max == null ? Infinity : Math.max(0, Number(optional.max) - extraCardsPower);
  return Math.max(0, Math.min(cap, available + surplus));
}

function rulesBoardMinimumPaymentCount(flow) {
  return rulesFindTributePaymentClient(flow.draft, flow.draft.essencePlan.remaining)?.length ?? Infinity;
}

function updateRulesTargetArrow(event) {
  if (!pendingRulesBoardFlow || pendingRulesBoardFlow.stage !== "target") return;
  const inBar = $("#rulesBoardFlow")?.classList.contains("ep-flow");
  const cardRect = $(inBar ? "#rulesFloatingCardImg" : "#rulesFloatingCard")?.getBoundingClientRect();
  const path = $("#rulesTargetArrow .rules-target-arrow-line");
  if (!cardRect || !path) return;
  // from the bar the arrow leaves the top of the effect's card
  const startX = cardRect.left + cardRect.width * (inBar ? .5 : .08);
  const startY = cardRect.top + cardRect.height * (inBar ? .1 : .46);
  const endX = event.clientX;
  const endY = event.clientY;
  const curveX = startX + (endX - startX) * .45;
  const curveY = Math.min(startY, endY) - Math.min(120, Math.abs(endX - startX) * .18 + 36);
  path.setAttribute("d", `M ${startX} ${startY} Q ${curveX} ${curveY} ${endX} ${endY}`);
}

function submitRulesBoardFlow(target = null) {
  const flow = pendingRulesBoardFlow;
  if (!flow) return;
  if (flow.mode === "action") {
    const selectedCount = (flow.selectedTargets || []).length;
    const previousStage = flow.stage;
    if (!refreshRulesBoardAction(flow)) { closeRulesBoardFlow(); return; }
    if ((flow.selectedTargets || []).length !== selectedCount || flow.stage !== previousStage) { renderRulesBoardFlow(); return; }
    if (target) {
      target = flow.draft.structuredTargets.find((entry) => entry.key === target.key && entry.targetGroupIndex === target.targetGroupIndex);
      if (!target) { renderRulesBoardFlow(); return; }
    }
    if (!rulesDraftTargetCombinationValidClient(flow.draft, [...(flow.selectedTargets || []), ...(target ? [target] : [])])) return;
  }
  if (flow.mode === "stack_copy_target") {
    resolveRulesStackCopyTargets("retarget", target);
    return;
  }
  if (flow.mode === "trigger_target") {
    const chosen = [...(flow.selectedTargets || []), ...(target ? [target] : [])];
    if (chosen.length < Number(flow.draft.targetRules?.min || 0)) return;
    flow.previousStage = flow.stage;
    flow.stage = "committing";
    renderRulesBoardFlow();
    send({
      type: "resolve_rules_choice",
      choiceId: flow.choiceId,
      targets: chosen.map(rulesTargetPayload),
    });
    return;
  }
  if (flow.mode === "placement") {
    // target groups (Kaos Bro, Karma Bro: one card per player) arrive as selectedTargets
    const chosen = [...(flow.selectedTargets || []), ...(target ? [target] : [])];
    if (!chosen.length) return;
    sendCardPlacement(flow.placement, flow.source, chosen.map(rulesTargetPayload));
    closeRulesBoardFlow();
    return;
  }
  const activated = !flow.source.playFromField && (
    flow.actionKind === "activated_effect"
    || flow.source.actionKind === "activated_effect"
    || flow.source.zone === "battlefield"
  );
  const selectedTargets = [...(flow.selectedTargets || [])];
  if (target) selectedTargets.push(target);
  if (target && flow.draft.encodedAbility?.extraEssenceForTargetPoints && !flow.targetsConfirmed) {
    flow.selectedTargets = selectedTargets;
    confirmRulesBoardTargets();
    return;
  }
  const payload = {
    type: "declare_rules_action",
    label: rulesText(activated ? "rulesDefaultActivate" : "rulesDefaultPlay", { card: cardName(flow.source.cardId) }),
    kind: activated ? "activated_effect" : "play_card",
    source: {
      cardId: flow.source.cardId,
      zone: flow.source.zone,
      itemId: (activated || flow.source.playFromField || flow.source.zone === "attached") ? flow.source.itemId : null,
      ...(flow.source.containerId ? { containerId: flow.source.containerId } : {}),
      ...(flow.source.suspensionId ? { suspensionId: flow.source.suspensionId } : {}),
    },
    target: "",
    targets: selectedTargets.map(rulesTargetPayload),
    costNote: "",
    paymentCardIds: rulesBoardSelectedPayments(flow),
    extraEssenceCount: Number(flow.extraEssenceCount || 0),
  };
  if (flow.draft.transcendentPayment !== undefined) payload.transcendentPayment = flow.draft.transcendentPayment;
  const extraTribute = rulesBoardExtraTributeCards(flow).map((entry) => entry.cardId);
  if (extraTribute.length) payload.extraPaymentCardIds = extraTribute;
  if (flow.costCardId) payload.costCardId = flow.costCardId;
  if (flow.draft.encodedAbility?.id) payload.abilityId = flow.draft.encodedAbility.id;
  if (flow.source.placement) payload.placement = flow.source.placement;
  send(payload);
  closeRulesBoardFlow();
}

// A rejected payment/target must not leave the flow locked in "committing":
// go back to where the player was so they can choose again (or decline).
function releaseRulesBoardFlowAfterError() {
  const flow = pendingRulesBoardFlow;
  if (flow?.counterEssencePending) { flow.counterEssencePending = null; renderRulesBoardFlow(); return; }
  if (!flow || flow.stage !== "committing") return;
  flow.stage = flow.previousStage && flow.previousStage !== "committing" ? flow.previousStage : "payment";
  if (flow.stage === "payment") flow.selectedPaymentIndexes = new Set();
  renderRulesBoardFlow();
}
function rulesDraftOffersOptionalTargets(draft) {
  return Number(draft?.targetRules?.min || 0) === 0
    && Number(draft?.targetRules?.max || 0) > 0
    && (draft?.structuredTargets || []).length > 0;
}

function scheduleRulesBoardSubmit() {
  const flow = pendingRulesBoardFlow;
  if (!flow) return;
  if (flow.mode === "stack_copy_target") {
    resolveRulesStackCopyTargets("retarget");
    return;
  }
  flow.previousStage = flow.stage;
  flow.stage = "committing";
  renderRulesBoardFlow();
  window.setTimeout(() => {
    if (pendingRulesBoardFlow === flow && flow.stage === "committing") submitRulesBoardFlow();
  }, 180);
}

function confirmRulesBoardTargets() {
  const flow = pendingRulesBoardFlow;
  if (!flow) return;
  const count = (flow.selectedTargets || []).length;
  if (count < Number(flow.draft.targetRules?.min || 0) || count > Number(flow.draft.targetRules?.max || 1)) return;
  const extra = flow.draft.encodedAbility?.extraEssenceByTargetCount;
  const points = flow.draft.encodedAbility?.extraEssenceForTargetPoints;
  let extraAmount = extra && count >= Number(extra.targetCount) ? Number(extra.amount) : 0;
  if (points) {
    const base = rulesActionPaymentDraft({ ...flow.source, targetExtraEssence: 0 }, flow.draft.card, flow.draft.encodedAbility);
    const total = Math.ceil(Number(cardsById.get(flow.selectedTargets[0]?.cardId)?.points || 0) / Number(points.multiplier || 10));
    extraAmount = Math.max(extraAmount, total - Object.values(base.paymentRequirements).reduce((sum, value) => sum + Number(value || 0), 0));
  }
  if (extraAmount > 0) {
    flow.source.targetExtraEssence = extraAmount;
    Object.assign(flow.draft, rulesActionPaymentDraft(flow.source, flow.draft.card, flow.draft.encodedAbility, flow.draft.transcendentPayment));
    flow.targetsConfirmed = true;
    const selected = rulesBoardSelectedPayments(flow);
    if (!rulesManifestationsCover(selected, flow.draft.essencePlan.remaining)) {
      flow.stage = "payment";
      renderRulesBoardFlow();
      return;
    }
  }
  scheduleRulesBoardSubmit();
}

function armRulesBoardTargets(flow) {
  clearRulesBoardTargets();
  const induceDesertion = flow.draft.encodedAbility?.id === "induce-desertion";
  const firstTarget = (flow.selectedTargets || [])[0];
  if (induceDesertion && firstTarget) {
    const element = rulesTargetElement(firstTarget);
    element?.classList.add("rules-selected-effect-target");
    rulesBoardTargetCleanup.push(() => element?.classList.remove("rules-selected-effect-target"));
  }
  const visibleTargets = [];
  const zoneTargetOffsets = new Map();
  const selectedKeys = new Set(
    (flow.selectedTargets || []).map((target) => target.key)
  );
  const targetGroupIndex = (flow.selectedTargets || []).length;
  const candidates = flow.draft.structuredTargets
    .filter((target) => (
      !flow.draft.targetRules?.groups
      || target.targetGroupIndex === targetGroupIndex
    ))
    .filter((target) => !selectedKeys.has(target.key))
    .filter((target) => rulesDraftTargetCombinationValidClient(flow.draft, [...(flow.selectedTargets || []), target]))
    .filter((target) => !flow.draft.targetRules?.groups || rulesDraftHasTargetsClient(flow.draft, [...(flow.selectedTargets || []), target]))
    .filter((target) => !rulesBoardIngredientTarget(flow, target))
    .filter((target) => !induceDesertion || (firstTarget
      ? battlefieldItemControllerId(target) === battlefieldItemControllerId(firstTarget)
      : flow.draft.structuredTargets.some((support) => support.targetGroupIndex === 1 && support.id !== target.id && battlefieldItemControllerId(support) === battlefieldItemControllerId(target))));
  // several targets without groups (Atavic Introspection: 2 Limbo cards): pick them
  // one by one, sent once the maximum is reached (or confirmed past the minimum)
  const maxTargets = Number(flow.draft.targetRules?.max || 1);
  const minTargets = Number(flow.draft.targetRules?.min || 0);
  const multiPick = !flow.draft.targetRules?.groups && maxTargets > 1;
  const commitTarget = (target) => {
    playRulesVfxTargetLock(rulesTargetElement(target));
    if (multiPick) {
      flow.selectedTargets = [...(flow.selectedTargets || []), target];
      if (flow.draft.encodedAbility?.extraEssenceByTargetCount || minTargets < maxTargets) {
        renderRulesBoardFlow();
      } else if (flow.selectedTargets.length >= Math.min(maxTargets, flow.selectedTargets.length + candidates.length - 1)) {
        scheduleRulesBoardSubmit();
      } else {
        renderRulesBoardFlow();
      }
      return;
    }
    if (flow.draft.targetRules?.groups) {
      flow.selectedTargets = [...(flow.selectedTargets || []), target];
      if (flow.selectedTargets.length < flow.draft.targetRules.groups.length) {
        renderRulesBoardFlow();
      } else {
        scheduleRulesBoardSubmit();
      }
    } else {
      submitRulesBoardFlow(target);
    }
  };
  // Choosing a player: a small popup with one button per player (me / opponent)
  if (candidates.length && candidates.every((target) => target.kind === "player")) {
    const popup = document.createElement("div");
    popup.className = "log-panel rules-choice-panel rules-player-target-panel cards-screen player-screen effect-screen";
    const sourceCard = flow.draft.card;
    const sourceImage = sourceCard?.id ? cardImage(sourceCard.id) : "";
    const sourceEffect = sourceCard ? cardField(sourceCard, "effect") : "";
    popup.innerHTML = `<div class="box${sourceImage ? " has-source" : ""}">
      ${sourceImage ? `<span class="rules-choice-source" title="${esc(cardName(sourceCard.id))}"><img src="${esc(sourceImage)}" alt="${esc(cardName(sourceCard.id))}"></span>` : ""}
      ${sourceEffect ? `<p class="rules-choice-effect">${rulesActiveAbilityMarkup(flow.choice?.sourceAbilityId) || esc(sourceEffect)}</p>` : ""}
      <div class="rules-choice-options">
        ${candidates.map((target) => `<button type="button" class="rules-choice-player" data-player-target="${esc(target.key)}" style="--player-tone:${esc(playerColor(target.playerId))}">${esc(target.playerId === myPlayerId ? t("rulesTargetSelf") : t("rulesTargetOpponent"))} · ${esc(rulesPlayerName(target.playerId))}</button>`).join("")}
      </div>
    </div>`;
    document.body.appendChild(popup);
    popup.querySelectorAll("[data-player-target]").forEach((button) => {
      button.onclick = () => commitTarget(candidates.find((target) => target.key === button.dataset.playerTarget));
    });
    rulesBoardTargetCleanup.push(() => popup.remove());
    return;
  }
  rulesBoardZoneCandidates = candidates;
  // Choosing among public-zone cards (Limbo, Exile...) that have no spot on the board: the cards-only screen;
  // a click on a pile during the choice (rulesBoardPickFromPile) shows that pile's cards there too
  const inPickedPile = (target) => target.kind === "zone_card" && `${target.containerId}:${target.zone}` === flow.zonePickPile;
  if (flow.zonePickPile && ![...(flow.selectedTargets || []), ...candidates].some(inPickedPile)) flow.zonePickPile = null;
  const pilePick = Boolean(flow.zonePickPile);
  const pickCandidates = pilePick ? candidates.filter(inPickedPile) : candidates;
  const zoneChoices = [...(flow.selectedTargets || []), ...pickCandidates];
  if (
    zoneChoices.length
    && (pilePick || zoneChoices.every((target) => target.kind === "zone_card" && target.zone !== "hand"))
  ) {
    const popup = document.createElement("div");
    popup.className = "log-panel rules-choice-panel rules-zone-target-panel cards-screen zone-pick-screen effect-screen";
    const sourceCard = flow.draft.card;
    const sourceImage = sourceCard?.id ? cardImage(sourceCard.id) : "";
    const sourceEffect = sourceCard ? cardField(sourceCard, "effect") : "";
    popup.innerHTML = `<div class="box${sourceImage ? " has-source" : ""}">
      ${sourceImage ? `<span class="rules-choice-source" title="${esc(cardName(sourceCard.id))}"><img src="${esc(sourceImage)}" alt="${esc(cardName(sourceCard.id))}"></span>` : ""}
      ${sourceEffect ? `<p class="rules-choice-effect">${esc(sourceEffect)}</p>` : ""}
      <div class="rules-choice-options has-card-picker">
        ${zoneChoices.map((target) => {
          const picked = selectedKeys.has(target.key);
          return `<button type="button" class="rules-choice-card${picked ? " is-selected" : ""}" ${picked ? "data-zone-unpick" : "data-zone-pick"}="${esc(target.key)}" title="${esc(cardName(target.cardId))}">
          <img src="${esc(cardImage(target.cardId))}" alt="${esc(cardName(target.cardId))}">
          <span>${esc(rulesPlayerName(target.containerId))} · ${esc(t(target.zone))}</span>
        </button>`;
        }).join("")}
      </div>
      ${document.querySelector("#gameScreen.ui-beta") ? `<div class="ep-zone-copy"><span class="ep-zone-tag">${esc(t("epTagEffect"))}</span><strong>${esc(sourceCard ? cardName(sourceCard.id) : "")}</strong><span class="ep-zone-hint">${esc(t("epZonePickHint"))}</span></div>` : ""}
      <div class="rules-zone-pick-actions">${pilePick ? `<button type="button" data-zone-pick-back>${esc(t("rulesZonePickBack"))}</button>` : ""}<button type="button" class="primary" data-zone-pick-confirm ${(flow.selectedTargets || []).length >= minTargets ? "" : "disabled"}>${esc(t("confirm"))} (${(flow.selectedTargets || []).length}/${maxTargets})</button></div>
    </div>`;
    // the beta table: the same effect bar above the hand, the cards in a scene above it
    if (document.querySelector("#gameScreen.ui-beta") && typeof effectPromptAnchor === "function") {
      const anchor = effectPromptAnchor();
      popup.classList.add("ep-zone-bar");
      popup.style.setProperty("--ep-bottom", `${anchor.bottom}px`);
      popup.style.setProperty("--ep-x", `${anchor.x}px`);
      popup.style.setProperty("--ep-field-w", `${anchor.width}px`);
    }
    document.body.appendChild(popup);
    popup.querySelectorAll("[data-zone-pick]").forEach((button) => {
      button.onclick = () => {
        const target = pickCandidates.find((target) => target.key === button.dataset.zonePick);
        if (!multiPick) flow.selectedTargets = [target];
        else if ((flow.selectedTargets || []).length < maxTargets) flow.selectedTargets = [...(flow.selectedTargets || []), target];
        renderRulesBoardFlow();
      };
    });
    popup.querySelectorAll("[data-zone-unpick]").forEach((button) => {
      button.onclick = () => {
        flow.selectedTargets = (flow.selectedTargets || []).filter((target) => target.key !== button.dataset.zoneUnpick);
        renderRulesBoardFlow();
      };
    });
    const zoneBack = popup.querySelector("[data-zone-pick-back]");
    if (zoneBack) zoneBack.onclick = () => { flow.zonePickPile = null; renderRulesBoardFlow(); };
    const zoneConfirm = popup.querySelector("[data-zone-pick-confirm]");
    if (zoneConfirm) zoneConfirm.onclick = () => { zoneConfirm.disabled = true; confirmRulesBoardTargets(); };
    rulesBoardTargetCleanup.push(() => popup.remove());
    return;
  }
  if ((flow.selectedTargets || []).length >= maxTargets) return;
  // Limbo/Exile cards offered next to field targets (Exile: "on the field or in a Limbo")
  // have no spot on the board: each pile lays them out in a row beside it, never overlapping
  const zoneTargetCounts = new Map();
  candidates.forEach((target) => {
    if (target.kind !== "zone_card" || rulesTargetElement(target)) return;
    const pileKey = `${target.containerId}:${target.zone}`;
    zoneTargetCounts.set(pileKey, (zoneTargetCounts.get(pileKey) || 0) + 1);
  });
  candidates.forEach((target) => {
    let element = rulesTargetElement(target);
    let temporaryTarget = false;
    if (!element && target.kind === "zone_card") {
      const pile = $$('[data-field-pile]').find((candidate) => candidate.dataset.fieldPile === `${target.containerId}:${target.zone}`);
      const pileRect = pile?.getBoundingClientRect();
      if (pileRect?.width) {
        const pileKey = `${target.containerId}:${target.zone}`;
        const offset = zoneTargetOffsets.get(pileKey) || 0;
        zoneTargetOffsets.set(pileKey, offset + 1);
        element = document.createElement("button");
        element.type = "button";
        element.className = "rules-zone-target-card";
        element.title = cardName(target.cardId);
        element.innerHTML = `<img src="${esc(cardImage(target.cardId))}" alt="${esc(cardName(target.cardId))}">`;
        const width = window.innerHeight < 520 ? 56 : 72;
        const height = Math.round(width * 7 / 5);
        const step = width + 6;
        const perRow = Math.max(1, Math.floor((window.innerWidth - 24 + 6) / step));
        const rowCount = Math.min(zoneTargetCounts.get(pileKey) || 1, perRow);
        const rowWidth = rowCount * step - 6;
        const rightSide = pileRect.left + pileRect.width / 2 > window.innerWidth / 2;
        const start = Math.max(12, Math.min(window.innerWidth - rowWidth - 12, rightSide ? pileRect.right - rowWidth : pileRect.left));
        const column = offset % perRow;
        const row = Math.floor(offset / perRow);
        element.style.width = `${width}px`;
        element.style.left = `${start + (rightSide ? rowCount - 1 - column : column) * step}px`;
        element.style.top = `${Math.min(window.innerHeight - height - 4, Math.max(58, pileRect.top - height - 12) + row * (height + 6))}px`;
        document.body.appendChild(element);
        temporaryTarget = true;
      }
    }
    if (!element) return;
    visibleTargets.push(target);
    rulesBoardArmedElements.push(element);
    element.classList.add("rules-valid-target");
    const reticle = document.createElement("span");
    reticle.className = "rules-target-reticle";
    reticle.setAttribute("aria-hidden", "true");
    element.appendChild(reticle);
    const select = (event) => {
      event.preventDefault();
      event.stopPropagation();
      commitTarget(target);
    };
    element.addEventListener("pointerdown", select, true);
    rulesBoardTargetCleanup.push(() => {
      element.classList.remove("rules-valid-target");
      reticle.remove();
      element.removeEventListener("pointerdown", select, true);
      if (temporaryTarget) element.remove();
    });
  });
  if (!visibleTargets.length) {
    // every legal target already chosen (one card in the Interzone for "up to 3"):
    // nothing left to pick, so the choice is sent as it stands
    if (
      flow.mode === "trigger_target" && multiPick && !candidates.length
      && (flow.selectedTargets || []).length >= Math.max(1, minTargets)
    ) {
      scheduleRulesBoardSubmit();
      return;
    }
    $("#rulesFlowInstruction").textContent = t("rulesBoardNoVisibleTarget");
    return;
  }
  rulesBoardPointerMove = updateRulesTargetArrow;
  document.addEventListener("pointermove", rulesBoardPointerMove, { passive: true });
  const first = rulesTargetElement(visibleTargets[0]);
  const rect = first?.getBoundingClientRect();
  if (rect) updateRulesTargetArrow({ clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2 });
}

function appendRulesCounterEssenceOptions(flow, remaining) {
  const counterSources = rulesCounterEssenceSources().filter((source) => Number(remaining[source.temperament] || 0) > 0 || Number(remaining.hollow || 0) > 0);
  if (!counterSources.length) return;
  const choices = document.createElement("div");
  choices.className = "rules-counter-essence-options";
  choices.innerHTML = `<p>${esc(t("rulesCounterEssenceOptional"))}</p>${counterSources.map((source, index) => `<button type="button" data-spend-counter-essence="${index}" ${flow.counterEssencePending ? "disabled" : ""}><img src="${esc(temperamentSymbol(source.temperament))}" alt="">${esc(t("rulesUseEssenceCounter"))} · ${esc(cardName(source.item.cardId))} (${source.count})</button>`).join("")}`;
  $("#rulesFlowCost").appendChild(choices);
  choices.querySelectorAll("[data-spend-counter-essence]").forEach((button) => {
    button.onclick = () => {
      const source = counterSources[Number(button.dataset.spendCounterEssence)];
      if (flow.counterEssencePending) return;
      flow.counterEssencePending = { itemId: source.item.id, counters: JSON.stringify(source.item.counters || {}) };
      choices.querySelectorAll("button").forEach((candidate) => { candidate.disabled = true; });
      send({ type: "spend_counter_essence", itemId: source.item.id, abilityId: source.ability.id });
    };
  });
}

function advanceRulesBoardFlow() {
  const flow = pendingRulesBoardFlow;
  if (!flow) return;
  if (flow.targetsConfirmed) { scheduleRulesBoardSubmit(); return; }
  if (flow.draft.encodedAbility?.additionalCost && !flow.costCardId) {
    flow.stage = "cost_card";
    renderRulesBoardFlow();
    return;
  }
  if (
    (rulesBoardOptionalExtraEssenceMax(flow) > 0 || flow.draft.extraTributeCards?.length)
    && !flow.extraEssenceConfirmed
  ) {
    flow.stage = "extra_essence";
    renderRulesBoardFlow();
    return;
  }
  const needsTarget = Number(flow.draft.targetRules?.min || 0) > 0
    || rulesDraftOffersOptionalTargets(flow.draft);
  if (needsTarget) {
    flow.stage = "target";
    renderRulesBoardFlow();
    return;
  }
  scheduleRulesBoardSubmit();
}

function rulesBoardPaymentKey(ctx) {
  const flow = pendingRulesBoardFlow;
  if (!flow || flow.stage !== "payment") return undefined;
  const key = ctx.kind === "battlefield" ? `battlefield:${ctx.itemId}`
    : ctx.fromOwnerId !== myPlayerId ? undefined
      : ctx.fromZone === "hand" ? ctx.handIndex : ctx.paymentKey;
  return flow.draft.manifestations.some(entry => entry.selectionKey === key) ? key : undefined;
}

function rulesBoardHandCostCandidates(flow = pendingRulesBoardFlow) {
  const hand = latestState?.players?.[myPlayerId]?.zones?.hand?.cards || [];
  const sourceIndex = flow?.source.zone === "hand"
    ? (flow.source.handIndex ?? hand.indexOf(flow.source.cardId)) : -1;
  const discardWill = flow?.draft.encodedAbility?.additionalCost === "discard_hand_will";
  return hand.map((cardId, index) => ({ cardId, index })).filter(entry => entry.index !== sourceIndex
    && !flow?.selectedPaymentIndexes?.has(entry.index)
    && !flow?.extraTributeIndexes?.has(entry.index)
    && (discardWill ? ["ephemeral_will", "persistent_will"].includes(cardsById.get(entry.cardId)?.type)
      : cardsById.get(entry.cardId)?.type === "manifestation"));
}

// Every card cost uses the same deliberate drop onto the asking card.
function resolveRulesBoardCardDrop(ctx, target) {
  const flow = pendingRulesBoardFlow;
  if (!flow || !["payment", "cost_card", "extra_essence"].includes(flow.stage)) return false;
  if (!target?.closest("#rulesFloatingCard")) return true;
  if (flow.stage === "payment") {
    const key = rulesBoardPaymentKey(ctx);
    if (key !== undefined) toggleRulesBoardPayment(key);
    return true;
  }
  if (ctx.fromOwnerId !== myPlayerId || ctx.fromZone !== "hand") return true;
  if (flow.stage === "cost_card") {
    const candidate = rulesBoardHandCostCandidates(flow).find(entry => entry.index === ctx.handIndex);
    if (candidate) {
      flow.costCardId = candidate.cardId;
      flow.costCardIndex = candidate.index;
      advanceRulesBoardFlow();
    }
  } else {
    const candidate = (flow.draft.extraTributeCards || []).find(entry => entry.index === ctx.handIndex
      && !flow.selectedPaymentIndexes.has(entry.index) && entry.index !== flow.costCardIndex);
    if (candidate) {
      if (!flow.extraTributeIndexes) flow.extraTributeIndexes = new Set();
      if (flow.extraTributeIndexes.has(candidate.index)) flow.extraTributeIndexes.delete(candidate.index);
      else flow.extraTributeIndexes.add(candidate.index);
      renderRulesBoardFlow();
    }
  }
  return true;
}

function toggleRulesBoardPayment(index) {
  const flow = pendingRulesBoardFlow;
  if (!flow || flow.stage !== "payment") return false;
  const candidate = flow.draft.manifestations.find(
    (entry) => entry.selectionKey === index,
  );
  if (!candidate) return false;
  if (flow.selectedPaymentIndexes.has(index)) flow.selectedPaymentIndexes.delete(index);
  else {
    const selected = flow.draft.manifestations.filter((entry) => flow.selectedPaymentIndexes.has(entry.selectionKey));
    if (!rulesTributeSelectionAvailableClient(flow.draft, [...selected, candidate], false)) return true;
    flow.selectedPaymentIndexes.add(index);
  }
  const selected = rulesBoardSelectedPayments(flow);
  const covered = rulesTributeSelectionAvailableClient(flow.draft, flow.draft.manifestations.filter((entry) => flow.selectedPaymentIndexes.has(entry.selectionKey)))
    && rulesManifestationsCover(selected, flow.draft.essencePlan.remaining);
  renderRulesBoardFlow();
  if (!covered) return true;
  if (flow.mode === "stack_payment") return true;
  // several Manifestations may pay together; only a card that could be removed
  // while the Tribute stays fully paid is superfluous (3 + 4 for a 4, not 2 + 3)
  const superfluous = selected.some((_value, skipped) => rulesManifestationsCover(
    selected.filter((_other, position) => position !== skipped),
    flow.draft.essencePlan.remaining,
  ));
  if (superfluous) {
    showToast(t("rulesTributeRedundantError"), true);
    return true;
  }
  advanceRulesBoardFlow();
  return true;
}

let handGhostSignature = "";

let rulesFlowFlipTimer = null;

function refreshRulesBoardAction(flow) {
  const rules = latestState?.rulesEngine;
  const windowId = `${latestState?.phaseTracker?.turn}:${currentPhaseUi().phase?.id}`;
  if (flow.actionWindow && flow.actionWindow !== windowId) return false;
  flow.actionWindow = windowId;
  if (!rules?.enabled || latestState?.ended || isObserver || rules.pendingChoice || rulesImmediateEffectPendingClient()
      || rules.priorityPlayerId !== myPlayerId) return false;
  const source = flow.source;
  const ability = flow.draft.encodedAbility;
  const activated = !source.playFromField && (flow.actionKind === "activated_effect" || source.actionKind === "activated_effect" || source.zone === "battlefield");
  let draft;
  if (activated && source.zone === "battlefield") {
    const item = (latestState?.battlefield || []).find((entry) => entry.id === source.itemId && entry.cardId === source.cardId);
    const currentAbility = rulesActivatedAbilitiesForItem(item).find((entry) => entry.id === ability?.id);
    if (!item || !currentAbility) return false;
    draft = rulesActivatedActionDraft(item, currentAbility)?.draft;
  } else if (activated) {
    draft = rulesZoneActivatedActionDraft(source, ability)?.draft;
  } else {
    const item = (latestState?.battlefield || []).find((entry) => entry.id === source.itemId);
    const present = source.zone === "battlefield" ? item?.cardId === source.cardId && battlefieldItemControllerId(item) === myPlayerId
      : source.zone === "attached" ? battlefieldItemControllerId(item) === myPlayerId && (item?.attachedCards || []).some((entry) => entry.cardId === source.cardId)
      : source.zone === "suspended" ? (rules.suspendedCards || []).some((entry) => entry.id === source.suspensionId && entry.cardId === source.cardId && entry.playableByPlayerId === myPlayerId)
      : (latestState?.players?.[myPlayerId]?.zones?.[source.zone]?.cards || []).includes(source.cardId);
    if (!present) return false;
    const playable = source.tebebe ? tebebeManifestationIsPlayable(item)
      : source.playFromField ? limboWillIsPlayable(source.cardId, true)
      : source.zone === "graveyard" ? limboWillIsPlayable(source.cardId)
      : handCardIsPlayable(source.cardId, source);
    if (!playable) return false;
    draft = buildRulesActionDraft(source);
  }
  if (!draft) return false;
  const targets = rulesStructuredActionTargets(draft.encodedAbility, { sourceItemId: source.itemId, sourceCardId: source.cardId, retargetsStackAction: draft.encodedAbility?.result?.kind === "retarget_stack_action" });
  const selected = (flow.selectedTargets || []).map((target) => targets.structuredTargets.find((entry) => entry.key === target.key && entry.targetGroupIndex === target.targetGroupIndex));
  if (selected.some((target) => !target)) {
    flow.selectedTargets = [];
    flow.targetsConfirmed = false;
    if (["target", "committing"].includes(flow.stage)) flow.stage = "target";
  } else if (flow.selectedTargets) flow.selectedTargets = selected;
  Object.assign(flow.draft, targets);
  const payment = rulesActionPaymentDraft(source, draft.card, draft.encodedAbility, flow.draft.transcendentPayment);
  const paymentSignature = JSON.stringify([payment, latestState?.players?.[myPlayerId]?.zones?.hand?.cards]);
  const paymentState = JSON.stringify([latestState?.tokens, latestState?.battlefield,
    latestState?.players?.[myPlayerId]?.zones, rules.playPermissions, rules.tributePowerOverrides]);
  if (flow.paymentState && flow.paymentState !== paymentState && flow.paymentSignature !== paymentSignature) {
    flow.selectedPaymentIndexes.clear();
    flow.extraTributeIndexes?.clear();
    flow.costCardId = null;
    flow.costCardIndex = null;
    flow.targetsConfirmed = false;
    Object.assign(flow.draft, payment);
    flow.stage = rulesInitialActionStage(flow.draft);
  }
  flow.paymentState = paymentState;
  flow.paymentSignature = paymentSignature;
  return true;
}

function renderRulesBoardFlow() {
  if (pendingRulesBoardFlow) claimRulesPriorityIfAnswering();
  const counterFlow = pendingRulesBoardFlow;
  if (counterFlow?.counterEssencePending) {
    const pending = counterFlow.counterEssencePending;
    const source = (latestState?.battlefield || []).find((item) => item.id === pending.itemId);
    const now = JSON.stringify(source?.counters || {});
    if (now !== pending.counters) {
      counterFlow.counterEssencePending = null;
        const ability = counterFlow.mode === "stack_payment" ? { tribute: counterFlow.choice.payment } : counterFlow.draft.encodedAbility;
        Object.assign(counterFlow.draft, rulesActionPaymentDraft(counterFlow.source, counterFlow.draft.card, ability, counterFlow.draft.transcendentPayment));
      counterFlow.selectedPaymentIndexes.clear();
        const nextStage = rulesInitialActionStage(counterFlow.draft);
        counterFlow.stage = counterFlow.mode === "stack_payment" && nextStage !== "essence_allocation" ? "payment" : nextStage;
      if (counterFlow.stage === "target") { advanceRulesBoardFlow(); return; }
    }
  }
  const ghostSignature = pendingRulesBoardFlow?.stage === "payment"
    ? [...pendingRulesBoardFlow.selectedPaymentIndexes].join(",") + "|" + (pendingRulesBoardFlow.draft?.manifestations || []).filter((entry) => entry.zone === "graveyard").map((entry) => entry.selectionKey).join(",")
    : "";
  if (ghostSignature !== handGhostSignature) {
    handGhostSignature = ghostSignature;
    renderHandTray();
  }
  syncRulesStackCopyBoardFlow();
  syncRulesStackPaymentBoardFlow();
  syncRulesChainBoardFlow();
  syncRulesTriggerTargetBoardFlow();
  const flow = pendingRulesBoardFlow;
  const panel = $("#rulesBoardFlow");
  // paying or chaining from the hand (tribute, card cost, Advocate of Catharsis): the hand rises above the dark screen
  document.body.classList.toggle("flow-uses-hand", Boolean(
    flow && flow.mode !== "stack_copy_target" && (flow.mode === "chain" || ["essence_allocation", "payment", "cost_card", "extra_essence"].includes(flow.stage)),
  ));
  if (!flow || !panel) {
    panel?.classList.add("hidden");
    return;
  }
  const flipWait = rulesAnimationsBusyFor();
  if (flipWait > 0 && ["trigger_target", "chain", "stack_copy_target", "stack_payment"].includes(flow.mode)) {
    // effect windows wait for the reveal flip to end
    panel.classList.add("hidden");
    clearTimeout(rulesFlowFlipTimer);
    rulesFlowFlipTimer = setTimeout(() => { rulesFlowFlipTimer = null; renderRulesBoardFlow(); }, Math.min(flipWait + 30, 2500));
    return;
  }
  if (flow.mode === "action" && !refreshRulesBoardAction(flow)) {
    closeRulesBoardFlow();
    return;
  }
  panel.classList.remove("hidden");
  // a payment or a target asked by an effect answers in the effect bar above the hand, the table stays visible
  const effectBar = ["stack_payment", "trigger_target", "stack_copy_target", "chain"].includes(flow.mode)
    && document.querySelector("#gameScreen.ui-beta") && typeof effectPromptAnchor === "function";
  panel.classList.toggle("ep-flow", Boolean(effectBar));
  if (effectBar) {
    const anchor = effectPromptAnchor();
    panel.style.setProperty("--ep-bottom", `${anchor.bottom}px`);
    panel.style.setProperty("--ep-x", `${anchor.x}px`);
    panel.style.setProperty("--ep-field-w", `${anchor.width}px`);
    const tag = t(flow.mode === "stack_payment" ? "epTagCost" : flow.mode === "trigger_target" ? "epTagTriggered" : "epTagEffect");
    panel.style.setProperty("--ep-tag-text", JSON.stringify(tag));
  }
  const dropHint = $("#rulesCardDropHint");
  dropHint.hidden = !["payment", "cost_card", "extra_essence"].includes(flow.stage);
  dropHint.textContent = t("rulesDragCardToEffect");
  const stackDecision = ["stack_payment", "stack_copy_target"].includes(flow.mode);
  panel.classList.toggle("is-stack-payment", stackDecision);
  // pre-play choices (payment, cost card, extra essence) open in the middle of the screen; board targets keep the side card
  // paying a Tribute asked by an effect (stack_payment) uses the same centred dark screen, with the hand above it
  panel.classList.toggle("is-centered", flow.mode !== "stack_copy_target" && ["choice", "essence_allocation", "payment", "cost_card", "extra_essence", "committing"].includes(flow.stage));
  panel.classList.toggle("is-guided-target", flow.stage === "target" && (flow.draft.encodedAbility?.id === "induce-desertion" || Boolean(rulesActiveAbilityEffect(flow.choice?.sourceAbilityId))));
  $("#rulesFloatingCardImg").src = cardImage(flow.source.cardId);
  $("#rulesFloatingCardImg").alt = cardName(flow.source.cardId);
  $("#rulesFloatingCardName").textContent = cardName(flow.source.cardId);
  $("#rulesFlowCancelBtn").classList.toggle(
    "hidden",
    stackDecision
    || flow.mode === "trigger_target"
    || (flow.mode === "chain" && !flow.optional),
  );
  $("#rulesFlowCancelBtn").title = t(flow.mode === "chain" ? "rulesChainDecline" : "cancel");
  $("#rulesFlowCancelBtn").setAttribute("aria-label", $("#rulesFlowCancelBtn").title);
  $("#rulesFlowChoiceActions").classList.toggle("hidden", !stackDecision);
  $("#rulesFlowPayBtn").classList.toggle("hidden", flow.mode === "stack_copy_target");

  const essence = flow.draft.essencePlan.spent;
  const essenceItems = Object.entries(essence).filter(([, amount]) => amount > 0);
  $("#rulesBoardEssence").classList.toggle("hidden", !essenceItems.length || flow.stage !== "payment");
  $("#rulesBoardEssence").innerHTML = essenceItems.map(([temperament, amount]) => `
    <span><img src="${esc(temperamentSymbol(temperament))}" alt="">${esc(t("essence"))} ×${amount}</span>`).join("");

  $$('[data-hand-card]').forEach((element) => {
    const index = Number(element.dataset.handIndex);
    const candidate = flow.stage === "payment" ? flow.draft.manifestations.some(entry => entry.selectionKey === index)
      : flow.stage === "cost_card" ? rulesBoardHandCostCandidates(flow).some(entry => entry.index === index)
        : flow.stage === "extra_essence" && (flow.draft.extraTributeCards || []).some(entry => entry.index === index && !flow.selectedPaymentIndexes.has(index) && entry.index !== flow.costCardIndex);
    element.classList.toggle("is-tribute-candidate", candidate);
    element.classList.toggle("is-tribute-selected", candidate && (flow.stage === "extra_essence" ? flow.extraTributeIndexes?.has(index) : flow.selectedPaymentIndexes.has(index)));
    const chainCandidate = flow.mode === "chain"
      && flow.fromZone === "hand"
      && rulesChainCardEligible(element.dataset.handCard);
    element.classList.toggle("is-chain-candidate", chainCandidate);
  });
  $$(".bf-card[data-item-id]").forEach((element) => {
    const selectionKey = `battlefield:${element.dataset.itemId}`;
    const candidate = flow.stage === "payment"
      && flow.draft.manifestations.some(
        (entry) => entry.selectionKey === selectionKey,
      );
    element.classList.toggle("is-tribute-candidate", candidate);
    element.classList.toggle(
      "is-tribute-selected",
      candidate && flow.selectedPaymentIndexes.has(selectionKey),
    );
  });

  if (flow.mode === "chain") {
    $$('[data-zone-card]').forEach((element) => {
      const [containerId, zone, cardId] = splitZoneCardKey(element.dataset.zoneCard);
      element.classList.toggle("is-chain-candidate", (
        containerId === myPlayerId
        && zone === flow.fromZone
        && rulesChainCardEligible(cardId)
      ));
    });
    $("#rulesBoardEssence").classList.add("hidden");
    $("#rulesFlowInstruction").textContent = rulesText("rulesChainChooseInstruction", {
      zone: t(flow.fromZone),
    });
    $("#rulesFlowCost").innerHTML = `<div class="rules-flow-cost-row"><span>${esc(t("rulesChainResultLabel"))}</span><strong>${esc(t("rulesChainResult"))}</strong></div>`;
    if (flow.optional) {
      // no question beforehand: drag a card from the hand, or pass
      $("#rulesFlowChoiceActions").classList.remove("hidden");
      const passButton = $("#rulesFlowDeclineBtn");
      passButton.hidden = false;
      passButton.disabled = false;
      passButton.textContent = t("passPhase");
      $("#rulesFlowPayBtn").classList.add("hidden");
    }
    clearRulesBoardTargets();
    return;
  }

  if (flow.mode === "stack_copy_target") {
    const declineButton = $("#rulesFlowDeclineBtn");
    declineButton.hidden = false;
    declineButton.textContent = t("rulesKeepCopiedTargets");
    declineButton.disabled = flow.stage === "committing";
    $("#rulesFlowInstruction").textContent = rulesText("rulesCopyChooseTargetInstruction", {
      card: cardName(flow.choice.targetCardId),
    });
    const original = (flow.choice.originalTargets || []).map(rulesActionTargetRef).join(", ");
    const selected = flow.selectedTargets || [];
    const targetRules = flow.draft.targetRules || {};
    const canConfirm = !targetRules.groups && Number(targetRules.max || 0) > 1;
    $("#rulesFlowCost").innerHTML = `<div class="rules-flow-cost-row"><span>${esc(t("rulesCurrentTarget"))}</span><strong>${original || esc(t("rulesNoTargetRequired"))}</strong></div>${canConfirm ? `<div class="rules-zone-pick-actions"><button type="button" class="primary" id="rulesConfirmTargets" ${selected.length >= Number(targetRules.min || 0) ? "" : "disabled"}>${esc(t("confirm"))} (${selected.length}/${targetRules.max})</button></div>` : ""}`;
    const confirmTargets = $("#rulesConfirmTargets");
    if (confirmTargets) confirmTargets.onclick = confirmRulesBoardTargets;
    if (flow.stage === "committing") clearRulesBoardTargets();
    else armRulesBoardTargets(flow);
    return;
  }
  if (flow.mode === "trigger_target") {
    const activeEffect = rulesActiveAbilityMarkup(flow.choice.sourceAbilityId);
    if (activeEffect) $("#rulesFlowInstruction").innerHTML = activeEffect;
    else $("#rulesFlowInstruction").textContent = rulesText("rulesTriggerChooseTargetInstruction", { card: cardName(flow.choice.sourceCardId) });
    // "up to N targets" (Echo of the Wilds: 1 to 3 cards of your Interzone):
    // a Confirm button once the minimum is chosen, or the choice could only
    // end with N different targets (26/11: 1 card in the Interzone, stuck).
    const selected = flow.selectedTargets || [];
    const targetRules = flow.draft.targetRules || {};
    const canConfirm = flow.stage !== "committing" && !targetRules.groups && Number(targetRules.max || 0) > 1;
    $("#rulesFlowCost").innerHTML = canConfirm
      ? `<div class="rules-zone-pick-actions"><button type="button" class="primary" id="rulesConfirmTargets" ${selected.length >= Number(targetRules.min || 0) ? "" : "disabled"}>${esc(t("confirm"))} (${selected.length}/${targetRules.max})</button></div>`
      : "";
    const confirmTargets = $("#rulesConfirmTargets");
    if (confirmTargets) confirmTargets.onclick = confirmRulesBoardTargets;
    if (flow.stage === "committing") clearRulesBoardTargets();
    else armRulesBoardTargets(flow);
    return;
  }

  if (flow.mode === "stack_payment" && flow.stage !== "essence_allocation") {
    const selected = rulesBoardSelectedPayments(flow);
    const remaining = rulesRemainingAfterManifestations(selected, flow.draft.essencePlan.remaining);
    const covered = Object.values(remaining).every((amount) => amount <= 0);
    const canPay = Number.isFinite(rulesBoardMinimumPaymentCount(flow));
    const payButton = $("#rulesFlowPayBtn");
    const declineButton = $("#rulesFlowDeclineBtn");
    $("#rulesFlowInstruction").textContent = rulesText(
      flow.choice.kind === "effect_memory_payment"
        ? "rulesMemoryPaymentInstruction"
        : flow.choice.kind === "immediate_effect_payment"
          ? "rulesImmediatePaymentInstruction"
        : flow.choice.kind === "effect_payment"
          ? "rulesEffectPaymentInstruction"
        : "rulesStackPaymentInstruction", {
      source: cardName(flow.choice.sourceCardId),
      target: cardName(flow.choice.targetCardId),
    });
    const inBar = panel.classList.contains("ep-flow");
    const spentAny = Object.values(essence).some((amount) => amount > 0);
    // in the effect bar: what is still due first, the Essences only once some are spent
    $("#rulesFlowCost").innerHTML = inBar ? `
      <div class="rules-flow-cost-row ep-pay-due"><span>${esc(t("rulesTributeRemaining"))}</span>${covered ? `<strong class="ep-pay-covered">${esc(t("epPayCovered"))}</strong>` : rulesTributeUnitsHtml(remaining, "")}</div>
      ${spentAny ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesEssenceUsed"))}</span>${rulesTributeUnitsHtml(essence, "")}</div>` : ""}` : `
      <div class="rules-flow-cost-row"><span>${esc(t("rulesEssenceUsed"))}</span>${rulesTributeUnitsHtml(essence, t("rulesNoEssenceUsed"))}</div>
      <div class="rules-flow-cost-row"><span>${esc(t("rulesTributeRemaining"))}</span>${rulesTributeUnitsHtml(remaining, t("rulesCoveredByEssence"))}</div>`;
    if (inBar) $("#rulesCardDropHint").textContent = t("epPayHint");
    declineButton.textContent = rulesStackPaymentDeclineLabel(flow.choice);
    payButton.textContent = t(
      covered
        ? flow.choice.kind === "effect_memory_payment"
          ? "rulesPayAndPreventReturn"
          : flow.choice.kind === "immediate_effect_payment"
            ? "rulesPayAndContinueConfrontation"
          : flow.choice.kind === "effect_payment"
            ? "rulesPayAndPreventEffect"
          : "rulesPayAndKeepStack"
        : canPay ? (inBar ? "epPay" : "rulesSelectPayment") : "rulesCannotPay"
    );
    payButton.disabled = !covered || flow.stage === "committing";
    declineButton.disabled = flow.stage === "committing";
    declineButton.hidden = Boolean(flow.choice.mustPay);
    appendRulesCounterEssenceOptions(flow, remaining);
    if (flow.draft.transcendentPayment !== undefined) {
      const changeWhite = document.createElement("button");
      changeWhite.type = "button";
      changeWhite.id = "rulesChangeWhitePayment";
      changeWhite.textContent = t("rulesChangeWhitePayment");
      changeWhite.onclick = () => { flow.stage = "essence_allocation"; renderRulesBoardFlow(); };
      $("#rulesFlowCost").appendChild(changeWhite);
    }
    clearRulesBoardTargets();
    return;
  }

  if (flow.stage === "essence_allocation") {
    $("#rulesFlowPayBtn").classList.add("hidden");
    if (flow.mode === "stack_payment") {
      const declineButton = $("#rulesFlowDeclineBtn");
      declineButton.hidden = Boolean(flow.choice.mustPay);
      declineButton.disabled = false;
      declineButton.textContent = rulesStackPaymentDeclineLabel(flow.choice);
    }
    const choice = flow.draft.essencePlan.transcendentChoice;
    const allocation = flow.transcendentAllocation ||= { ...(flow.draft.transcendentPayment || {}) };
    const colours = Object.keys(choice.requirements).filter((colour) => choice.requirements[colour] > 0);
    $("#rulesFlowInstruction").textContent = rulesText("rulesWhiteEssenceInstruction", { count: choice.amount });
    $("#rulesFlowCost").innerHTML = colours.map((colour) => {
      const name = t(`temperament${colour[0].toUpperCase()}${colour.slice(1)}`);
      const maximum = Math.min(choice.amount, choice.requirements[colour]);
      return `<div class="rules-flow-cost-row rules-white-essence-row"><label for="rulesWhite-${colour}"><img src="${esc(temperamentSymbol(colour))}" alt="">${esc(name)}</label><div class="number-stepper"><button type="button" data-white-minus="${colour}" aria-label="${esc(`${t("decrease")} · ${name}`)}">−</button><input id="rulesWhite-${colour}" data-white-colour="${colour}" type="number" min="0" max="${maximum}" value="${allocation[colour] || 0}" aria-label="${esc(name)}"><button type="button" data-white-plus="${colour}" aria-label="${esc(`${t("increase")} · ${name}`)}">+</button></div></div>`;
    }).join("") + `<div class="rules-flow-cost-row"><span>${esc(t("rulesTributeRemaining"))}</span><span id="rulesWhiteRemaining"></span></div><button type="button" class="primary" id="rulesWhiteConfirm">${esc(t("confirm"))}</button>`;
    const update = (colour, value) => {
      allocation[colour] = Math.max(0, Math.min(Math.floor(Number(value) || 0), choice.amount, choice.requirements[colour]));
      $(`#rulesWhite-${colour}`).value = allocation[colour];
      const total = colours.reduce((sum, key) => sum + Number(allocation[key] || 0), 0);
      $("#rulesWhiteConfirm").disabled = total !== choice.amount;
      const remaining = Object.fromEntries(colours.map((key) => [key, choice.requirements[key] - Number(allocation[key] || 0)]));
      $("#rulesWhiteRemaining").innerHTML = rulesTributeUnitsHtml(remaining, t("rulesCoveredByEssence"));
    };
    for (const colour of colours) {
      $(`#rulesWhite-${colour}`).oninput = (event) => update(colour, event.target.value);
      $(`[data-white-minus="${colour}"]`).onclick = () => update(colour, Number(allocation[colour] || 0) - 1);
      $(`[data-white-plus="${colour}"]`).onclick = () => update(colour, Number(allocation[colour] || 0) + 1);
    }
    update(colours[0], allocation[colours[0]] || 0);
    $("#rulesWhiteConfirm").onclick = () => {
      const payment = Object.fromEntries(colours.filter((key) => allocation[key] > 0).map((key) => [key, allocation[key]]));
      if (Object.values(payment).reduce((sum, value) => sum + value, 0) !== choice.amount) return;
      Object.assign(flow.draft, rulesActionPaymentDraft(flow.source, flow.draft.card, flow.draft.encodedAbility, payment));
      flow.selectedPaymentIndexes.clear();
      if (flow.mode === "stack_payment" || Object.values(flow.draft.essencePlan.remaining).some((amount) => amount > 0)) {
        flow.stage = "payment";
        renderRulesBoardFlow();
      } else advanceRulesBoardFlow();
    };
    clearRulesBoardTargets();
    return;
  }

  if (flow.stage === "payment") {
    const selected = rulesBoardSelectedPayments(flow);
    const remaining = rulesRemainingAfterManifestations(selected, flow.draft.essencePlan.remaining);
    $("#rulesFlowInstruction").textContent = t("rulesBoardPayInstruction");
    const sourceCost = flow.draft.encodedAbility?.exhaustSource
      ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesExhaustSourceCost"))}</strong></div>`
      : flow.draft.encodedAbility?.sacrificeSource
        ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesSacrificeSourceCost"))}</strong></div>`
        : "";
    $("#rulesFlowCost").innerHTML = `${sourceCost}
      <div class="rules-flow-cost-row"><span>${esc(t("rulesEssenceUsed"))}</span>${rulesTributeUnitsHtml(essence, t("rulesNoEssenceUsed"))}</div>
      <div class="rules-flow-cost-row"><span>${esc(t("rulesTributeRemaining"))}</span>${rulesTributeUnitsHtml(remaining, t("rulesCoveredByEssence"))}</div>${flow.draft.transcendentPayment !== undefined ? `<button type="button" id="rulesChangeWhitePayment">${esc(t("rulesChangeWhitePayment"))}</button>` : ""}`;
    const changeWhite = $("#rulesChangeWhitePayment");
    if (changeWhite) changeWhite.onclick = () => { flow.stage = "essence_allocation"; renderRulesBoardFlow(); };
    appendRulesCounterEssenceOptions(flow, remaining);
    clearRulesBoardTargets();
    return;
  }

  if (flow.stage === "cost_card") {
    const choices = rulesBoardHandCostCandidates(flow);
    const discardCost = flow.draft.encodedAbility?.additionalCost === "discard_hand_will";
    $("#rulesBoardEssence").classList.add("hidden");
    $("#rulesFlowInstruction").textContent = t(
      choices.length
        ? (discardCost ? "rulesCostWillInstruction" : "rulesCostCardInstruction")
        : (discardCost ? "rulesCostWillNone" : "rulesCostCardNone"),
    );
    // Use the real, highlighted hand cards instead of a second clickable picker.
    $("#rulesFlowCost").innerHTML = "";
    clearRulesBoardTargets();
    return;
  }

  if (flow.stage === "extra_essence") {
    const max = rulesBoardOptionalExtraEssenceMax(flow);
    // the Tribute's surplus starts spent on Tokens; a click on the spent pile gives it back
    const surplus = rulesBoardTributeSurplus(flow);
    if (flow.extraEssenceSurplus !== surplus) {
      flow.extraEssenceSurplus = surplus;
      flow.extraEssenceCount = Math.min(max, surplus);
    }
    const current = Math.max(
      0, Math.min(Number(flow.extraEssenceCount || 0), max),
    );
    flow.extraEssenceCount = current;
    if (!flow.extraTributeIndexes) flow.extraTributeIndexes = new Set();
    const extraCandidates = (flow.draft.extraTributeCards || []).filter(
      (entry) => !flow.selectedPaymentIndexes?.has(entry.index) && entry.index !== flow.costCardIndex,
    );
    const extraTributePower = rulesBoardExtraTributeCards(flow)
      .reduce((sum, entry) => sum + Math.max(0, Number(entry.power || 0)), 0);
    const temperament = flow.draft.encodedAbility?.optionalExtraEssence?.temperament || "hollow";
    const symbol = temperamentSymbol(temperament);
    const extraCardsHtml = extraCandidates.length ? `
      <div class="rules-flow-cost-row rules-extra-tribute-row">
        <span>${esc(t("rulesOptionalExtraCards"))}</span>
        <strong class="rules-extra-tribute-count">${flow.extraTributeIndexes.size}/${extraCandidates.length}${extraTributePower ? `<span class="rules-extra-tribute-power"><img src="${esc(symbol)}" alt="">+${extraTributePower}</span>` : ""}</strong>
      </div>` : "";
    $("#rulesBoardEssence").classList.add("hidden");
    $("#rulesFlowInstruction").textContent = rulesText(
      "rulesOptionalExtraEssenceInstruction",
      { max },
    );
    $("#rulesFlowCost").innerHTML = `${extraCardsHtml}
      <div class="rules-flow-cost-row rules-extra-essence-row"${max > 0 || extraTributePower > 0 ? "" : " hidden"}>
        <span>${esc(t("rulesOptionalExtraEssence"))}</span>
        <div class="rules-extra-essence-pools">
          <button type="button" class="rules-extra-essence-pool" id="rulesExtraEssenceAvailable" ${current >= max ? "disabled" : ""} aria-label="${esc(t("increase"))}" title="${esc(t("increase"))}">
            <img src="${esc(symbol)}" alt=""><span>×${max - current}<small>${esc(t("rulesExtraEssenceLeft"))}</small></span>
          </button>
          <button type="button" class="rules-extra-essence-pool is-spent" id="rulesExtraEssenceSpent" ${current <= 0 ? "disabled" : ""} aria-label="${esc(t("decrease"))}" title="${esc(t("decrease"))}">
            <img src="${esc(symbol)}" alt=""><span>×${current}<small>${esc(t("rulesExtraEssenceSpent"))}</small></span>
          </button>
          <strong class="rules-extra-token-total" id="rulesExtraEssenceTokenTotal"><img src="${esc(symbol)}" alt="">${esc(t("token"))} ×${current + extraTributePower}</strong>
        </div>
      </div>
      <button type="button" class="primary rules-extra-essence-confirm" id="rulesExtraEssenceConfirm">
        ${esc(t("confirm"))}
      </button>`;
    const setCount = (value) => {
      flow.extraEssenceCount = Math.max(
        0, Math.min(Number(value || 0), max),
      );
    };
    $("#rulesExtraEssenceAvailable").onclick = () => {
      setCount(current + 1);
      renderRulesBoardFlow();
    };
    $("#rulesExtraEssenceSpent").onclick = () => {
      setCount(current - 1);
      renderRulesBoardFlow();
    };
    $("#rulesExtraEssenceConfirm").onclick = () => {
      flow.extraEssenceConfirmed = true;
      advanceRulesBoardFlow();
    };
    clearRulesBoardTargets();
    return;
  }

  if (flow.stage === "committing") {
    $("#rulesFlowInstruction").textContent = t("rulesBoardToStack");
    $("#rulesFlowCost").innerHTML = flow.draft.encodedAbility?.exhaustSource
      ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesExhaustSourceCost"))}</strong></div>`
      : flow.draft.encodedAbility?.sacrificeSource
        ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesSacrificeSourceCost"))}</strong></div>`
        : "";
    clearRulesBoardTargets();
    return;
  }

  const effect = cardField(flow.draft.card, "effect") || t("rulesNoPrintedEffect");
  const firstTarget = (flow.selectedTargets || [])[0];
  $("#rulesFlowInstruction").textContent = flow.draft.encodedAbility?.id === "induce-desertion"
    ? firstTarget ? rulesText("rulesInduceSecondTarget", { card: cardName(firstTarget.cardId), player: rulesPlayerName(battlefieldItemControllerId(firstTarget)) }) : t("rulesInduceFirstTarget")
    : `${t("rulesBoardChooseTarget")} — ${effect}`;
  const sourceCost = flow.draft.encodedAbility?.exhaustSource
    ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesExhaustSourceCost"))}</strong></div>`
    : flow.draft.encodedAbility?.sacrificeSource
      ? `<div class="rules-flow-cost-row"><span>${esc(t("rulesCostShort"))}</span><strong>${esc(t("rulesSacrificeSourceCost"))}</strong></div>`
      : "";
  const selected = flow.selectedTargets || [];
  const targetRules = flow.draft.targetRules || {};
  const canConfirm = !targetRules.groups && Number(targetRules.max || 0) > 1;
  $("#rulesFlowCost").innerHTML = `${sourceCost}<div class="rules-flow-cost-row"><span>${esc(t("rulesTargetLegend"))}</span><strong>${esc(t("rulesBoardClickTarget"))}</strong></div>${canConfirm ? `<div class="rules-zone-pick-actions"><button type="button" class="primary" id="rulesConfirmTargets" ${selected.length >= Number(targetRules.min || 0) ? "" : "disabled"}>${esc(t("confirm"))} (${selected.length}/${targetRules.max})</button></div>` : ""}`;
  if (flow.draft.encodedAbility?.id === "induce-desertion") $("#rulesFlowCost").innerHTML = sourceCost;
  const confirmTargets = $("#rulesConfirmTargets");
  if (confirmTargets) confirmTargets.onclick = confirmRulesBoardTargets;
  armRulesBoardTargets(flow);
}
