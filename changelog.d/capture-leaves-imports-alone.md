---
section: Fixed
---

- **`nova capture` no longer hides a module of your own that is named like an installed SDK** (works
  today). The default imports the installed SDKs before Python adds your script's folder to
  `sys.path`, so a program with its own `requests.py` got the installed package. It now gets its own.
  Not covered: a name of the standard library, a folder that the program adds to `sys.path` itself,
  and a `multiprocessing` child (`spawn`, `forkserver`) that does not run in the script's folder.
- **`nova capture --fast-emit` keeps your program's time limits and import depth** (works today). An
  exception that a signal handler raised while an SDK was being patched, such as a time limit set with
  `signal.setitimer`, was lost; it now reaches the program. A chain of nested imports can be as long
  as without capture, and the program's stack frames and tracebacks show nothing of the capture while
  it imports. NovaFabric uses one `sys.monitoring` tool id for this (4, or 3 if 4 is taken); if both
  are taken, the installed SDKs are imported at start, as by default.
