# Owner decision note

Decisions that are yours, not the agent's. Nothing here has been decided for you.

## Before any real use
1. **Should Market Week orders at the listed price need your approval?** Today they do not (CONTROL_AND_TRUTH.md). *Recommendation: require it until the order detection has been tried on wording it was not tuned on.*
2. **Deploy the kill-switch fix?** The running operator does not have it. *Recommendation: yes.*
3. **Is one rule-based component acceptable, or must Market Week go through the Policy Engine?** *Recommendation: route its writes through the engine before real customers.*
4. **Prices and claims** in `market/registries/` are invented. Replace them and their evidence.

## Standing questions
- Should pilot customers who opt out still get service notices?
- What is the minimum company size after a price change, when the change does not say?
- Should a discount request get an immediate holding reply? Today, in Market Week, the prospect hears nothing when the world refuses the request.

## What needs a human now
Discounts, other prices, under-size companies, unsupported capabilities, injected instructions and unclear requests are handed to you.
