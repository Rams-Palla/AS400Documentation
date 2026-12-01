"""Optional OpenSSH handoff. Staging credentials stay on the operator VM."""
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .intake import snapshot


def stage(host, user, port, remote, destination, identity, known_hosts):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise ValueError("Supply a valid SSH hostname and username.")
    if not 1 <= port <= 65535 or not re.fullmatch(r"/(?:[A-Za-z0-9_.$@# -]+/)*[A-Za-z0-9_.$@# -]+", remote):
        raise ValueError("Supply an absolute approved directory and valid SSH port.")
    if set(remote.split("/")) & {".", ".."}:
        raise ValueError("The approved directory must be an explicit remote path.")
    identity, known_hosts = identity.resolve(strict=True), known_hosts.resolve(strict=True)
    if not identity.is_file() or not known_hosts.is_file() or not known_hosts.stat().st_size:
        raise ValueError("Provide an SSH identity file and an independently verified known_hosts file.")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a fresh staging directory.")
    tool = shutil.which("sftp")
    if not tool:
        raise ValueError("OpenSSH sftp is required on the operator machine.")
    destination = destination.absolute()
    with TemporaryDirectory(dir=destination.parent, prefix=".as400-stage-") as folder:
        workspace = Path(folder)
        shutil.copyfile(known_hosts, workspace / "pinned_hosts")
        (workspace / "ssh-config").touch()
        batch = workspace / "transfer.batch"
        batch.write_text(f'get -R "{remote}" payload\n', encoding="ascii")
        args = [tool, "-F", "ssh-config", "-b", "transfer.batch", "-P", str(port), "-i", str(identity),
                "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
                "-o", "UserKnownHostsFile=pinned_hosts", "-o", "GlobalKnownHostsFile=none",
                "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15", f"{user}@{host}"]
        subprocess.run(args, cwd=workspace, timeout=240, check=True)
        folder = workspace / "payload"
        if not folder.is_dir():
            raise ValueError("The transfer did not produce a source directory.")
        snapshot(folder)
        if destination.exists() or destination.is_symlink():
            raise ValueError("The destination already exists.")
        folder.rename(destination)
    return destination

