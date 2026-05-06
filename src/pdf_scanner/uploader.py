"""
Google Drive uploader.

Uploads PDFs to: Documents / {Year} / {Category} / {filename}.pdf
Creates intermediate folders on demand and caches their IDs in memory.

Uses the 'drive.file' OAuth scope — this app can only see/modify files
it creates itself, not your entire Drive. Tokens are auto-refreshed.
"""

import logging
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

log = logging.getLogger(__name__)

# drive.file: access only files created or opened by this app (safer than full drive)
SCOPES = ["https://www.googleapis.com/auth/drive.file"]
FOLDER_MIME = "application/vnd.google-apps.folder"


class UploaderError(Exception):
    pass


class Uploader:
    def __init__(self, cfg: dict):
        self.credentials_file = cfg["google_drive"]["credentials_file"]
        self.token_file = cfg["google_drive"]["token_file"]
        self.root_folder_name = cfg["google_drive"]["root_folder_name"]
        self._service = None
        # Cache folder name->id mappings to avoid repeated API calls
        self._folder_cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def upload(
        self, pdf_path: Path, year: str, category: str, filename: str
    ) -> dict:
        """
        Upload pdf_path to Google Drive at:
            {root_folder_name} / {year} / {category} / {filename}.pdf

        Returns:
            {"file_id": str, "web_link": str}

        Raises:
            UploaderError on auth or API failure
        """
        try:
            root_id = self._get_root_folder_id()
            year_id = self._find_or_create_folder(year, root_id)
            cat_id = self._find_or_create_folder(category, year_id)

            target_name = f"{filename}.pdf"
            media = MediaFileUpload(
                str(pdf_path),
                mimetype="application/pdf",
                resumable=True,  # handles larger files gracefully
            )
            metadata = {
                "name": target_name,
                "parents": [cat_id],
            }

            file = (
                self._get_service()
                .files()
                .create(body=metadata, media_body=media, fields="id, webViewLink")
                .execute()
            )

            log.info(
                "Uploaded '%s' -> Drive/%s/%s/%s (id=%s)",
                pdf_path.name,
                year,
                category,
                target_name,
                file["id"],
            )
            return {"file_id": file["id"], "web_link": file.get("webViewLink", "")}

        except HttpError as e:
            raise UploaderError(f"Google Drive API error: {e}") from e
        except Exception as e:
            raise UploaderError(f"Upload failed: {e}") from e

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_service(self):
        if self._service is not None:
            return self._service

        token_path = Path(self.token_file)
        if not token_path.exists():
            raise UploaderError(
                f"token.json not found at {self.token_file}. "
                "Run: uv run python scripts/auth_gdrive.py"
            )

        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

        if creds.expired and creds.refresh_token:
            log.debug("Refreshing expired Google OAuth token")
            creds.refresh(Request())
            with open(token_path, "w") as f:
                f.write(creds.to_json())

        self._service = build("drive", "v3", credentials=creds)
        return self._service

    def _find_or_create_folder(self, name: str, parent_id: str) -> str:
        """
        Find a folder by name under parent_id, creating it if absent.
        Results are cached for the lifetime of this Uploader instance.
        """
        cache_key = f"{parent_id}/{name}"
        if cache_key in self._folder_cache:
            return self._folder_cache[cache_key]

        svc = self._get_service()

        # Escape single quotes in folder name for the query
        safe_name = name.replace("'", "\\'")
        query = (
            f"name='{safe_name}' "
            f"and '{parent_id}' in parents "
            f"and mimeType='{FOLDER_MIME}' "
            f"and trashed=false"
        )
        results = (
            svc.files()
            .list(q=query, fields="files(id, name)", spaces="drive")
            .execute()
        )
        files = results.get("files", [])

        if files:
            folder_id = files[0]["id"]
            log.debug("Found existing GDrive folder '%s' (id=%s)", name, folder_id)
        else:
            metadata = {
                "name": name,
                "mimeType": FOLDER_MIME,
                "parents": [parent_id],
            }
            folder = svc.files().create(body=metadata, fields="id").execute()
            folder_id = folder["id"]
            log.info("Created GDrive folder '%s' (id=%s)", name, folder_id)

        self._folder_cache[cache_key] = folder_id
        return folder_id

    def _get_root_folder_id(self) -> str:
        """
        Find or create the top-level folder (e.g. 'Documents') in My Drive root.
        """
        cache_key = f"root/{self.root_folder_name}"
        if cache_key in self._folder_cache:
            return self._folder_cache[cache_key]

        svc = self._get_service()
        safe_name = self.root_folder_name.replace("'", "\\'")
        query = (
            f"name='{safe_name}' "
            f"and 'root' in parents "
            f"and mimeType='{FOLDER_MIME}' "
            f"and trashed=false"
        )
        results = (
            svc.files().list(q=query, fields="files(id, name)").execute()
        )
        files = results.get("files", [])

        if files:
            folder_id = files[0]["id"]
            log.debug(
                "Found existing root GDrive folder '%s' (id=%s)",
                self.root_folder_name,
                folder_id,
            )
        else:
            metadata = {
                "name": self.root_folder_name,
                "mimeType": FOLDER_MIME,
            }
            folder = svc.files().create(body=metadata, fields="id").execute()
            folder_id = folder["id"]
            log.info(
                "Created root GDrive folder '%s' (id=%s)",
                self.root_folder_name,
                folder_id,
            )

        self._folder_cache[cache_key] = folder_id
        return folder_id
