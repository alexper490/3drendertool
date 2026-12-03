#! python3
"""Minimal check that Rhino can run a Python 3 script unattended. Writes rhino_probe.json."""

import json
import os
import sys

import Rhino

out = os.environ.get("SOLE2CAD_PROBE_OUT") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "rhino_probe.json"
)
info = {
    "rhino_version": str(Rhino.RhinoApp.Version),
    "python": sys.version,
    "exe": str(Rhino.RhinoApp.ExeVersion) if hasattr(Rhino.RhinoApp, "ExeVersion") else None,
}
with open(out, "w", encoding="utf-8") as fh:
    json.dump(info, fh, indent=2)
