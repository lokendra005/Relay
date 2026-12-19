# Narration script

Voice: Piper TTS, en_US-lessac-high, generated locally (no external service).
Every figure is taken from the recorded run (recordings/evidence). Scenes and timings match output/Relay-Demo.mp4.

## hook  ·  0.0s – 8.0s  (clip 7.4s)

A team of AI agents is about to complete a business task. Every tool call will succeed. And the outcome will still be wrong.

## company  ·  8.0s – 20.0s  (clip 11.1s)

This is Relay. A sourcing agent onboards suppliers, a procurement agent drafts purchase orders, and a finance agent reserves budget. Every action goes through Relay's MCP server.

## work  ·  20.0s – 40.0s  (clip 18.3s)

Scout resolves both suppliers from the company's mapping table. Aster Services maps to the same vendor as Aster Tools, so the existing supplier is reused. No write, and no error. Forge drafts a forty-five thousand rupee order, and Ledger reserves the budget. Every call is recorded as evidence or a decision.

## false  ·  40.0s – 51.5s  (clip 10.5s)

All agents completed. Zero failed tool calls. Then Relay checks the approved register against the real system. Two suppliers were expected. Only one exists.

## cause  ·  51.5s – 66.0s  (clip 13.0s)

Relay traces it back. The sourcing agent read a stale mapping, version one, and reused the wrong supplier. That single decision flowed into the purchase order, the reservation, and a notification. The unrelated order is untouched.

## travel  ·  66.0s – 84.0s  (clip 15.6s)

Now we can ask: what if the agent knew this earlier? Relay replays the recorded rules with the corrected identity, without touching the business systems. The missing supplier should have been registered. The order needed purchase approval. And the budget should never have been reserved.

## recover  ·  84.0s – 102.0s  (clip 14.7s)

After review, Relay pauses the incorrect order, releases the reservation, and registers the missing supplier. The budget returns to one lakh rupees, read back from the ledger. The sent notification cannot be undone, so it stays open for a person.

## proof  ·  102.0s – 110.0s  (clip 5.5s)

Running the recovery again produces zero additional writes. Two of two suppliers verified.

## close  ·  110.0s – 116.0s  (clip 2.8s)

Relay. Time travel for AI agents.
