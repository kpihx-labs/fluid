"""Fluid P2P meta-placement CLI package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("fluid")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"
