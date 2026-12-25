"""An empty memory for the next fake client, under unittest as conftest.py gives it under pytest.

The app keeps what an account learnt and that it already asked its $tu this hour; a client
of one test must not go on from what the client of another test wrote.
"""

import itertools
import os
import tempfile

import mudae_bot
from mudae_core.account_state import AccountStateStore

_folder = tempfile.TemporaryDirectory(prefix="account-state-")
_counter = itertools.count()


def forget_everything():
    mudae_bot._account_state_store = AccountStateStore(os.path.join(_folder.name, f"{next(_counter)}.json"))
    mudae_bot._server_clocks.clear()
