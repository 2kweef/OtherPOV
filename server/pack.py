"""Pack what the server needs into dist/, next to the installer."""
import io
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
dist = root / "dist"
dist.mkdir(exist_ok=True)
with tarfile.open(dist / "OtherPOV-Server.tar.gz", "w:gz") as tar:
    for item in ("clipsvalorant", "otherpov", "licenses", "LICENSE", "server/requirements.txt",
                 "server/otherpov-https", "server/otherpov-password", "server/otherpov-update"):
        for file in ([root / item] if (root / item).is_file() else sorted((root / item).rglob("*"))):
            if file.is_file() and "__pycache__" not in file.parts:
                info = tar.gettarinfo(file, file.relative_to(root).as_posix())
                info.mode, info.uid, info.gid, info.uname, info.gname = 0o644, 0, 0, "", ""
                data = file.read_bytes()
                if file.parent.name == "server":        # Windows line endings would stop these running
                    data = data.replace(b"\r\n", b"\n")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
script = (root / "server" / "install-server.sh").read_bytes().replace(b"\r\n", b"\n")
(dist / "install-server.sh").write_bytes(script)
print("Packed OtherPOV-Server.tar.gz and install-server.sh")
