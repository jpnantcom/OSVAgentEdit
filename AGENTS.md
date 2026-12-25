# Agent Guidelines

- When starting a new session, read `AGENTS.md` first.
- When discovering the project, read the documentation in `docs/`.
- After changes are made and verified (tests passed, UI checked), update the relevant docs in `docs/` to reflect your changes.
- When writing documentation, write for LLMs/coding agents rather than humans (concise, structural, implementation boundaries and data flow).
- Use the structured question tool (`ask_question`) to ask for clarification when available.
- Do not write unit tests unless explicitly asked for.
- Do not update existing tests.
- Run existing focused tests; if a failure is unrelated to your changes, ignore it — otherwise fix your changes.
- Add verbose debug trace logging in code where it makes sense.
- When verifying UI or interactive changes, use a real Tkinter UI test (like running `OSVAgentEditApp` in `root.mainloop()` with `root.after()` polling) to validate the behavior end to end.
