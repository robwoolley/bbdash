"""BitBake Dashboard — passive monitor for concurrent BitBake builds."""

try:
    from bbdash._version import __version__
except ImportError:
    # Editable/dev checkout that hasn't been built yet (no tags, or built
    # without hatch-vcs writing the version file): not an error, just unknown.
    __version__ = "0.0.0.dev0+unknown"
