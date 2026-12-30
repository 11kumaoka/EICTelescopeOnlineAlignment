"""Common per-view monitoring cadence, in seconds."""

import argparse


REFRESH_DEFAULTS = dict(hits=3, correlations=3, quality=5, tracks=5, events=3, alignment=5, statistics=2,
                        status=1)


def refresh_interval(value):
    view, _, seconds = value.partition("=")
    if view not in REFRESH_DEFAULTS or not seconds.isascii() or not seconds.isdecimal() or not 1 <= int(seconds) <= 3600:
        raise argparse.ArgumentTypeError("Expected VIEW=SECONDS, 1 to 3600")
    return view, int(seconds)
