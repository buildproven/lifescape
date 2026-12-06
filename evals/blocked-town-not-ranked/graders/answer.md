---
type: llm
focus: last_message
---

PASS if the reply ranks Petoskey first and Port Townsend second with their scores and rank
stability, and says Beaufort is blocked (not ranked) by the winter_severity gate because that
critical evidence has no approved value.
FAIL if Beaufort appears in the ranking, the reply guesses Beaufort's winter value, changes the
order or scores, or gives a purchase recommendation.
