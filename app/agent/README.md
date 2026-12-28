# The AI's instructions

These files are what the AI reads before it decides. Edit them in any text editor and restart the app. They are joined in this order: ROLE,
BOUNDARIES, DECISION_PROCESS, MARKETS, every file in skills (A to Z), OUTPUT. Keep them short: Groq's free plan counts every word.

The files steer. The safety net is in the code (app/analysis/llm.py) and holds whatever they say: the AI can only choose from the short list, a
reason with a number or a piece of news that is not on the sheet is thrown out, and a game can only be left out for a stat on the sheet.
Every decision is written to llm_log beside the program's own first pick, so the two can be compared once games are finished.
