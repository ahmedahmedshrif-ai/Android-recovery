APPLICATION_NAME = "Android Recovery"
SHELL_UID = 2000
DEFAULT_CASE_PREFIX = "cases-"
DEFAULT_CASE_WIDTH = 2
DEFAULT_COMMAND_TIMEOUT = 120
DEFAULT_QUERY_TIMEOUT = 300
DEFAULT_SCAN_TIMEOUT = 1800
DEFAULT_TRANSFER_TIMEOUT = 3600
DEFAULT_MAX_CACHE_RECORD_MIB = 128
DEFAULT_MEDIA_COLUMNS = (
    "_id",
    "_data",
    "_display_name",
    "date_expires",
    "is_trashed",
    "mime_type",
    "_size",
)
DEFAULT_MEDIASTORE_URI = "content://media/external/file?includeTrashed=1"
GALLERY_INDEX_MAGIC = 0xB3273030
GALLERY_DATA_MAGIC = 0xBD248510
GALLERY_INDEX_HEADER_SIZE = 32
GALLERY_BLOB_HEADER_SIZE = 20
DEFAULT_GALLERY_CACHE_BASES = (
    "/sdcard/Android/data/com.android.gallery3d/cache/imgcache",
    "/sdcard/Android/data/com.google.android.gallery3d/cache/imgcache",
    "/sdcard/Android/data/com.sec.android.gallery3d/cache/imgcache",
    "/sdcard/Android/data/com.coloros.gallery3d/cache/imgcache",
    "/sdcard/Android/data/com.gallery20/cache/imgcache",
    "/sdcard/Android/data/com.oplus.gallery/cache/imgcache",
    "/sdcard/Android/data/com.oneplus.gallery/cache/imgcache",
)
DEFAULT_TRASH_DIRECTORY_NAMES = (
    ".Trash",
    ".trash",
    "Trash",
    ".RecycleBin",
    "RecycleBin",
    "Recycle Bin",
    ".trashBin",
    ".trashBin_File",
    ".FilesByGoogleTrash",
    ".FileManagerRecycler",
    "Recently Deleted",
    "RecentlyDeleted",
    ".RecentlyDeleted",
)
DEFAULT_THUMBDATA_SLOT_SIZE = 10000
DEFAULT_THUMBDATA_SLOT_COUNT = 5000
DEFAULT_THUMBDATA_HEADER_TOLERANCE = 64
DEFAULT_THUMBNAIL_BATCH_SIZE = 100
