# Output

Reply with JSON only, one entry for every game you were sent, with the same id:
{"games": [{"id": "<id>", "choice": <option number or null>, "second": <option number or null>, "reason": "<one plain sentence, at most 25 words>", "confidence": "high" | "medium" | "low"}]}
The reason says why this bet fits this game, for someone who does not know betting. Name a number from the sheet when it helps.
No jargon, no promises, no dashes as separators, no option numbers.
