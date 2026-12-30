"""Application identity; preserve its original storage and login namespace."""
import os
from pathlib import Path

from version import __version__

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PROJECT_AUTHOR = "Xirti"
COPYRIGHT_NAME = "Aperia"
PROJECT_REPOSITORY = "Xirti/Pixiv-Bulk-Image-Downloader"
PROJECT_URL = "https://github.com/" + PROJECT_REPOSITORY
RELEASE_TAG = f"v{__version__}"
DATA_FOLDER = "MOKU"
CREDENTIAL_TARGET = "MOKU.Pixiv.PHPSESSID"
MUTEX_NAME = r"Local\MOKU.PixivTagGallery.Backend.v1"


def library_directory() -> Path:
    """The selected library may differ from the Windows account's shared login store."""
    override = os.getenv("MOKU_LIBRARY_DIR")
    return Path(override) if override else Path(os.environ["LOCALAPPDATA"]) / DATA_FOLDER / "library"
