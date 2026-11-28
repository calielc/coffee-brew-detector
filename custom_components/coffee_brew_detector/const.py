"""Constants for Coffee Brew Detector."""

DOMAIN = "coffee_brew_detector"

CONF_POWER_ENTITY = "power_entity"
CONF_PLUG_HOST = "plug_host"
CONF_POLL_SECONDS = "poll_seconds"

DEFAULT_NAME = "Coffee maker"
DEFAULT_POLL_SECONDS = 0.5

STORAGE_VERSION = 1
WAVE_LOG_SIZE = 1000

SERVICE_LABEL = "label_wave"
SERVICE_DELETE_PROFILE = "delete_profile"
ATTR_PROFILE = "profile"
ATTR_DRINK = "drink"
ATTR_CONFIG_ENTRY = "config_entry_id"
SERVICE_DETECT_PROFILE = "detect_profile"
SERVICE_CANCEL_DETECT_PROFILE = "cancel_detect_profile"
SERVICE_START_DETECTION = "start_detection"
SERVICE_STOP_DETECTION = "stop_detection"
SERVICE_SET_COUNT = "set_count"
ATTR_COUNT = "count"
ATTR_KEEP_COUNTER = "keep_counter"
