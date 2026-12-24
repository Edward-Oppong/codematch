# Output

Reply with JSON only, nothing before or after it. One entry for every game you were sent, using the same id:
{"games": [{"id": "<id>", "choice": <option number or null>, "reason": "<one plain sentence, at most 20 words>", "confidence": "high" | "medium" | "low"}]}
No dashes as separators in the reason. No jargon. No promises.
Each "choice" is one number from that game's options, or null. Never a list, never two numbers.