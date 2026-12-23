"""Runs the Kakapo conformance kit on this plugin. Point VS_CONFORMANCE at the kit's folder (sdk/conformance).

    VS_CONFORMANCE=/path/to/kakapo/sdk/conformance python -m pytest tests
"""
import importlib
import os
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent


def test_the_plugin_passes_the_conformance_kit():
    kit = os.environ.get("VS_CONFORMANCE")
    if kit and kit not in sys.path:
        sys.path.insert(0, kit)
    try:
        vs_conformance = importlib.import_module("vs_conformance")
    except ImportError:
        pytest.skip("set VS_CONFORMANCE to the folder holding vs_conformance")
    report = vs_conformance.run(PLUGIN)
    assert report.ok, report.text()
