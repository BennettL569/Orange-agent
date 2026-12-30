r"""The units of siunitx as symbols (``papers/wordunits.py``)."""

from __future__ import annotations

import pytest
from orange_core.papers.wordunits import written_unit


@pytest.mark.parametrize(
    ("unit", "symbols"),
    [
        ("\\watt\\per\\metre\\per\\kelvin", "W~m^{-1}~K^{-1}"),
        ("\\watt\\per\\square\\meter\\per\\kelvin", "W~m^{-2}~K^{-1}"),
        ("\\per\\second", "s^{-1}"),
        ("\\square\\centi\\metre\\cubed", "cm^{3}"),
        ("\\metre\\tothe{4}\\per\\second\\tothe{-2}", "m^{4}~s^{2}"),
        ("\\raiseto{3}\\milli\\metre", "mm^{3}"),
        ("\\mega\\bit\\per\\second", "Mbit~s^{-1}"),
        ("\\um\\per\\ms", "μm~ms^{-1}"),
        ("\\percent", "\\%"),
        ("W.m^{-2}.K^{-1}", "W~m^{-2}~K^{-1}"),
        ("kg\\,m/s^2", "kg~m/s^{2}"),
        ("\\metre/\\second", "m/s"),
        ("\\text{req}\\per\\second", "{req}~s^{-1}"),
        ("\\text{per day}", "{per~day}"),
        ("{}^{\\circ}C", "\\degreeCelsius"),
        ("$\\mu$m", "μm"),
        ("m^{-0.5} x_{h}", "m^{-0.5}~x_{h}"),
        ("\\kilo", "k"),
        ("", ""),
    ],
)
def test_a_unit_in_symbols(unit: str, symbols: str) -> None:
    unknown: list[str] = []
    assert (written_unit(unit, unknown.append), unknown) == (symbols, [])


def test_an_unknown_unit_keeps_its_name_and_is_told() -> None:
    unknown: list[str] = []
    assert written_unit("\\kilo\\widget\\per\\second", unknown.append) == "kwidget~s^{-1}"
    assert unknown == ["\\widget"]
