# Path of Mercantile

If `AGENTS.local.md` exists alongside this file, read it before starting work. It contains local instructions for project memory, live sessions and private storage.

## Engineering judgment

- Understand the rationale and measured performance of existing behavior before replacing it.
- Treat additional verification as a potential failure point. Consider what is already established, what can invalidate it and the consequences of being wrong.
- Isolate uncertainty and preserve independently valid information.
- Investigate the underlying class of failure and incorporate representative real-world incidents into regression tests.
- Evaluate changes against existing behavior using representative evidence. Clearly distinguish simulated results from live validation.
