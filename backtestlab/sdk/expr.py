"""A small, safe expression language for rule strategies. Nothing is ever ``eval``-ed: text is
tokenised, parsed into an AST by a recursive-descent parser, and evaluated over bar frames
with vectorised pandas operations.

Grammar (lowest precedence first)::

    expr    := or
    or      := and (("or" | "||" | "|") and)*
    and     := not (("and" | "&&" | "&") not)*
    not     := ("not" | "!") not | compare
    compare := sum (("<" | "<=" | ">" | ">=" | "==" | "!=") sum)?
    sum     := product (("+" | "-") product)*
    product := unary (("*" | "/") unary)*
    unary   := "-" unary | postfix
    postfix := primary ("[" TIMEFRAME "]" | "[" INT "]" | "." NAME)*
    primary := NUMBER | NAME | NAME "(" args ")" | "(" expr ")"

* Names: ``open high low close volume oi hl2 hlc3 ohlc4``, ``true`` / ``false`` and the
  strategy's params (``rsi_len``).
* ``NAME(args)`` is a helper function (``crossover``, ``rising``, ``highest``, ``pattern`` ...,
  see :data:`FUNCTIONS`) or any *registered indicator* (``EMA(50, close)``, ``RSI(14)``,
  ``VWAP(anchor=month)``). Indicator arguments are constants or params: numbers fill the
  indicator's numeric params in order, a price name sets ``source``, other names / strings
  fill text params; ``key=value`` sets any param by name. ``.name`` picks one column of a
  multi-output indicator (``VWAP(bands=1).upper_1``).
* ``x[D1]`` evaluates ``x`` on the 1D bars and aligns it to the enclosing timeframe using the
  last FULLY CLOSED 1D bar only (no lookahead). ``x[1]`` is ``x`` one bar ago (``x[0]`` = now).
* Comparisons with NaN (warm-up) are false, so nothing fires before indicators are ready.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast, get_args, get_origin

import numpy as np
import pandas as pd
from pydantic import ValidationError

from backtestlab.core.enums import PriceSource, Side
from backtestlab.core.interfaces import (
    FrameSet,
    Indicator,
    IndicatorRequirement,
    PatternRequirement,
)
from backtestlab.core.timeframe import Timeframe

# --------------------------------------------------------------------------- errors


class ExpressionError(ValueError):
    """A syntax or name error, pointing at the offending position."""

    def __init__(self, message: str, text: str = "", pos: int | None = None) -> None:
        self.message, self.text, self.pos = message, text, pos
        detail = message
        if text:
            detail += f"\n    {text}"
            if pos is not None:
                detail += "\n    " + " " * pos + "^"
        super().__init__(detail)


# --------------------------------------------------------------------------- tokens

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<str>'[^']*'|"[^"]*")
  | (?P<name>\d+[A-Za-z][A-Za-z0-9]*|[A-Za-z_][A-Za-z0-9_]*)
  | (?P<num>\d+(?:\.\d*)?|\.\d+)
  | (?P<op>>=|<=|==|!=|&&|\|\||[-+*/<>()\[\],.=!&|])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # name | num | str | op | end
    text: str
    pos: int


def tokenize(text: str) -> list[Token]:
    out: list[Token] = []
    i = 0
    while i < len(text):
        m = _TOKEN.match(text, i)
        if m is None:
            raise ExpressionError(f"Unexpected character {text[i]!r}", text, i)
        kind = m.lastgroup or ""
        if kind != "ws":
            out.append(Token(kind, m.group(), i))
        i = m.end()
    out.append(Token("end", "", len(text)))
    return out


# --------------------------------------------------------------------------- AST


@dataclass(frozen=True, slots=True)
class Node:
    pos: int


@dataclass(frozen=True, slots=True)
class Num(Node):
    value: float


@dataclass(frozen=True, slots=True)
class Str(Node):
    value: str


@dataclass(frozen=True, slots=True)
class Name(Node):
    name: str


@dataclass(frozen=True, slots=True)
class Call(Node):
    func: str
    args: tuple[Node, ...]
    kwargs: tuple[tuple[str, Node], ...]


@dataclass(frozen=True, slots=True)
class Unary(Node):
    op: str  # "-" | "not"
    operand: Node


@dataclass(frozen=True, slots=True)
class Binary(Node):
    op: str  # + - * / < <= > >= == != and or
    left: Node
    right: Node


@dataclass(frozen=True, slots=True)
class OnTimeframe(Node):
    operand: Node
    timeframe: Timeframe


@dataclass(frozen=True, slots=True)
class Ago(Node):
    operand: Node
    bars: int


@dataclass(frozen=True, slots=True)
class Attr(Node):
    operand: Node
    attr: str


def children(node: Node) -> Iterator[Node]:
    match node:
        case Call(args=args, kwargs=kwargs):
            yield from args
            yield from (v for _, v in kwargs)
        case Unary(operand=o) | OnTimeframe(operand=o) | Ago(operand=o) | Attr(operand=o):
            yield o
        case Binary(left=a, right=b):
            yield a
            yield b
        case _:
            return


# --------------------------------------------------------------------------- parser

_COMPARE = {"<", "<=", ">", ">=", "==", "!="}
_OR = {"or", "||", "|"}
_AND = {"and", "&&", "&"}
_NOT = {"not", "!"}


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = tokenize(text)
        self.i = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def error(self, message: str, tok: Token | None = None) -> ExpressionError:
        t = tok or self.tok
        return ExpressionError(message, self.text, t.pos)

    def take(self) -> Token:
        t = self.tok
        self.i += 1
        return t

    def at(self, *texts: str) -> bool:
        t = self.tok
        word = t.text.lower() if t.kind == "name" else t.text
        return t.kind in ("op", "name") and word in texts

    def expect(self, text: str) -> Token:
        if not self.at(text):
            found = self.tok.text or "end of expression"
            raise self.error(f"Expected {text!r}, found {found!r}")
        return self.take()

    def parse(self) -> Node:
        if self.tok.kind == "end":
            raise self.error("Empty expression")
        node = self.or_()
        if self.tok.kind != "end":
            raise self.error(f"Unexpected {self.tok.text!r}")
        return node

    def or_(self) -> Node:
        node = self.and_()
        while self.at(*_OR):
            t = self.take()
            node = Binary(t.pos, "or", node, self.and_())
        return node

    def and_(self) -> Node:
        node = self.not_()
        while self.at(*_AND):
            t = self.take()
            node = Binary(t.pos, "and", node, self.not_())
        return node

    def not_(self) -> Node:
        if self.at(*_NOT):
            t = self.take()
            return Unary(t.pos, "not", self.not_())
        return self.compare()

    def compare(self) -> Node:
        node = self.sum_()
        if self.tok.kind == "op" and self.tok.text in _COMPARE:
            t = self.take()
            node = Binary(t.pos, t.text, node, self.sum_())
            if self.tok.kind == "op" and self.tok.text in _COMPARE:
                raise self.error("Chained comparisons are not supported; use 'and'")
        return node

    def sum_(self) -> Node:
        node = self.product()
        while self.tok.kind == "op" and self.tok.text in ("+", "-"):
            t = self.take()
            node = Binary(t.pos, t.text, node, self.product())
        return node

    def product(self) -> Node:
        node = self.unary()
        while self.tok.kind == "op" and self.tok.text in ("*", "/"):
            t = self.take()
            node = Binary(t.pos, t.text, node, self.unary())
        return node

    def unary(self) -> Node:
        if self.tok.kind == "op" and self.tok.text == "-":
            t = self.take()
            return Unary(t.pos, "-", self.unary())
        if self.tok.kind == "op" and self.tok.text == "+":
            self.take()
            return self.unary()
        return self.postfix()

    def postfix(self) -> Node:
        node = self.primary()
        while True:
            if self.at("["):
                open_ = self.take()
                t = self.take()
                if t.kind == "num" and t.text.isdigit():
                    node = Ago(open_.pos, node, int(t.text))
                elif t.kind == "name":
                    try:
                        tf = Timeframe.parse(t.text)
                    except ValueError as exc:
                        raise self.error(str(exc), t) from None
                    node = OnTimeframe(open_.pos, node, tf)
                else:
                    raise self.error("Expected a timeframe (D1) or bars ago (1) inside [ ]", t)
                self.expect("]")
            elif self.at("."):
                self.take()
                t = self.take()
                if t.kind != "name":
                    raise self.error("Expected a column name after '.'", t)
                node = Attr(t.pos, node, t.text)
            else:
                return node

    def primary(self) -> Node:
        t = self.tok
        if t.kind == "num":
            self.take()
            return Num(t.pos, float(t.text))
        if t.kind == "str":
            self.take()
            return Str(t.pos, t.text[1:-1])
        if t.kind == "name" and t.text.lower() not in _OR | _AND | _NOT:
            self.take()
            if self.at("("):
                return self.call(t)
            return Name(t.pos, t.text)
        if self.at("("):
            self.take()
            node = self.or_()
            self.expect(")")
            return node
        raise self.error(f"Unexpected {t.text or 'end of expression'!r}")

    def call(self, name: Token) -> Node:
        self.expect("(")
        args: list[Node] = []
        kwargs: list[tuple[str, Node]] = []
        while not self.at(")"):
            nxt = self.tokens[self.i + 1]
            if self.tok.kind == "name" and nxt.kind == "op" and nxt.text == "=":
                key = self.take().text
                self.take()
                kwargs.append((key, self.or_()))
            else:
                if kwargs:
                    raise self.error("Positional argument after keyword argument")
                args.append(self.or_())
            if not self.at(")"):
                self.expect(",")
        self.expect(")")
        return Call(name.pos, name.text, tuple(args), tuple(kwargs))


def parse(text: str) -> Node:
    """Parse ``text`` into an AST. Raises :class:`ExpressionError`."""
    return _Parser(text).parse()


# --------------------------------------------------------------------------- values

Value = pd.Series | float
PRICE_NAMES = frozenset(s.value for s in PriceSource) | {"volume", "oi"}
CONSTANTS = {"true": 1.0, "false": 0.0}


def _as_bool(v: Value, index: pd.Index) -> pd.Series:
    if isinstance(v, pd.Series):
        if v.dtype == bool:
            return v
        return v.fillna(0).astype(bool)
    return pd.Series(bool(v) and not np.isnan(v), index=index)


def _num(v: Value) -> Value:
    if isinstance(v, pd.Series) and v.dtype == bool:
        return v.astype(float)
    return v


def _bars(name: str, args: Sequence[Value], i: int, default: int | None = None) -> int:
    if len(args) <= i:
        if default is None:
            raise ValueError(f"{name}() needs a bar count as argument {i + 1}")
        return default
    v = args[i]
    if isinstance(v, pd.Series) or not float(v).is_integer() or v < 1:
        raise ValueError(f"{name}() bar count must be a whole number >= 1 (got {v})")
    return int(v)


def _series(v: Value, index: pd.Index) -> pd.Series:
    return v if isinstance(v, pd.Series) else pd.Series(float(v), index=index)


def _cross(a: Value, b: Value, index: pd.Index, up: bool) -> pd.Series:
    sa, sb = _series(_num(a), index), _series(_num(b), index)
    now = sa > sb if up else sa < sb
    before = sa.shift(1) <= sb.shift(1) if up else sa.shift(1) >= sb.shift(1)
    return (now & before).fillna(False).astype(bool)


def _fn_cross(name: str, up: bool | None) -> Callable[[Sequence[Value], pd.Index], Value]:
    def fn(args: Sequence[Value], index: pd.Index) -> Value:
        if len(args) != 2:
            raise ValueError(f"{name}() takes 2 arguments")
        a, b = args
        if up is None:
            return _cross(a, b, index, True) | _cross(a, b, index, False)
        return _cross(a, b, index, up)

    return fn


def _rolling(name: str, how: str) -> Callable[[Sequence[Value], pd.Index], Value]:
    def fn(args: Sequence[Value], index: pd.Index) -> Value:
        n = _bars(name, args, 1)
        s = _series(_num(args[0]), index)
        r = s.rolling(n, min_periods=n)
        return {"max": r.max, "min": r.min, "mean": r.mean}[how]()

    return fn


def _rising(name: str, up: bool) -> Callable[[Sequence[Value], pd.Index], Value]:
    def fn(args: Sequence[Value], index: pd.Index) -> Value:
        n = _bars(name, args, 1, 1)
        s = _series(_num(args[0]), index)
        moved = (s.diff() > 0) if up else (s.diff() < 0)
        return moved.astype(float).rolling(n, min_periods=n).sum() == n

    return fn


def _diff(name: str, pct: bool) -> Callable[[Sequence[Value], pd.Index], Value]:
    def fn(args: Sequence[Value], index: pd.Index) -> Value:
        n = _bars(name, args, 1, 1)
        s = _series(_num(args[0]), index)
        prev = s.shift(n)
        return (s - prev) / prev * 100.0 if pct else s - prev

    return fn


def _slope(args: Sequence[Value], index: pd.Index) -> Value:
    n = _bars("slope", args, 1, 1)
    s = _series(_num(args[0]), index)
    return (s - s.shift(n)) / n


def _prev(args: Sequence[Value], index: pd.Index) -> Value:
    n = _bars("prev", args, 1, 1)
    return _series(_num(args[0]), index).shift(n)


def _abs(args: Sequence[Value], index: pd.Index) -> Value:
    (a,) = args
    a = _num(a)
    return a.abs() if isinstance(a, pd.Series) else abs(a)


def _minmax(how: str) -> Callable[[Sequence[Value], pd.Index], Value]:
    def fn(args: Sequence[Value], index: pd.Index) -> Value:
        if len(args) < 2:
            raise ValueError(f"{how}() takes at least 2 arguments")
        frame = pd.concat([_series(_num(a), index) for a in args], axis=1)
        return frame.max(axis=1, skipna=False) if how == "max" else frame.min(axis=1, skipna=False)

    return fn


def _between(args: Sequence[Value], index: pd.Index) -> Value:
    if len(args) != 3:
        raise ValueError("between() takes 3 arguments: value, low, high")
    a, lo, hi = (_series(_num(x), index) for x in args)
    return ((a >= lo) & (a <= hi)).fillna(False).astype(bool)


FUNCTIONS: dict[str, Callable[[Sequence[Value], pd.Index], Value]] = {
    "crossover": _fn_cross("crossover", True),
    "crossunder": _fn_cross("crossunder", False),
    "cross": _fn_cross("cross", None),
    "above": lambda a, ix: (_series(_num(a[0]), ix) > _num(a[1])).fillna(False),
    "below": lambda a, ix: (_series(_num(a[0]), ix) < _num(a[1])).fillna(False),
    "rising": _rising("rising", True),
    "falling": _rising("falling", False),
    "highest": _rolling("highest", "max"),
    "lowest": _rolling("lowest", "min"),
    "average": _rolling("average", "mean"),
    "change": _diff("change", False),
    "pct_change": _diff("pct_change", True),
    "slope": _slope,
    "prev": _prev,
    "abs": _abs,
    "min": _minmax("min"),
    "max": _minmax("max"),
    "between": _between,
}
"""Helper functions (name -> implementation over evaluated arguments)."""

PATTERN_FUNCTIONS = frozenset({"pattern", "pattern_target", "pattern_stop", "pattern_level"})
"""``pattern(name, within=0, direction=long)``: true on bars where a ``name`` event was
confirmed (or up to ``within`` bars after). ``pattern_target / _stop / _level(name)``: the
target / invalidation / breakout level of the latest confirmed ``name`` event (NaN before)."""

FUNCTION_HELP: dict[str, str] = {
    "crossover(a, b)": "a crosses above b on this bar",
    "crossunder(a, b)": "a crosses below b on this bar",
    "cross(a, b)": "either direction",
    "above(a, b) / below(a, b)": "a > b / a < b",
    "rising(a, n=1) / falling(a, n=1)": "a rose / fell on each of the last n bars",
    "highest(a, n) / lowest(a, n)": "rolling max / min over n bars (incl. this one)",
    "average(a, n)": "rolling mean of any series over n bars, e.g. average(volume, 20)",
    "change(a, n=1) / pct_change(a, n=1)": "a - a[n] / percent change",
    "slope(a, n=1)": "(a - a[n]) / n",
    "prev(a, n=1)": "a n bars ago (same as a[n])",
    "abs(a), min(a, b, ...), max(a, b, ...)": "",
    "between(a, lo, hi)": "lo <= a <= hi",
    "pattern(name, within=0, direction=long|short)": "a pattern event confirmed (within N bars)",
    "pattern_target(name) / pattern_stop(name) / pattern_level(name)": "latest event's levels",
}


# --------------------------------------------------------------------------- indicator binding


def _accepts(annotation: Any, kind: type) -> bool:
    if annotation is kind:
        return True
    origin = get_origin(annotation)
    args = get_args(annotation)
    if kind is str and isinstance(annotation, type) and issubclass(annotation, str):
        return True
    if origin is not None and args:
        if all(isinstance(a, str) for a in args):  # Literal["a", "b"]
            return kind is str
        return any(_accepts(a, kind) for a in args if a is not type(None))
    return False


def bind_indicator_args(  # noqa: PLR0912
    cls: type[Indicator[Any]], args: Sequence[Any], kwargs: Mapping[str, Any], func: str
) -> dict[str, Any]:
    """Map call arguments onto ``cls``'s params model (see the module docstring)."""
    fields = cls.params_model.model_fields
    bound: dict[str, Any] = {}
    for raw in args:
        arg = raw
        target: str | None = None
        if isinstance(arg, bool | int | float):
            for name, f in fields.items():
                if name in bound:
                    continue
                if _accepts(f.annotation, int) or _accepts(f.annotation, float):
                    target = name
                    break
        elif isinstance(arg, str):
            if arg.lower() in {s.value for s in PriceSource} and "source" in fields:
                target = "source" if "source" not in bound else None
                arg = arg.lower()
            else:
                for name, f in fields.items():
                    if name not in bound and name != "source" and _accepts(f.annotation, str):
                        target = name
                        break
        if target is None:
            raise ValueError(f"{func}(): no parameter left for argument {arg!r}")
        bound[target] = arg
    for key, value in kwargs.items():
        if key in bound:
            raise ValueError(f"{func}(): {key} given twice")
        if key not in fields:
            raise ValueError(f"{func}(): unknown parameter {key!r} (have {', '.join(fields)})")
        bound[key] = value
    for key, value in bound.items():  # a single value for a tuple param: VWAP(bands=1)
        if get_origin(fields[key].annotation) is tuple and not isinstance(value, list | tuple):
            bound[key] = (value,)
    return bound


def _ind_label(func: str, params: Mapping[str, Any]) -> str:
    inner = ",".join(f"{k}={getattr(v, 'value', v)}" for k, v in sorted(params.items()))
    return f"{func.lower()}({inner})"


# --------------------------------------------------------------------------- evaluation


def _indicator_cls(func: str) -> type[Indicator[Any]] | None:
    from backtestlab.core import registry

    name = func.lower()
    return registry.indicators.get(name) if name in registry.indicators else None


@dataclass
class Analysis:
    """What an expression needs: higher timeframes, indicators and patterns."""

    timeframes: set[Timeframe] = field(default_factory=set)
    indicators: dict[str, IndicatorRequirement] = field(default_factory=dict)
    patterns: dict[tuple[str, Timeframe | None], PatternRequirement] = field(default_factory=dict)


class Evaluator:
    """Evaluates parsed expressions over a :class:`FrameSet` (vectorised, causal).

    ``params`` resolves bare names; ``pattern_params`` gives detector params by name.
    Indicator and pattern results are memoised per timeframe.
    """

    def __init__(
        self,
        frames: FrameSet | None,
        params: Mapping[str, Any],
        *,
        pattern_params: Mapping[str, Mapping[str, Any]] | None = None,
        cache: Any = None,
        text: str = "",
    ) -> None:
        self.frames = frames
        self.params = dict(params)
        self.pattern_params = dict(pattern_params or {})
        self.cache = cache
        self.text = text
        self._memo: dict[tuple[Any, ...], Any] = {}

    # ---------------------------------------------------------------- static analysis

    def analyze(
        self, node: Node, primary: Timeframe | None, out: Analysis | None = None
    ) -> Analysis:
        """Walk ``node`` checking names / arguments and collect its requirements (no data)."""
        out = out or Analysis()
        self._walk(node, primary, out)
        return out

    def _walk(self, node: Node, tf: Timeframe | None, out: Analysis) -> None:
        try:
            match node:
                case OnTimeframe(operand=o, timeframe=t):
                    if tf is not None and not t.is_higher_than(tf) and t is not tf:
                        raise ValueError(f"[{t.name}] is lower than the timeframe it is used on")
                    out.timeframes.add(t)
                    self._walk(o, t, out)
                    return
                case Name(name=n):
                    self._name(n, None, node)
                    return
                case Call(func=f) if f.lower() in PATTERN_FUNCTIONS:
                    name, _, _ = self._pattern_args(node)
                    out.patterns[(name, tf)] = PatternRequirement(
                        name, self.pattern_params.get(name, {}), tf
                    )
                    return
                case Call(func=f) if f.lower() in FUNCTIONS:
                    pass
                case Call(func=f):
                    cls, params = self._bind(node)
                    alias = _ind_label(f, params) + (f"[{tf.name}]" if tf else "")
                    out.indicators[alias] = IndicatorRequirement(
                        cls.name, params, alias=alias, timeframe=tf
                    )
                    return
                case Attr(operand=o) if not isinstance(o, Call):
                    raise ValueError("'.column' only applies to an indicator call")
        except ExpressionError:
            raise
        except (ValueError, ValidationError) as exc:
            raise ExpressionError(_msg(exc), self.text, node.pos) from None
        for child in children(node):
            self._walk(child, tf, out)

    # ---------------------------------------------------------------- evaluation

    def condition(self, node: Node, tf: Timeframe) -> pd.Series:
        """Evaluate a boolean expression on ``tf``'s bars."""
        v = self.eval(node, tf)
        index = self._frame(tf).index
        if isinstance(v, pd.Series) and v.dtype != bool and not _looks_bool(v):
            raise ExpressionError(
                "Condition is a number, not true/false (add a comparison)", self.text, node.pos
            )
        return _as_bool(v, index).reindex(index, fill_value=False)

    def eval(self, node: Node, tf: Timeframe) -> Value:
        try:
            return self._eval(node, tf)
        except ExpressionError:
            raise
        except (ValueError, KeyError, ValidationError) as exc:
            raise ExpressionError(_msg(exc), self.text, node.pos) from None

    def _frame(self, tf: Timeframe) -> pd.DataFrame:
        if self.frames is None:
            raise ValueError("No bars to evaluate on")
        if tf not in self.frames.frames:
            raise ValueError(f"No {tf.value} bars in this run (declare it in confirm_timeframes)")
        return self.frames.frames[tf]

    def _name(self, name: str, tf: Timeframe | None, node: Node) -> Value:
        if name in self.params:
            v = self.params[name]
            if isinstance(v, bool | int | float):
                return float(v)
            raise ValueError(f"Param {name!r} is text ({v!r}); only indicator arguments take text")
        low = name.lower()
        if low in CONSTANTS:
            return CONSTANTS[low]
        if low in PRICE_NAMES:
            if tf is None:
                return float("nan")
            frame = self._frame(tf)
            if low in frame.columns:
                return frame[low].astype(float)
            from backtestlab.core.bars import price_series

            return price_series(frame, PriceSource(low)).astype(float)
        known = ", ".join(sorted(PRICE_NAMES | set(self.params)))
        raise ValueError(f"Unknown name {name!r} (known: {known})")

    def _eval(self, node: Node, tf: Timeframe) -> Value:  # noqa: PLR0911, PLR0912
        index = self._frame(tf).index
        match node:
            case Num(value=v):
                return v
            case Str(value=v):
                raise ValueError(f"Text {v!r} is only allowed as an indicator argument")
            case Name(name=n):
                return self._name(n, tf, node)
            case Unary(op="-", operand=o):
                neg = _num(self.eval(o, tf))
                return -neg
            case Unary(op="not", operand=o):
                return ~_as_bool(self.eval(o, tf), index)
            case Binary(op=op, left=a, right=b) if op in ("and", "or"):
                la, rb = _as_bool(self.eval(a, tf), index), _as_bool(self.eval(b, tf), index)
                return (la & rb) if op == "and" else (la | rb)
            case Binary(op=op, left=a, right=b):
                return _binary(op, _num(self.eval(a, tf)), _num(self.eval(b, tf)), index)
            case Ago(operand=o, bars=n):
                past = self.eval(o, tf)
                return past.shift(n) if isinstance(past, pd.Series) else past
            case OnTimeframe(operand=o, timeframe=t):
                if t is tf:
                    return self.eval(o, tf)
                if not t.is_higher_than(tf):
                    raise ValueError(f"[{t.name}] is lower than the timeframe it is used on")
                higher = self.eval(o, t)
                if not isinstance(higher, pd.Series):
                    return higher
                assert self.frames is not None
                return self.frames.align(cast(pd.Series, _num(higher)), t, tf)
            case Attr(operand=Call() as call, attr=a):
                out = self._indicator(call, tf)
                if not isinstance(out, pd.DataFrame):
                    raise ValueError(f"{call.func}() has a single output; '.{a}' does not apply")
                cols = {str(c).lower(): c for c in out.columns}
                if a.lower() not in cols:
                    raise ValueError(f"{call.func}() has no column {a!r} (have {', '.join(cols)})")
                return out[cols[a.lower()]].astype(float)
            case Attr():
                raise ValueError("'.column' only applies to an indicator call")
            case Call(func=f) if f.lower() in PATTERN_FUNCTIONS:
                return self._pattern(node, tf)
            case Call(func=f, args=args, kwargs=kwargs) if f.lower() in FUNCTIONS:
                if kwargs:
                    raise ValueError(f"{f}() takes no keyword arguments")
                values = [self.eval(a, tf) for a in args]
                return FUNCTIONS[f.lower()](values, index)
            case Call():
                out = self._indicator(node, tf)
                if isinstance(out, pd.DataFrame):
                    return out.iloc[:, 0].astype(float)
                return out.astype(float)
        raise ValueError(f"Cannot evaluate {type(node).__name__}")

    # ---------------------------------------------------------------- indicators

    def _const(self, node: Node, func: str) -> Any:
        match node:
            case Num(value=v):
                return int(v) if v.is_integer() else v
            case Unary(op="-", operand=Num(value=v)):
                return -(int(v) if v.is_integer() else v)
            case Str(value=v):
                return v
            case Name(name=n) if n in self.params:
                return self.params[n]
            case Name(name=n):
                return bool(CONSTANTS[n.lower()]) if n.lower() in CONSTANTS else n
        raise ValueError(f"{func}() arguments must be numbers, names or params")

    def _bind(self, node: Call) -> tuple[type[Indicator[Any]], dict[str, Any]]:
        cls = _indicator_cls(node.func)
        if cls is None:
            from backtestlab.core import registry

            known = sorted({*FUNCTIONS, *PATTERN_FUNCTIONS, *registry.indicators.names()})
            raise ValueError(f"Unknown function {node.func!r} (known: {', '.join(known)})")
        args = [self._const(a, node.func) for a in node.args]
        kwargs = {k: self._const(v, node.func) for k, v in node.kwargs}
        params = bind_indicator_args(cls, args, kwargs, node.func)
        validated = cls.params_model.model_validate(params)  # fail early on bad params
        return cls, {k: getattr(validated, k) for k in params}

    def _indicator(self, node: Call, tf: Timeframe) -> pd.Series | pd.DataFrame:
        cls, params = self._bind(node)
        key = ("ind", tf, cls.name, tuple(sorted((k, repr(v)) for k, v in params.items())))
        if key not in self._memo:
            ind = cls.from_config(params)
            frame = self._frame(tf)
            self._memo[key] = (
                ind.compute(frame) if self.cache is None else self.cache.compute(ind, frame)
            )
        return self._memo[key]  # type: ignore[no-any-return]

    # ---------------------------------------------------------------- patterns

    def _pattern_args(self, node: Call) -> tuple[str, int, Side | None]:
        if not node.args or not isinstance(node.args[0], Name | Str):
            raise ValueError(f"{node.func}() needs a pattern name, e.g. {node.func}(double_bottom)")
        first = node.args[0]
        name = (first.name if isinstance(first, Name) else first.value).lower()
        kwargs = dict(node.kwargs)
        within = 0
        if len(node.args) > 1:
            kwargs.setdefault("within", node.args[1])
        direction: Side | None = None
        for k, v in kwargs.items():
            if k == "within" and node.func.lower() == "pattern":
                c = self._const(v, node.func)
                if not isinstance(c, int) or c < 0:
                    raise ValueError("pattern(): within must be a whole number >= 0")
                within = c
            elif k == "direction":
                c = str(self._const(v, node.func)).lower()
                aliases = {
                    "long": Side.LONG,
                    "bullish": Side.LONG,
                    "short": Side.SHORT,
                    "bearish": Side.SHORT,
                }
                if c not in aliases:
                    raise ValueError("pattern(): direction must be long/bullish or short/bearish")
                direction = aliases[c]
            else:
                raise ValueError(f"{node.func}(): unknown argument {k!r}")
        from backtestlab.patterns.scan import select_detectors

        select_detectors([name], params={name: self.pattern_params.get(name, {})})
        return name, within, direction

    def events(self, name: str, tf: Timeframe) -> list[Any]:
        key = ("pat", tf, name)
        if key not in self._memo:
            from backtestlab.patterns.scan import select_detectors

            frame = self._frame(tf)
            dets = select_detectors([name], params={name: self.pattern_params.get(name, {})})
            evs = [e for d in dets for e in d.detect(frame)]
            if name not in {d.name for d in dets}:
                evs = [e for e in evs if e.pattern == name]
            self._memo[key] = sorted(evs, key=lambda e: e.timestamp)
        return self._memo[key]  # type: ignore[no-any-return]

    def _pattern(self, node: Call, tf: Timeframe) -> Value:
        name, within, direction = self._pattern_args(node)
        index = self._frame(tf).index
        evs = [e for e in self.events(name, tf) if direction is None or e.direction is direction]
        func = node.func.lower()
        pos = index.get_indexer(pd.DatetimeIndex([e.timestamp for e in evs]))
        if func == "pattern":
            hits = np.zeros(len(index), dtype=bool)
            for p in pos:
                if p >= 0:
                    hits[p : p + within + 1] = True
            return pd.Series(hits, index=index)
        attr = {
            "pattern_target": "target",
            "pattern_stop": "invalidation",
            "pattern_level": "level",
        }[func]
        values = np.full(len(index), np.nan)
        for p, e in zip(pos, evs, strict=True):
            v = getattr(e, attr)
            if p >= 0 and v is not None:
                values[p] = v
        return pd.Series(values, index=index).ffill()


def _looks_bool(s: pd.Series) -> bool:
    vals = s.dropna().unique()
    return len(vals) <= 2 and set(np.asarray(vals, dtype=float)).issubset({0.0, 1.0})


def _binary(op: str, a: Value, b: Value, index: pd.Index) -> Value:  # noqa: PLR0911
    if not isinstance(a, pd.Series) and not isinstance(b, pd.Series):
        sa, sb = pd.Series(a, index=index), pd.Series(b, index=index)
    else:
        sa, sb = a, b  # type: ignore[assignment]
    match op:
        case "+":
            return sa + sb
        case "-":
            return sa - sb
        case "*":
            return sa * sb
        case "/":
            return (sa / sb).replace([np.inf, -np.inf], np.nan)
        case "<":
            return (sa < sb).fillna(False)
        case "<=":
            return (sa <= sb).fillna(False)
        case ">":
            return (sa > sb).fillna(False)
        case ">=":
            return (sa >= sb).fillna(False)
        case "==":
            return (sa == sb).fillna(False)
        case "!=":
            return ((sa != sb) & sa.notna() & sb.notna()).fillna(False)
    raise ValueError(f"Unknown operator {op!r}")


def _msg(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
        )
    if isinstance(exc, KeyError):
        return str(exc.args[0]) if exc.args else str(exc)
    return str(exc)


__all__ = [
    "FUNCTIONS",
    "FUNCTION_HELP",
    "PATTERN_FUNCTIONS",
    "Analysis",
    "Evaluator",
    "ExpressionError",
    "Node",
    "bind_indicator_args",
    "parse",
    "tokenize",
]
