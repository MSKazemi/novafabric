"""The stand-in ``anthropic`` package of fidelity scenario S16, with the harness's own oracle.

The package itself is ``tests/_mocked_replay_agent.write_fake_anthropic``, the stand-in the replay
functional tests already use (the real SDK is not a dependency). It has no request log, so this
module appends a small wrapper to its ``Messages.create``. The wrapper sits *below* the capture hook
and the replay dispatcher, so it sees exactly the requests that reach the stand-in transport:

- ``FIDELITY_MODEL_HITS``: one line per such request, ``<phase> anthropic create messages=<n>``,
  counted by the harness as model hits, like the fake OpenAI transport's;
- ``FIDELITY_ANTHROPIC_LOG``: ``<phase> loaded`` when the stand-in module is imported. An empty hit
  log reads as "no live call" only beside this line: it shows the oracle was in place in that phase;
- ``reach_transport(**kwargs)``: a request that goes straight to the stand-in transport, which a
  replay dispatcher that replaced ``Messages.create`` cannot serve. Only the workload's controls use it.

Both files are written through libc, as the workload's own oracle logs are, so the engine's file
observer does not count them as effects of the workload. Not an observation of any real SDK or socket.
"""

from __future__ import annotations

from pathlib import Path

from _mocked_replay_agent import write_fake_anthropic

#: Appended to the stand-in's ``anthropic/resources/messages.py``. Self-contained: it is imported
#: by the workload's process, not by the harness.
_ORACLE = '''

# ---- fidelity harness oracle (appended by tests/replay/fidelity/_anthropic_standin.py) ----
import ctypes as _ctypes

_libc = _ctypes.CDLL(None, use_errno=True)
_libc.fopen.restype = _ctypes.c_void_p
_libc.fopen.argtypes = [_ctypes.c_char_p, _ctypes.c_char_p]
_libc.fputs.argtypes = [_ctypes.c_char_p, _ctypes.c_void_p]
_libc.fclose.argtypes = [_ctypes.c_void_p]
_PHASE = os.environ["FIDELITY_PHASE"]


def _oracle_append(var, line):
    fh = _libc.fopen(os.fsencode(os.environ[var]), b"a")
    if not fh:
        raise OSError(_ctypes.get_errno(), "cannot open an oracle log", os.environ[var])
    written = _libc.fputs((line + "\\n").encode("utf-8"), fh)
    # A lost line would read as "nothing reached the transport": fail loudly instead.
    if _libc.fclose(fh) != 0 or written < 0:
        raise OSError(_ctypes.get_errno(), "cannot write an oracle log", os.environ[var])


_oracle_append("FIDELITY_ANTHROPIC_LOG", f"{_PHASE} loaded")
_create = Messages.create


def _logged_create(self, **kwargs):
    count = len(kwargs.get("messages") or [])
    _oracle_append("FIDELITY_MODEL_HITS", f"{_PHASE} anthropic create messages={count}")
    return _create(self, **kwargs)


Messages.create = _logged_create


def reach_transport(**kwargs):
    """A request below the hook / dispatcher: straight to the stand-in transport."""
    return _logged_create(Messages(), **kwargs)
'''


def write_standin(root: Path) -> Path:
    """Write the stand-in package, with its oracle, under *root*; return *root*."""
    write_fake_anthropic(root)
    messages = root / "anthropic" / "resources" / "messages.py"
    messages.write_text(messages.read_text() + _ORACLE)
    return root
