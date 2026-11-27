"""Da Nang surface-water and urban-heat monitoring from Sentinel-2 / Landsat."""

from importlib.metadata import PackageNotFoundError, version

try:
    # Single source of truth: pyproject.toml.
    __version__ = version("swuhi")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "1.0.0"

__all__ = ["__version__"]
