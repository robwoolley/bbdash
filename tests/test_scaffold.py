import bbdash
import bbdash.collector


def test_version() -> None:
    assert bbdash.__version__


def test_collector_importable() -> None:
    assert bbdash.collector.__doc__
