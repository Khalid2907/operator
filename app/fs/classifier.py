"""Deterministic file categorisation (no LLM needed for extensions)."""

from __future__ import annotations

from pathlib import Path

# category path (relative, may be nested) -> extensions (lowercase, without dot)
CATEGORY_EXTENSIONS: dict[str, frozenset[str]] = {
    "Documents/PDF": frozenset({"pdf"}),
    "Documents/Word": frozenset({"doc", "docx", "odt", "rtf", "pages"}),
    "Documents/Spreadsheets": frozenset({"xls", "xlsx", "xlsm", "csv", "tsv", "ods", "numbers"}),
    "Documents/Presentations": frozenset({"ppt", "pptx", "odp", "key"}),
    "Documents/Text": frozenset({"txt", "md", "markdown", "log", "tex", "epub"}),
    "Images": frozenset(
        {"jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "bmp", "tif", "tiff", "svg", "ico", "raw", "cr2", "nef", "psd", "ai"}
    ),
    "Videos": frozenset({"mp4", "mov", "m4v", "avi", "mkv", "webm", "wmv", "flv", "mpg", "mpeg"}),
    "Audio": frozenset({"mp3", "m4a", "wav", "aac", "flac", "ogg", "aiff", "opus"}),
    "Archives": frozenset({"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst"}),
    "Installers": frozenset({"dmg", "pkg", "mpkg", "app", "exe", "msi", "deb", "rpm", "apk", "ipa", "iso"}),
    "Code": frozenset(
        {"py", "js", "ts", "tsx", "jsx", "html", "htm", "css", "scss", "json", "yaml", "yml", "xml", "sh",
         "c", "cpp", "h", "hpp", "java", "kt", "swift", "go", "rs", "rb", "php", "sql", "ipynb", "toml"}
    ),
    "Fonts": frozenset({"ttf", "otf", "woff", "woff2"}),
}
OTHER_CATEGORY = "Other"

# Files that are still being written by a browser/downloader.
PARTIAL_DOWNLOAD_SUFFIXES: frozenset[str] = frozenset(
    {"crdownload", "part", "partial", "download", "opdownload", "tmp", "!ut"}
)

_EXT_TO_CATEGORY: dict[str, str] = {
    ext: cat for cat, exts in CATEGORY_EXTENSIONS.items() for ext in exts
}
_MULTI_SUFFIX = {("tar", "gz"), ("tar", "bz2"), ("tar", "xz"), ("tar", "zst")}

ALL_CATEGORY_TOPS: frozenset[str] = frozenset(
    {c.split("/")[0] for c in CATEGORY_EXTENSIONS} | {OTHER_CATEGORY}
)


def file_extension(path: Path) -> str:
    suffixes = [s.lstrip(".").lower() for s in path.suffixes]
    if len(suffixes) >= 2 and tuple(suffixes[-2:]) in _MULTI_SUFFIX:
        return f"{suffixes[-2]}.{suffixes[-1]}"
    return suffixes[-1] if suffixes else ""


def is_partial_download(path: Path) -> bool:
    return path.suffix.lstrip(".").lower() in PARTIAL_DOWNLOAD_SUFFIXES


def categorize(path: Path) -> str:
    ext = file_extension(path)
    if "." in ext:  # tar.gz etc.
        return "Archives"
    return _EXT_TO_CATEGORY.get(ext, OTHER_CATEGORY)
