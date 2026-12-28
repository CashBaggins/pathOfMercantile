# Path of Mercantile

If `AGENTS.local.md` exists alongside this file, read it before starting work. It contains local instructions for project memory, live sessions and private storage.

## Engineering judgment

**Build for successful ordinary use.**

- Treat the user's described workflow and established product decisions as requirements. Understand existing behavior and its rationale before changing it.
- Establish the simplest useful end-to-end functionality early. Investigate uncertain dependencies before building extensively upon them.
- Evaluate every proposed or inherited blocking condition against the credible failure it prevents, the consequences of that failure and the legitimate behavior it could reject.
- Use established context and state to inform decisions. Identify what would invalidate an assumption before requiring additional verification.
- Separate observation, interpretation and application. Preserve independently useful evidence. Missing corroboration and contradictory evidence are different conditions.
- Prefer recoverable uncertainty when the consequences are low. Maintain appropriate safeguards around privacy, external transactions, destructive actions and irreversible data loss.
- Investigate the entire workflow when resolving failures, including dependencies owned by other conversations. Address the underlying class of failure.
- Evaluate performance and reliability against representative real-world evidence. Consider missed legitimate actions alongside incorrect acceptances.
- Report what works for the user, what remains uncertain and what has been demonstrated in actual use. Keep test counts secondary.
