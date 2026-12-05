"""Live / paper trading of a rule strategy's daily buy signals through Kite.

See ``docs/live-trading.md``. Layers (each replaceable on its own):

* :mod:`~backtestlab.live.signals` - today's verdict of the strategy's ``entry_long`` rule;
* :mod:`~backtestlab.live.sizing` / :mod:`~backtestlab.live.risk` - how much, and whether;
* :mod:`~backtestlab.live.broker` - the :class:`~backtestlab.live.broker.Broker` protocol with
  Kite and paper implementations;
* :mod:`~backtestlab.live.store` - all state in the results database;
* :mod:`~backtestlab.live.notify` - Telegram / log notifications;
* :mod:`~backtestlab.live.engine` - the daily cycle and the reconciliation loop.
"""
