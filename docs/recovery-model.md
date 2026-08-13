# Recovery model

Android Recovery uses logical evidence that remains readable to the Android `shell` account.

## Trash acquisition

The scanner merges two sources:

1. MediaStore rows reported as trashed.
2. Files located inside recognized Trash or Recycle Bin containers on shared storage.

Candidates sharing the same canonical path are merged. Files are streamed to the host. MediaStore content reads are used when a provider row exists but direct path access fails. Vendor databases and marker files are stored under `trash/artifacts` instead of the user payload directory.

## Deleted-preview recovery

The tool builds a current MediaStore index, then inspects readable cache files. Gallery BlobCache records must pass header, stored-offset, length, Adler-32, and encoded-image validation. A record is selected when its source path no longer exists or its MediaStore ID is absent. Current references are retained in metadata but are not exported as deleted candidates.

Classic thumbnails are correlated by numeric filename. Legacy thumbdata images are correlated by their calculated slot. Results with weaker correlation receive lower confidence.

## Boundaries

Logical cache recovery does not read deleted filesystem blocks. It cannot reverse encryption key destruction, TRIM, F2FS garbage collection, or vendor access controls. A successful result proves that a readable preview remained in an active file; it does not prove that the original full-resolution bytes were recovered.
