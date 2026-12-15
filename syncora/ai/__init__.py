"""AI technical-support layer: four agents (OpenAI Agents SDK) that investigate tickets.

    tools.py          the investigator's read-only tools
    roles.py          the four agents and the typed answers they must return
    investigation.py  runs the agents in order, stores every step, handles approve / reject

The agents only read and propose. Changes happen in syncora/fixes.py, after a human approves.
"""
