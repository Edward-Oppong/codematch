# Groq agent files

These files are the instructions Groq reads before it reviews picks. Edit them in any text editor and restart the app.
They are joined in this order: ROLE, BOUNDARIES, DECISION_PROCESS, MARKETS, every file in skills (A to Z), RESEARCH, OUTPUT.

The files steer Groq. They are not the safety net. The safety net is in the code (app/analysis/llm.py) and holds even if a
file is changed or Groq ignores it: Groq can only choose from the short list it is sent, a pass needs a reason, a
confidence level is capped when there is no evidence, and web notes are never allowed to raise a pick.
Every verdict is written to the llm_log table so Groq can be scored against the engine once results are settled.
