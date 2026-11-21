"""Chart and candlestick pattern detectors (``PatternDetector`` plugins).

* ``pivots``             - swing points with a ``confirmed_at`` bar (no lookahead).
* ``chart_base``         - the setup -> breakout engine shared by chart patterns.
* ``reversals``          - double / triple tops and bottoms, head & shoulders.
* ``trendlines``         - triangles, wedges, rectangles, channels.
* ``continuations``      - flags, pennants, cup & handle.
* ``support_resistance`` - clustered-pivot zones.
* ``candlesticks``       - 1-3 bar candlestick patterns.
* ``stats``              - forward outcomes and the ``pattern_events`` store.
* ``plot``               - plotly chart of one event.

See ``docs/patterns.md``.
"""
