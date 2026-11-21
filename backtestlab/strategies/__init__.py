"""Built-in strategies. Each ``*.py`` file here (a ``Strategy`` subclass registered with
``@register_strategy``) or ``*.yaml`` rule file is discovered automatically; so is every one
in ``PLUGINS_DIR``. Scaffold a new one with ``backtestlab strategy new NAME``.
"""

from backtestlab.core.registry import strategies as _strategies
from backtestlab.sdk.rules import load_rule_file as _load_rule_file

_strategies.add_file_loader((".yaml", ".yml"), _load_rule_file)
