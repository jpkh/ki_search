##########################################################
#
# Script: log_util.py
# Author: Jani Hirvinen (jpkh)
# Contact: jphelirc@gmail.com
# Repository: https://github.com/jpkh/ki_search
#
# Copyright (c) 2026 Jani Hirvinen
# License: GPL-3.0 - see the LICENSE file
#
# Description: Logging helper.
#
##########################################################

def log_message(message, log_type="INFO"):
    """Best-effort scripting console logging; never break plugin operations."""
    # KiCad 10 SWIG pcbnew has no GetKernel() binding. Console output is
    # supported both inside PCB Editor and in the standalone launcher.
    try:
        print("[KI-Search] [{}] {}".format(log_type, message))
    except Exception:
        pass
