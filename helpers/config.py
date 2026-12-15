"""Module for general configurations of the process"""

MAX_RETRY = 10

# ----------------------
# Queue population settings
# ----------------------
MAX_CONCURRENCY = 100  # tune based on backend capacity
MAX_RETRIES = 3  # transient failure retries per item
RETRY_BASE_DELAY = 0.5  # seconds (exponential backoff)

# ----------------------
# Solteq Tand application settings
# ----------------------
APP_PATH = "C:\\Program Files (x86)\\TM Care\\TM Tand\\TMTand.exe"
MONTH_START = 1
MONTH_MID = 15
MONTH_END = 31
TMP_PATH = R"C:\tmp\IkkeMeddelteAftaler"

# ----------------------
# Aftalebog date settings
# ----------------------
DATE_SET_TIMEOUT = 300  # seconds to wait for a typed date to show in the date picker
DATE_READ_DELAY = 2.0  # seconds between reads of the date picker
DATE_SETTLE_READS = 3  # identical reads before the date pickers count as settled
MAX_DATE_WINDOW_DAYS = 31  # largest period the aftalebog may show while dates are typed
MAX_DATE_EDITS = 12  # field entries allowed before setting the dates fails
QUEUE_ATTEMPTS = 2  # attempts to retrieve appointments when populating the queue
PATIENT_CLOSE_TIMEOUT = 30  # seconds to wait for a patient window to close

# ----------------------
# UI diagnostics (screenshot + UI Automation tree on UI errors)
# ----------------------
DIAGNOSTICS_PATH = R"C:\tmp\IkkeMeddelteAftaler_diagnostics"
DIAGNOSTICS_MAX_AGE_DAYS = 14
DIAGNOSTICS_MAX_DEPTH = 6
DIAGNOSTICS_MAX_NODES = 1500
DIAGNOSTICS_TIMEOUT = 30  # seconds before the UI tree dump is abandoned
