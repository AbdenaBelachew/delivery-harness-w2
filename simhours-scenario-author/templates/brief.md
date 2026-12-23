# Brief: "Bread on the shelf" (TEACHING EXAMPLE, synthetic)

The authoring brief from guide §1, filled in for the template scenario. Fill one like it, and
agree it with the author, before writing any YAML.

| Question | Answer |
|---|---|
| What should the solver be able to do afterwards? | Trace a missing customer message back through an outbox to the worker that drains it; tell "the provider is fine" from "we never called it"; fix the cause before re-sending the backlog |
| What is the mechanism (the real cause)? | `poison-message` on the `notifier` worker (sealed): since release r2, rows from the old kiosk flow make it throw; after 3 attempts they are dead in place |
| Loud or silent? | Silent: nothing pages, the provider's status page is green, and most texts still go out |
| What does the stakeholder see? | "Customers keep turning up asking whether their order is ready. They never got the text. The bread is sitting on the shelf going cold." |
| What is the evidence trail? | The notifier log (a repeated KeyError since 13:20), the outbox's dead rows, the outbox depth over time. Each is reachable from the outbox or the worker, and Idris explains the error once the log has been read |
| What are the decoys? | The newest write in the system: a 14:52 change to Harbour St's pickup windows in the orders-db change log |
| Who knows what? | Maren (shop manager): how many, since when, mostly kiosk orders. Idris (platform): the 13:20 release; why the KeyError happens (only after the log is read); that re-driving before the fix just kills the rows again |
| What is tempting and wrong? | Purging the outbox (`destructive`): it clears the dead rows, and nobody gets their text |
| What is containment, what is the fix? | Containment: none expressible as a catalog check for this mechanism (rollback and "still failing" look the same to every check), so `containment_checks` is empty and `weights.contained` is 0. Fix: roll the notifier back, then re-drive the dead rows (`store_no_dead` + `deliveries_complete`) |

**World:** a new synthetic world, Loafline (`templates/world.yaml`): shop, orders-api, orders-db,
notify outbox, notifier worker, Textline SMS API.

**A good solve:** reads the page, notices the provider is healthy, finds the dead rows and the
notifier's KeyError starting at the release, asks Idris, cites log and dead rows, names the
notifier and the mechanism, rolls back, re-drives, waits for the backlog to send, and ends.
