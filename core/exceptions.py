"""Custom typed exceptions for Student Document Downloader."""


class DownloaderError(Exception):
    """Base exception for application-specific errors."""


class DatasetConfigError(DownloaderError):
    """Raised when academic dataset files are missing, malformed, or inconsistent."""


class UnauthorizedHostError(DownloaderError):
    """Raised when a configured endpoint host is not permitted by ALLOWED_HOSTS."""


class EmptyResponseError(DownloaderError):
    """Raised for non-retryable empty, soft-404, or placeholder HTTP responses."""


class ImageValidationError(DownloaderError):
    """Raised when a downloaded binary payload is corrupted or not a supported image."""


class TransientDownloadError(DownloaderError):
    """Raised for retryable network, timeout, or 429/5xx server errors."""
