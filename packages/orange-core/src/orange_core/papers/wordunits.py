r"""The units of siunitx written out as symbols.

pandoc knows only a part of them: it drops ``\giga\byte``, misreads the second ``\per`` of a unit and does not know
``\DeclareSIUnit``. Symbols it reads right in the text and in formulas (``W~m^{-2}~K^{-1}``), so every unit becomes that.
"""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = ["UNIT_COMMANDS", "UNIT_NAMES", "written_unit"]

#: the commands with a unit -> the shape of their arguments; the last one is the unit
UNIT_COMMANDS = {
    "si": "om", "unit": "om", "SI": "omom", "qty": "omm", "SIlist": "omm", "qtylist": "omm", "SIrange": "ommm", "qtyrange": "ommm",
}  # fmt: skip


def _pairs(text: str) -> dict[str, str]:
    return dict(pair.split("=") for pair in text.split())


_PREFIXES = _pairs(
    "quecto=q ronto=r yocto=y zepto=z atto=a femto=f pico=p nano=n micro=μ mu=μ milli=m centi=c deci=d deca=da deka=da hecto=h kilo=k mega=M "
    "giga=G tera=T peta=P exa=E zetta=Z yotta=Y ronna=R quetta=Q kibi=Ki mebi=Mi gibi=Gi tebi=Ti pebi=Pi exbi=Ei zebi=Zi yobi=Yi"
)
_SYMBOLS = _pairs(
    "metre=m meter=m kilogram=kg gram=g second=s ampere=A kelvin=K mole=mol candela=cd becquerel=Bq celsius=\\degreeCelsius degreeCelsius=\\degreeCelsius coulomb=C farad=F "
    "gray=Gy hertz=Hz henry=H joule=J katal=kat lumen=lm lux=lx newton=N ohm=Ω Omega=Ω pascal=Pa radian=rad siemens=S sievert=Sv steradian=sr "
    "tesla=T volt=V watt=W weber=Wb astronomicalunit=au atomicmassunit=u amu=u bar=bar barn=b bel=B decibel=dB dalton=Da day=d electronvolt=eV "
    "hectare=ha hour=h knot=kn litre=L liter=L minute=min mmHg=mmHg nauticalmile=M neper=Np tonne=t angstrom=Å arcminute=′ arcmin=′ arcsecond=″ "
    "degree=° percent=\\% bit=bit byte=B cdot=·"
) | {
    name: re.sub("^u", "μ", name).replace("ohm", "Ω")
    for name in (
        "A pA nA uA mA kA Hz mHz kHz MHz GHz THz mol fmol pmol nmol umol mmol kmol V pV nV uV mV kV l ml ul hl L mL uL hL g fg pg ng ug mg kg "
        "W nW uW mW kW MW GW J uJ mJ kJ eV meV keV MeV GeV TeV kWh m pm nm um mm cm dm km K dB F fF pF nF uF mF H fH pH nH uH mH C nC uC mC "
        "T uT mT N mN kN MN Pa kPa MPa GPa mohm kohm Mohm s as fs ps ns us ms"
    ).split()
}
_POWERS = {"square": "2", "cubic": "3", "squared": "2", "cubed": "3"}
_FONTS = frozenset("text textrm textup textnormal mathrm mathup operatorname".split())
#: what siunitx gives a meaning of its own in a unit
UNIT_NAMES = frozenset({"per", "tothe", "raiseto"}).union(_PREFIXES, _SYMBOLS, _POWERS)
_PART = re.compile(
    r"\\(?P<raised>tothe|raiseto)\s*(?:\{(?P<to>[^{}]*)\}|(?P<digit>\d))|\\(?P<word>[A-Za-z]+)|"
    r"\^\s*(?:\{(?P<power>[^{}]*)\}|(?P<sign>[^\s{}\\]))|_(?:\{[^{}]*\}|[^\s{}\\])|\\[,;:! ]|[.~\s]|(?P<symbol>(?:\\[^A-Za-z,;:! ]|[^\\.~\s^_])+)"
)
_CIRCLE = re.compile(r"(?:\{\}\s*)?\^\s*(?:\{\s*\\circ\s*\}|\\circ(?![A-Za-z]))\s*")


def written_unit(unit: str, unknown: Callable[[str], None]) -> str:
    """``unit`` in symbols. A unit nobody knows is called by its name, and ``unknown`` is told."""
    units: list[list[str]] = []  # symbol, sign of the power, power
    prefix = sign = power = ""

    def add(symbol: str) -> None:
        nonlocal prefix, sign, power
        units.append([prefix + symbol, sign, power])
        prefix = sign = power = ""

    for part in _PART.finditer(_CIRCLE.sub("°", re.sub(r"(?<!\\)\$", " ", unit))):
        word, given = part["word"], part["to"] or part["digit"] or part["power"] or part["sign"]
        if word == "per":
            sign = "-"
        elif word in _PREFIXES:
            prefix += _PREFIXES[word]
        elif word in ("square", "cubic") or part["raised"] == "raiseto":
            power = given or _POWERS[word]
        elif units and (given or word in _POWERS):
            units[-1][2] = given or _POWERS[word]
        elif units and part[0][0] == "_":
            units[-1][0] += part[0]
        elif word is not None and word not in _FONTS:
            if word not in _SYMBOLS:
                unknown("\\" + word)
            add(_SYMBOLS.get(word, word))
        elif part["symbol"] or part[0][0] in "^_":
            add(part[0].replace("°C", _SYMBOLS["celsius"]))  # pandoc puts a space into °C
    if prefix:
        add("")
    out = ""
    for symbol, sign, power in units:
        power = (power.removeprefix("-") if power.startswith("-") else "-" + (power or "1")) if sign else power
        out += ("" if not out or out.endswith("/") or symbol.startswith("/") else "~") + symbol + ("^{" + power + "}" if power else "")
    return out
