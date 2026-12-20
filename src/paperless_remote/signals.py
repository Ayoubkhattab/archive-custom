import shutil


def get_parser(*args, **kwargs):
    from paperless_remote.parsers import RemoteDocumentParser

    return RemoteDocumentParser(*args, **kwargs)


def get_supported_mime_types():
    from paperless_remote.parsers import RemoteDocumentParser

    # Asked for on every file type check: a parser left behind would leave its
    # temporary directory in SCRATCH_DIR each time.
    parser = RemoteDocumentParser(None)
    try:
        return parser.supported_mime_types()
    finally:
        # Not cleanup(): that writes a log line each time.
        shutil.rmtree(parser.tempdir, ignore_errors=True)


def remote_consumer_declaration(sender, **kwargs):
    return {
        "parser": get_parser,
        "weight": 5,
        "mime_types": get_supported_mime_types(),
    }
