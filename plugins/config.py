##########################################################
#
# Script: config.py
# Author: Jani Hirvinen (jpkh)
# Contact: jphelirc@gmail.com
# Repository: https://github.com/jpkh/ki_search
#
# Copyright (c) 2026 Jani Hirvinen
# License: GPL-3.0 - see the LICENSE file
#
# Description: Defaults: columns, settings filename, plugin version.
#
##########################################################

import os

settingsFileName = 'ki-search-options.json'

# Shown in the dialog title; bump together with metadata.json
plugin_version = '1.1.7'

# Stamp stored on every imported component row (invisible, internal only).
# Bump it whenever the components table schema changes in a way that
# affects how rows are written.
SCHEMA_VERSION = 1

# (key, header, width, right-aligned?)
COLUMNS = [
    ('lcsc_part_number',        'Supplier Pn',  120, False),
    ('manufacture_part_number', 'Mfg Part Nr',  150, False),
    ('manufacturer',            'Manufacturer', 120, False),
    ('package',                 'Package',      100, False),
    ('footprint',               'Footprint',    200, False),
    ('description',             'Description',  400, False),
    ('order_qty',               'O-Qty',        70,  True),
    ('unit_price',              'UP($)',        70,  True),
    ('order_price',             'OP($)',        70,  True),
    ('location',                'LOC',          60,  False),
]

# Static storage bin codes (manual list for now; an editor is planned later).
LOCATIONS = (
    ['R{:02d}'.format(n) for n in range(1, 29)] +
    ['B{:02d}'.format(n) for n in range(1, 9)] +
    ['BU{}'.format(n) for n in range(1, 9)]
)

# Shown in the LOC column when a component has no location assigned yet.
LOCATION_EMPTY = '+++'

default_db_filename = 'components.db'

# Default database location relative to USER_DOCS (Documents).
# Version-independent on purpose: one database shared by every KiCad
# version the plugin runs on (8/9/10). The folder is created on demand
# and is never touched by PCM.
default_db_relpath = os.path.join('KiCad', 'ki-search', default_db_filename)
