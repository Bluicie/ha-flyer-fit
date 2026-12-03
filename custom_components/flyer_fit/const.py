"""Constants for the Flyer FIT integration."""

from datetime import timedelta
import logging

DOMAIN = "flyer_fit"
LOGGER = logging.getLogger(__package__)

# How often to read the bike while it is switched on. Each read holds the bike's
# single Bluetooth connection for a few seconds, so keep this modest.
UPDATE_INTERVAL = timedelta(minutes=2)

# When the bike is switched on, wait this many seconds before the first read, so it
# has finished starting up.
POWER_ON_DELAY = 20

# Readings with changed raw values kept for the diagnostics download.
HISTORY_SIZE = 300

DEFAULT_ASSIST_MODES = ["off", "eco", "std", "auto", "high"]
