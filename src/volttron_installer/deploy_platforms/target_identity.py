"""Runs on the target using its platform Python, not the installer environment."""

import json
import os
import stat
import sys
import tempfile
from pathlib import Path


def provision(home: Path) -> str:
    import zmq
    from volttron.auth.zap.credentials_creator import VolttronCredentialsCreator, decode_key

    directory = home / "credentials_store"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "platform.json"

    def read_existing() -> str:
        # Open without following symlinks or blocking on a special file.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Expected a regular key file")
            data = json.load(stream)
        public = decode_key(data["publickey"])
        secret = decode_key(data["secretkey"])
        if data["identity"] != "platform" or zmq.curve_public(secret) != public:
            raise ValueError("Invalid platform credential")
        return data["publickey"]

    try:
        return read_existing()
    except FileNotFoundError:
        pass

    credential = VolttronCredentialsCreator().create(identity="platform")
    # Link a fully written private file into place; unlike rename, link never
    # replaces a key installed by another process in the meantime.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory) as staged:
        staged.write(credential.to_json())
        staged.flush()
        try:
            os.link(staged.name, path)
        except FileExistsError:
            pass
    return read_existing()


if __name__ == "__main__":
    try:
        print(provision(Path(sys.argv[1]).expanduser()))
    except Exception:
        # Never print tracebacks or exception payloads from credential processing.
        sys.exit("Could not prepare the platform credential; check the existing key file and target packages.")
