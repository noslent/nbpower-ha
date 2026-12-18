"""Load the integration's pure modules without Home Assistant installed.

api.py imports .const, which imports homeassistant.const; a stub stands in
for it. __init__.py (which needs Home Assistant) is never run.
"""
import importlib.util
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "nbpower"

try:
    import homeassistant.const  # noqa: F401  (use the real one when installed)
except ImportError:
    ha = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.CONF_SCAN_INTERVAL = "scan_interval"
    sys.modules.setdefault("homeassistant", ha)
    sys.modules["homeassistant.const"] = ha_const

pkg = types.ModuleType("nbpower")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["nbpower"] = pkg
for name in ("const", "hourly", "cycles", "api"):
    spec = importlib.util.spec_from_file_location(f"nbpower.{name}", PKG_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"nbpower.{name}"] = module
    spec.loader.exec_module(module)
