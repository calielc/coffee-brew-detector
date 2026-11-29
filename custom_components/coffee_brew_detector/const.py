"""Constants for Coffee Brew Detector."""

DOMAIN = "coffee_brew_detector"

CONF_POWER_ENTITY = "power_entity"
CONF_PLUG_HOST = "plug_host"
CONF_POLL_SECONDS = "poll_seconds"

DEFAULT_NAME = "Coffee maker"
DEFAULT_POLL_SECONDS = 0.5

STORAGE_VERSION = 1
WAVE_LOG_SIZE = 1000

SERVICE_DELETE_PROFILE = "delete_profile"
ATTR_PROFILE = "profile"
ATTR_DRINK = "drink"
ATTR_CONFIG_ENTRY = "config_entry_id"
SERVICE_RECORD_PROFILE = "record_profile"
SERVICE_CANCEL_RECORD_PROFILE = "cancel_record_profile"
SERVICE_START_DETECTION = "start_detection"
SERVICE_STOP_DETECTION = "stop_detection"
SERVICE_SET_COUNT = "set_count"
ATTR_COUNT = "count"
ATTR_KEEP_COUNTER = "keep_counter"
ATTR_COUNTER = "counter"
SERVICE_MARK_DONE = "mark_done"
ATTR_TASK = "task"
ATTR_DATE = "date"
SERVICE_EXPORT_PROFILE = "export_profile"
SERVICE_IMPORT_PROFILE = "import_profile"
ATTR_TIMEOUT = "timeout"
ATTR_SETTLE_TIME = "settle_time"
ATTR_MIN_POWER = "min_power"
ATTR_PROFILE_DATA = "profile_data"
ATTR_REPLACE = "replace"
ATTR_BREWING = "brewing"
ATTR_COUNTERS = "counters"
SERVICE_UPDATE_PROFILE = "update_profile"
