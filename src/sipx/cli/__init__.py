"""The ``sipx`` command; ``sipx --help`` lists what it does.

Every command prints plain text. On a terminal, with the ``tui`` extra
installed, ``call``, ``answer`` and ``watch`` draw a live screen instead.
"""

from sipx.cli.command import main

__all__ = ["main"]
