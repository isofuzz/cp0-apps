#!/usr/bin/env python3
"""calc: a scientific calculator for the CardputerZero.

Type an expression on the keyboard and press Enter to evaluate it. Del
(backspace) edits, Esc quits. `d` switches trig functions between degrees and
radians (shown in the title). The last three results stay on screen, and `ans`
holds the previous result.

Tab switches to GRAPH mode: type an expression in `x` (e.g. sin(x), x^2-3,
1/x) and Enter plots y = f(x). While a plot is shown, Fn+z / Fn+c pan left and
right and Fn+f / Fn+x zoom in and out; Enter or Del returns to editing the
expression. The y-range auto-scales to the curve. Tab switches back. The plot
uses the same safe evaluator with `x` bound per column (sample_fx); columns
where f(x) has no value — divide by zero, a domain error, overflow — are just
skipped, so the line breaks instead of crashing.

Supported:
  + - * /            add / subtract / multiply / divide
  ^                  power (mapped to ** before parsing)
  %                  modulo
  ( )                grouping, and unary minus (-3)
  functions          sin cos tan asin acos atan log(base10) ln sqrt exp abs
  constants          pi  e  ans

Input is never passed to eval(). It is parsed with ast.parse(..., mode="eval")
and walked by safe_eval, which allows only numbers, the operators above, the
listed functions and constants. Anything else (attribute access, __import__,
lambdas, subscripts, ...) is rejected with an error.

The evaluator and its self-test use only the stdlib, so they can be tested
without cp0 or PIL:
    cd apps/calc && python3 -c "import main; main._selftest()"

Preview on a computer (needs the cp0 SDK on the path):
    tools/cp0-preview apps/calc "text:2+2 enter wait:1 d text:+sin(30) enter"
"""
import ast
import math
import operator
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# cp0 (and PIL) are only needed for the GUI; the evaluator works without them.
try:
    import cp0
except Exception:          # noqa: BLE001
    cp0 = None


# ---------------------------------------------------------------- safe evaluator
class CalcError(Exception):
    """A user-facing evaluation error (bad syntax, unknown name, math domain)."""


# Whole numbers are exact (Python ints) but capped: 9^9^9 would take minutes and
# hundreds of MB, and an int past ~4300 digits can't even be printed. 4000 bits
# is about 1200 digits, far more than the screen shows.
MAX_INT_BITS = 4000


def _too_big():
    return CalcError("number too big")


def _pow(a, b):
    """a ** b, refused before it runs when an exact integer result would pass
    MAX_INT_BITS, and never a complex number ((-8)^(1/3) is a math error)."""
    if isinstance(a, int) and isinstance(b, int) and b > 0 and abs(a) > 1:
        if b * (abs(a).bit_length() - 1) > MAX_INT_BITS:
            raise _too_big()
    r = operator.pow(a, b)
    if isinstance(r, complex):
        raise ValueError("complex result")
    return r


_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: _pow,
    ast.Mod: operator.mod,
}
_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _funcs(deg):
    """Allowed functions. In degree mode trig takes and returns degrees."""
    if deg:
        return {
            "sin": lambda x: math.sin(math.radians(x)),
            "cos": lambda x: math.cos(math.radians(x)),
            "tan": lambda x: math.tan(math.radians(x)),
            "asin": lambda x: math.degrees(math.asin(x)),
            "acos": lambda x: math.degrees(math.acos(x)),
            "atan": lambda x: math.degrees(math.atan(x)),
            "log": math.log10, "ln": math.log, "sqrt": math.sqrt,
            "exp": math.exp, "abs": abs,
        }
    return {
        "sin": math.sin, "cos": math.cos, "tan": math.tan,
        "asin": math.asin, "acos": math.acos, "atan": math.atan,
        "log": math.log10, "ln": math.log, "sqrt": math.sqrt,
        "exp": math.exp, "abs": abs,
    }


def _eval(node, funcs, consts):
    """Walk one validated AST node. Allowed: Expression, numeric constants,
    + - * / ** % binary ops, unary +/-, calls to `funcs`, and the names in
    `consts`. Anything else raises CalcError. Shared by safe_eval (plain
    expressions) and sample_fx (the same grammar with `x` bound per sample)."""
    if isinstance(node, ast.Expression):
        return _eval(node.body, funcs, consts)
    # numbers (ast.Constant on 3.8+; booleans/strings/None rejected)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError("only numbers allowed")
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        r = _BINOPS[type(node.op)](_eval(node.left, funcs, consts),
                                   _eval(node.right, funcs, consts))
        if isinstance(r, int) and r.bit_length() > MAX_INT_BITS:   # e.g. big * big
            raise _too_big()
        return r
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARYOPS:
        return _UNARYOPS[type(node.op)](_eval(node.operand, funcs, consts))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise CalcError("bad function call")
        if node.keywords:
            raise CalcError("no keyword args")
        fn = funcs.get(node.func.id)
        if fn is None:
            raise CalcError("unknown function '%s'" % node.func.id)
        if len(node.args) != 1:                 # every function here takes one number
            raise CalcError("%s() takes one number" % node.func.id)
        arg = _eval(node.args[0], funcs, consts)
        try:
            return fn(arg)
        except TypeError:
            raise CalcError("bad argument to %s()" % node.func.id)
    if isinstance(node, ast.Name):
        if node.id in consts:
            return consts[node.id]
        raise CalcError("unknown name '%s'" % node.id)
    raise CalcError("not allowed")


def _parse(expr):
    """Parse an expression (mapping ^ -> **) to an AST, or raise CalcError."""
    try:
        return ast.parse(expr.replace("^", "**"), mode="eval")
    except SyntaxError:
        raise CalcError("syntax error")


def safe_eval(expr, deg=False, ans=0.0):
    """Evaluate a math expression string safely (no eval/exec).

    Allowed AST nodes: Expression, numeric constants, + - * / ** % binary ops,
    unary +/-, calls to the functions in _funcs, and the names pi, e and ans.
    Anything else raises CalcError. `^` is mapped to `**` before parsing.
    """
    tree = _parse(expr)
    consts = {"pi": math.pi, "e": math.e, "ans": ans}
    try:
        return _eval(tree, _funcs(deg), consts)
    except CalcError:
        raise
    except ZeroDivisionError:
        raise CalcError("divide by zero")
    except (ValueError, OverflowError):
        raise CalcError("math error")


def sample_fx(expr, x0, x1, cols, deg=False):
    """Sample y = f(x) across [x0, x1] into `cols` points for plotting.

    Parses the expression ONCE, then evaluates it at each x with `x` bound as a
    variable (pi and e are still available; ans is 0 in graph mode). Returns a
    list of (x, y): y is a finite float, or None where f(x) has no usable value
    (domain error, divide-by-zero, overflow, nan/inf, or a non-number) so the
    caller just breaks the line there. Raises CalcError only for a bad or
    forbidden expression (so it is reported once, not per column)."""
    tree = _parse(expr)
    funcs = _funcs(deg)
    cols = max(1, int(cols))
    out = []
    for i in range(cols):
        x = x0 if cols == 1 else x0 + (x1 - x0) * i / (cols - 1)
        consts = {"pi": math.pi, "e": math.e, "ans": 0.0, "x": x}
        try:
            y = _eval(tree, funcs, consts)
            if isinstance(y, bool) or not isinstance(y, (int, float)):
                y = None
            else:
                y = float(y)           # a huge int overflows here: caught below
                if not math.isfinite(y):
                    y = None
        except CalcError as e:
            if str(e) == "number too big":
                y = None               # too big at this x only: skip the column
            else:
                raise                  # forbidden/bad expression: report once
        except (ValueError, OverflowError, ZeroDivisionError):
            y = None                   # no value at this x: skip the column
        out.append((x, y))
    return out


def plot_range(samples, pad=0.08):
    """A sensible (y_lo, y_hi) for the sampled points, with a little padding.
    Falls back to (-1, 1) when nothing is finite, and widens a flat line."""
    ys = [y for _, y in samples if y is not None]
    if not ys:
        return (-1.0, 1.0)
    lo, hi = min(ys), max(ys)
    if lo == hi:
        d = max(1.0, abs(lo) * 0.1)    # +-1 vanishes next to 1e300: pad by magnitude
        rlo, rhi = lo - d, hi + d
    else:
        m = (hi - lo) * pad
        rlo, rhi = lo - m, hi + m
    if not (math.isfinite(rlo) and math.isfinite(rhi) and math.isfinite(rhi - rlo)):
        rlo, rhi = max(lo, -8e307), min(hi, 8e307)   # keep hi - lo a finite float
        if rlo == rhi:
            rlo, rhi = rlo - abs(rlo) * 0.1, rhi + abs(rhi) * 0.1
    if not rhi > rlo:
        return (-1.0, 1.0)
    return (rlo, rhi)


def fmt(v):
    """Format a result: whole floats as ints, others to 10 significant digits."""
    try:
        if isinstance(v, bool):
            return str(v)
        if isinstance(v, float):
            if v != v:
                return "nan"
            if v in (float("inf"), float("-inf")):
                return "inf" if v > 0 else "-inf"
            if v == int(v) and abs(v) < 1e15:
                return str(int(v))
            return "%.10g" % v
        return str(v)
    except (ValueError, OverflowError):
        return str(v)


def _selftest():
    """Check the evaluator. Needs no cp0 or PIL.

    Run from inside apps/calc:  python3 -c "import main; main._selftest()"
    """
    assert safe_eval("2+2") == 4, "2+2"
    assert safe_eval("sin(0)") == 0, "sin(0) rad"
    assert safe_eval("2^10") == 1024, "2^10"
    assert safe_eval("10%3") == 1, "modulo"
    assert safe_eval("-2^2") == -4, "unary + power"       # -(2**2)
    assert safe_eval("(1+2)*3") == 9, "parens"
    assert safe_eval("sqrt(9)") == 3, "sqrt"
    assert abs(safe_eval("sin(90)", deg=True) - 1) < 1e-9, "sin(90) deg"
    assert abs(safe_eval("log(1000)") - 3) < 1e-9, "log10"
    assert safe_eval("ans+1", ans=41) == 42, "ans"
    # Anything outside the allowed set must raise.
    for bad in ("__import__('os')", "open('x')", "os.system('x')",
                "a.b", "[1,2,3]", "lambda: 1", "1 if 1 else 2", "x",
                "(1).__class__", "2 & 3"):
        try:
            safe_eval(bad)
        except CalcError:
            pass
        else:
            raise AssertionError("should have rejected: %r" % bad)

    # --- graph mode: sampling y = f(x) ---
    s = sample_fx("x^2", -3, 3, 7)
    assert len(s) == 7, "sample: one point per column"
    assert s[0] == (-3.0, 9.0) and s[-1] == (3.0, 9.0), "sample: x bound, endpoints"
    assert s[3][1] == 0.0, "sample: f(0)=0"
    # trig honours deg/rad in graph mode too
    sd = sample_fx("sin(x)", 0, 90, 2, deg=True)
    assert abs(sd[-1][1] - 1) < 1e-9, "sample: sin(90)=1 in degrees"
    sr = sample_fx("sin(x)", 0, math.pi / 2, 2, deg=False)
    assert abs(sr[-1][1] - 1) < 1e-9, "sample: sin(pi/2)=1 in radians"
    # a divide-by-zero / domain column becomes None, never a crash
    sz = sample_fx("1/x", -1, 1, 3)
    assert sz[1] == (0.0, None), "sample: 1/0 -> None"
    assert any(y is not None for _, y in sz), "sample: other columns still plot"
    sl = sample_fx("ln(x)", -2, -1, 3)
    assert all(y is None for _, y in sl), "sample: ln of negatives -> None"
    # non-finite results are dropped
    assert sample_fx("exp(x)", 1000, 1000, 1)[0][1] is None, "sample: overflow -> None"
    # auto-scale is sane and pads a flat line
    plo, phi = plot_range(sample_fx("x^2", -3, 3, 7))
    assert abs(plo - -0.72) < 1e-9 and abs(phi - 9.72) < 1e-9, "plot_range: padded"
    lo, hi = plot_range([(0, 5.0), (1, 5.0)])
    assert lo < 5 < hi, "plot_range: flat line widened"
    assert plot_range([(0, None), (1, None)]) == (-1.0, 1.0), "plot_range: empty fallback"
    for flat in (1e300, -1e300, 1.7e308, 0.0):
        lo, hi = plot_range([(0, flat), (1, flat)])
        assert lo < hi and math.isfinite(hi - lo), "plot_range: flat %r has a range" % flat
    lo, hi = plot_range([(0, -1.7e308), (1, 1.7e308)])
    assert lo < hi and math.isfinite(hi - lo), "plot_range: full-span range stays finite"
    # size limits: these must answer at once, not hang or eat the RAM
    import time as _t
    t0 = _t.time()
    for big in ("9^9^9", "2^100000", "10^4000", "(10^1000)^5", "(2^3999)*(2^3999)"):
        try:
            safe_eval(big)
        except CalcError:
            pass
        else:
            raise AssertionError("should be too big: %r" % big)
    assert _t.time() - t0 < 1.0, "size limits are checked before computing"
    assert safe_eval("2^1000") == 2 ** 1000, "exact big ints still work"
    assert len(fmt(safe_eval("2^3999"))) > 1000, "the biggest allowed int prints"
    for bad in ("sin()", "sqrt(1,2)", "abs(1,2,3)", "(-8)^(1/3)"):
        try:
            safe_eval(bad)
        except CalcError:
            pass
        else:
            raise AssertionError("should be an error: %r" % bad)
    for bad in ("sin()", "sqrt(x,2)"):
        try:
            sample_fx(bad, -1, 1, 4)
        except CalcError:
            pass
        else:
            raise AssertionError("graph should report: %r" % bad)
    big = sample_fx("10^400 + x", -1, 1, 3)
    assert all(y is None for _, y in big), "graph: a value past float range is a gap"
    # forbidden input is rejected in graph mode as well (reported once)
    for bad in ("x.__class__", "__import__('os')", "open(x)", "[x]"):
        try:
            sample_fx(bad, -1, 1, 4)
        except CalcError:
            pass
        else:
            raise AssertionError("graph should have rejected: %r" % bad)

    print("calc selftest ok")


# ---------------------------------------------------------------- GUI
HELP = {
    "calc": [("enter", "work it out"), ("tab", "graph mode"), ("d", "degrees or radians"),
             ("del", "erase one character")],
    "edit": [("enter", "plot it"), ("tab", "back to the calculator"), ("d", "degrees or radians"),
             ("del", "erase one character")],
    "plot": [("fn+z/c", "pan left and right"), ("fn+f/x", "zoom in and out"),
             ("enter", "edit the expression"), ("tab", "back to the calculator"),
             ("d", "degrees or radians")],
}
ABOUT = (
    "A scientific calculator. Type an expression; ans holds the last result.\n\n"
    "Functions: sin cos tan asin acos atan log (base 10) ln sqrt exp abs. "
    "Constants: pi e ans. Operators: + - * / ^ %. The last three results stay on screen.\n\n"
    "Graph mode plots y = f(x) for an expression in x, like sin(x) or x^2-3. "
    "The y-range scales to the curve, and gaps (divide by zero) just break the line.")


def _fit(app, s, size, maxw):
    """Trim a string from the left to fit maxw px, with a leading ellipsis."""
    if app.text_width(s, size=size) <= maxw:
        return s
    while len(s) > 1 and app.text_width("…" + s, size=size) > maxw:
        s = s[1:]
    return "…" + s


def draw(app, expr, result, error, deg, history, tick):
    W, H = cp0.W, cp0.H
    app.title("calc", right="DEG" if deg else "RAD")

    # last three "expr = result" lines above the input
    y = 30
    for e, r in history[-3:]:
        line = _fit(app, "%s = %s" % (e, r), 11, W - 16)
        app.text(8, y, line, size=11, color=cp0.DIM)
        y += 14

    app.line(8, 74, W - 8, 74, cp0.DIM)

    # live input expression with a blinking cursor
    cursor = "_" if (tick // 6) % 2 == 0 else " "
    shown = _fit(app, (expr or "") + cursor, 17, W - 16)
    app.text(8, 82, shown, size=17)

    # result (big) or error
    if error:
        app.text(8, 116, _fit(app, "err: " + error, 15, W - 16), size=15, color=cp0.BAD)
    elif result is not None:
        size = 34
        while size > 15 and app.text_width(result, size=size) > W - 16:
            size -= 2
        app.text(0, 112, result, size=size, bold=True, color=cp0.GOOD,
                 align="center", width=W)

    app.hint("enter= · tab graph · d DEG/RAD · ?")


# plot box, in screen pixels: x 8..311 (304 wide), y 28..139 (112 tall),
# leaving a row below for the x-range labels and the hint line.
GX0, GY0, GW, GH = 8, 28, 304, 112


def draw_graph(app, gexpr, samples, ylo, yhi, x0, x1, deg, editing, error, tick):
    W, H = cp0.W, cp0.H
    app.title("calc", right=("graph  DEG" if deg else "graph  RAD"))
    app.rect(GX0, GY0, GW, GH, color=cp0.DIM)

    if samples:
        def ypx(y):
            return int(round(GY0 + (yhi - y) / (yhi - ylo) * (GH - 1)))
        # axes through the origin, when the origin is on screen
        if ylo <= 0 <= yhi:
            ay = ypx(0.0)
            app.line(GX0, ay, GX0 + GW - 1, ay, cp0.MID)
        if x0 <= 0 <= x1:
            ax = int(round(GX0 + (0.0 - x0) / (x1 - x0) * (GW - 1)))
            app.line(ax, GY0, ax, GY0 + GH - 1, cp0.MID)
        # the curve: one sample per pixel column, break the line at gaps
        prev = None
        for i, (_, y) in enumerate(samples):
            if y is None:
                prev = None
                continue
            py = ypx(y)
            py = GY0 if py < GY0 else (GY0 + GH - 1 if py >= GY0 + GH else py)
            px = GX0 + i
            if prev is not None:
                app.line(prev[0], prev[1], px, py, cp0.ACCENT)
            prev = (px, py)
        # y-range on the right edge, x-range on the row under the box
        app.text(0, GY0 + 1, fmt_short(yhi), size=10, color=cp0.DIM,
                 align="right", width=GX0 + GW - 3)
        app.text(0, GY0 + GH - 11, fmt_short(ylo), size=10, color=cp0.DIM,
                 align="right", width=GX0 + GW - 3)
        app.text(GX0, GY0 + GH + 1, fmt_short(x0), size=10, color=cp0.DIM)
        app.text(0, GY0 + GH + 1, fmt_short(x1), size=10, color=cp0.DIM,
                 align="right", width=W - 8)

    # the expression: centred prompt when fresh/empty, else top-left in the box
    cursor = "_" if editing and (tick // 6) % 2 == 0 else ""
    label = "y=" + (gexpr or "") + cursor
    if not samples and not error:
        app.text(0, GY0 + GH // 2 - 8, label, size=15, color=cp0.ACCENT,
                 align="center", width=W)
        app.text(0, GY0 + GH // 2 + 12, "type an expression in x", size=11,
                 color=cp0.DIM, align="center", width=W)
    else:
        app.text(GX0 + 2, GY0 + 1, _fit(app, label, 12, GW - 48), size=12,
                 color=cp0.ACCENT)
    if error:
        app.text(0, GY0 + GH // 2 + 6, "err: " + error, size=13, color=cp0.BAD,
                 align="center", width=W)
    app.hint("type f(x) · enter plot · tab calc · ?" if editing
             else "Fn zxcf pan/zoom · enter edit · tab · ?")


def fmt_short(v):
    """A compact axis label (3 significant digits, trailing zeros trimmed)."""
    if v == int(v) and abs(v) < 1e6:
        return str(int(v))
    return ("%.3g" % v)


def main():
    if cp0 is None:                       # pragma: no cover
        raise SystemExit("calc: cp0 SDK not available (run on the device or under cp0-preview)")

    app = cp0.App("calc", fps=12, letter_arrows=False)   # letters are typed
    app.esc_quits = True

    expr = ""
    result = None
    error = None
    deg = False
    ans = 0.0
    history = []
    tick = 0

    # graph mode state
    mode = "calc"                 # "calc" | "graph"
    gexpr = ""
    gsamples = None               # None until the first plot
    gerror = None
    gx0, gx1 = -10.0, 10.0
    gylo, gyhi = -1.0, 1.0

    def regraph():
        """Recompute the plotted samples + y-range for the current f(x)/range."""
        nonlocal gsamples, gerror, gylo, gyhi
        if not gexpr.strip():
            gsamples, gerror = None, None
            return
        try:
            gsamples = sample_fx(gexpr, gx0, gx1, GW, deg=deg)
            gylo, gyhi = plot_range(gsamples)
            gerror = None
        except CalcError as e:
            gsamples, gerror = None, str(e)

    while app.running:
        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                app.message(ABOUT, title="calc  help",
                            keys=HELP["calc" if mode == "calc" else
                                      ("edit" if gsamples is None else "plot")])
                continue
            if n == "tab":                        # swap calculator <-> graph
                mode = "graph" if mode == "calc" else "calc"
                continue
            if mode == "calc":
                if n == "enter":
                    if expr.strip():
                        try:
                            v = safe_eval(expr, deg=deg, ans=ans)
                            ans = v
                            result = fmt(v)
                            error = None
                            history.append((expr, result))
                            del history[:-20]
                            expr = ""
                        except CalcError as e:
                            error = str(e)
                            result = None
                elif n == "del":
                    expr = expr[:-1]
                    error = None
                elif n == "d":            # free key: no function or constant uses 'd'
                    deg = not deg
                elif k.ch and k.ch.isprintable() and k.ch != " ":
                    expr += k.ch
                    error = None
            else:                                  # graph mode
                if n == "d":
                    deg = not deg
                    regraph()
                elif gsamples is None:             # editing the expression
                    if n == "enter":
                        regraph()
                    elif n == "del":
                        gexpr = gexpr[:-1]
                        gerror = None
                    elif k.ch and k.ch.isprintable() and k.ch != " ":
                        gexpr += k.ch
                        gerror = None
                else:                              # viewing a plot: pan / zoom
                    span = gx1 - gx0
                    if n == "left":
                        gx0 -= span * 0.25; gx1 -= span * 0.25; regraph()
                    elif n == "right":
                        gx0 += span * 0.25; gx1 += span * 0.25; regraph()
                    elif n == "up":                # zoom in
                        c = (gx0 + gx1) / 2
                        gx0, gx1 = c - span * 0.4, c + span * 0.4; regraph()
                    elif n == "down":              # zoom out
                        c = (gx0 + gx1) / 2
                        gx0, gx1 = c - span * 0.625, c + span * 0.625; regraph()
                    elif n in ("enter", "del"):    # back to editing the expression
                        gsamples = None

        if not app.running:
            break
        tick += 1

        app.clear()
        if mode == "calc":
            draw(app, expr, result, error, deg, history, tick)
        else:
            draw_graph(app, gexpr, gsamples, gylo, gyhi, gx0, gx1, deg,
                       gsamples is None, gerror, tick)
        app.show()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        main()
