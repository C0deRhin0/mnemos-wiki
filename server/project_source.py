"""Validate project source references and render their reviewed Wiki links."""

import hashlib
import re
import stat
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit
from zipfile import BadZipFile, ZipFile

from attachments import open_stream

SOURCE_LIMIT = 32 * 1024 * 1024
EXPANDED_LIMIT = 128 * 1024 * 1024
EXCLUDED = {
    ".git",
    ".venv",
    ".audit-venv",
    ".bootstrap",
    "__pycache__",
    "node_modules",
    "logs",
    "certs",
    ".ssh",
    ".aws",
    ".codex",
    ".ds_store",
    "credentials.json",
    "secrets.json",
}
PRIVATE_SUFFIXES = (".pfx", ".p12", ".pem", ".key", ".kdbx", ".log")
NESTED_ARCHIVES = (".zip", ".tar", ".tgz", ".gz", ".7z", ".rar")


def relative_path(value):
    if (
        not isinstance(value, str)
        or len(value) > 250
        or not re.fullmatch(r"[\w./ -]+", value)
        or value.startswith("/")
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise ValueError("Use a clean relative docs_path.")
    return value


def https_url(value):
    if not isinstance(value, str) or len(value) > 500 or re.search(r"[\s<>();\[\]]", value):
        raise ValueError("Use an HTTPS source URL.")
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Use a plain HTTPS source URL without embedded credentials, query or fragment."
        )
    return value


def archive_reference(editor, ref):
    ident = ref["file_id"]
    expected = ref["sha256"]
    docs = relative_path(ref["docs_path"])
    if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{32}", ident):
        raise ValueError(
            "project_source.file_id must be the 32-character ID from a Mnemos Wiki Files receipt. Upload with prepare_wiki_file_upload or Library Files."
        )
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError(
            "project_source.sha256 must be the lowercase 64-character SHA-256 from the Wiki Files receipt."
        )
    try:
        meta, stream = open_stream(editor.attachments, ident)
    except FileNotFoundError as error:
        raise ValueError(
            "project_source.file_id was not found in Mnemos Wiki Files. Upload with prepare_wiki_file_upload or Library Files, and use its receipt."
        ) from error
    with stream:
        if not meta["name"].lower().endswith(".zip") or meta["size"] > SOURCE_LIMIT:
            raise ValueError("Use a source ZIP no larger than 32 MiB.")
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        if checksum.hexdigest() != expected:
            raise ValueError("The ZIP checksum differs from the reviewed source.")
        stream.seek(0)
        try:
            with ZipFile(stream) as archive:
                members = archive.infolist()
                if (
                    len(members) > 4000
                    or sum(m.file_size for m in members) > EXPANDED_LIMIT
                    or any(m.file_size > 16 * 1024 * 1024 for m in members)
                ):
                    raise ValueError("Source ZIP exceeds file count or expanded size limits.")
                files = set()
                from build_export import SECRET

                for member in members:
                    name = relative_path(member.filename.rstrip("/"))
                    parts = PurePosixPath(name.casefold()).parts
                    mode = stat.S_IFMT(member.external_attr >> 16)
                    if (
                        mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or member.flag_bits & 1
                        or any(
                            part in EXCLUDED
                            or part.startswith(".env")
                            and not part.endswith((".example", ".sample"))
                            for part in parts
                        )
                        or name.lower().endswith(PRIVATE_SUFFIXES + NESTED_ARCHIVES)
                    ):
                        raise ValueError(
                            "Source ZIP contains an excluded path, link, or encrypted entry."
                        )
                    if member.is_dir():
                        continue
                    if name in files:
                        raise ValueError("Source ZIP contains duplicate paths.")
                    files.add(name)
                    content = archive.read(member)
                    if SECRET.search(content.decode("utf-8", errors="ignore")):
                        raise ValueError("A source ZIP entry contains credential-like text.")
        except (BadZipFile, NotImplementedError, RuntimeError) as error:
            raise ValueError("Upload a readable source ZIP.") from error
    if not any(name == docs or name.startswith(docs + "/") for name in files):
        raise ValueError("The associated docs_path is missing from the ZIP.")
    if "SOURCE_MANIFEST.md" not in files:
        raise ValueError("Include SOURCE_MANIFEST.md at the root of the ZIP.")
    if not any(
        name not in (docs, "SOURCE_MANIFEST.md") and not name.startswith(docs + "/")
        for name in files
    ):
        raise ValueError(
            "The source ZIP must include implementation files as well as documentation."
        )
    return {**ref, "name": meta["name"], "size": meta["size"], "file_count": len(files)}


def review_source(editor, ref):
    if not isinstance(ref, dict):
        raise ValueError("Supply project_source for the blueprint.")
    kind = ref.get("kind")
    if kind == "archive" and set(ref) == {"kind", "file_id", "sha256", "docs_path"}:
        return archive_reference(editor, ref)
    if kind == "repository" and set(ref) == {"kind", "url", "commit", "docs_path"}:
        https_url(ref["url"])
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(ref["commit"])):
            raise ValueError("Pin the repository to its full commit ID.")
        relative_path(ref["docs_path"])
        return ref
    if kind == "managed_service" and set(ref) == {"kind", "url"}:
        https_url(ref["url"])
        return ref
    raise ValueError(
        "Choose a pinned repository, a verified source ZIP, or documentation for a managed service without project-owned code."
    )


def source_markdown(ref):
    kind = ref["kind"]
    if kind == "archive":
        url = "/wiki-editor/api/files/" + ref["file_id"]
        name = ref["name"].translate(
            str.maketrans({"[": "(", "]": ")", "`": "'", "<": "(", ">": ")"})
        )
        return (
            f"- [Download source and documentation ZIP]({url}) · {name}\n"
            f"- SHA-256 `{ref['sha256']}`\n- Documentation within the ZIP `{ref['docs_path']}`\n"
        )
    url = quote(ref["url"], safe=":/@%._-~!$&'*+,=")
    if kind == "repository":
        repository = urlsplit(ref["url"])
        if repository.hostname == "github.com" and len(repository.path.strip("/").split("/")) == 2:
            revision = url.rstrip("/").removesuffix(".git") + "/tree/" + ref["commit"]
            return (
                f"- [Source repository]({url}) · [Commit `{ref['commit']}`]({revision})\n"
                f"- [Associated documentation]({revision}/{quote(ref['docs_path'])})\n"
            )
        return (
            f"- [Source repository]({url})\n- Commit `{ref['commit']}`\n"
            f"- Documentation at that revision `{ref['docs_path']}`\n"
        )
    return f"- [Managed service documentation]({url})\n"


def take_rendered_source(markdown):
    """Remove only a recognized, complete generated source section."""
    pattern = r"(?ms)^## Project source\n\n(.*?)(?=^#{1,2} |\Z)"
    shapes = (
        (
            r"- \[Download source and documentation ZIP\]\(/wiki-editor/api/files/[a-f0-9]{32}\) · [^\n]+",
            r"- SHA-256 `[a-f0-9]{64}`",
            r"- Documentation within the ZIP `[^`\n]+`",
        ),
        (
            r"- \[Source repository\]\(https://[^\s)]+\) · \[Commit `[a-f0-9]{40,64}`\]\(https://[^\s)]+\)",
            r"- \[Associated documentation\]\(https://[^\s)]+\)",
        ),
        (
            r"- \[Source repository\]\(https://[^\s)]+\)",
            r"- Commit `[a-f0-9]{40,64}`",
            r"- Documentation at that revision `[^`\n]+`",
        ),
        (r"- \[Managed service documentation\]\(https://[^\s)]+\)",),
    )
    for match in re.finditer(pattern, markdown):
        lines = match[1].strip().splitlines()
        if not any(
            len(lines) == len(shape)
            and all(re.fullmatch(rule, line) for rule, line in zip(shape, lines))
            for shape in shapes
        ):
            continue
        fence = None
        for line in markdown[: match.start()].splitlines():
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if marker and not fence:
                fence = marker[1]
            elif marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        if not fence:
            return markdown[: match.start()] + markdown[match.end() :], match[0].strip()
    return markdown, None
