import fcntl
import subprocess
import tempfile
from pathlib import Path

from loguru import logger
from testcontainers.core.image import DockerImage


def build_image_once(
    path: str,
    tag: str,
    buildargs: dict[str, str] | None = None,
    platform: str | None = None,
) -> str:
    lock_path: Path = (
        Path(tempfile.gettempdir()) / f"armada-build-{tag.replace('/', '_')}.lock"
    )

    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            logger.debug(f"Building image {tag} from {path}")
            if platform is not None:
                # The SDK's legacy builder can reuse a cached native base image
                # on Apple Silicon even when a different platform is requested.
                command = [
                    "docker",
                    "build",
                    "--load",
                    "--platform",
                    platform,
                    "-t",
                    tag,
                ]
                for key, value in (buildargs or {}).items():
                    command.extend(["--build-arg", f"{key}={value}"])
                subprocess.run([*command, path], check=True)
                return tag
            return str(DockerImage(path=path, tag=tag, buildargs=buildargs).build())
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
