"""Restore known LCSC package codes altered by spreadsheet exports.

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""

# Only unambiguous common imperial codes with a dropped leading zero.
# Do not zero-pad arbitrary numbers: 1005, for example, is also a valid
# metric package code and cannot be inferred to mean 01005.
_LEADING_ZERO_PACKAGES = {
    '201': '0201',
    '402': '0402',
    '603': '0603',
    '805': '0805',
}


def normalize_lcsc_package(value):
    """Preserve ordinary package names and repair known numeric exports."""
    package = '' if value is None else str(value).strip()
    if package.endswith('.0') and package[:-2] in _LEADING_ZERO_PACKAGES:
        package = package[:-2]
    return _LEADING_ZERO_PACKAGES.get(package, package)
