"""Copy a Markdown export from the current OpenSandbox to the CLI host."""

import asyncio
import base64
import binascii
import logging
import ntpath
import re
import shlex
from pathlib import Path
from uuid import uuid4

from langchain_core.tools import tool

from rag_service.agent.sandbox.workspace import EXPORTS

logger = logging.getLogger(__name__)
_MAX_BYTES = 128 * 1024
_FILENAME = re.compile(r"[\w][\w .()\-]{0,110}\.md", re.IGNORECASE)

# Open the directory components and file without following links. Read from
# that same descriptor, so validation and download refer to the same file.
_READ_EXPORT = """\
import base64
import os
import stat
import sys

directory, name, limit = sys.argv[1:]
flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
parent = os.open('/', flags)
for component in directory.strip('/').split('/'):
    child = os.open(component, flags, dir_fd=parent)
    os.close(parent)
    parent = child
fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
with os.fdopen(fd, 'rb') as file:
    info = os.fstat(file.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > int(limit):
        sys.exit(1)
    data = file.read(int(limit) + 1)
if len(data) > int(limit):
    sys.exit(1)
print(base64.b64encode(data).decode('ascii'))
"""


def create_download_markdown_tool(proxy, destination: Path):
    """Bind a download tool to one session's proxy and a trusted local directory."""

    @tool
    async def download_markdown(filename: str) -> dict:
        """下载用户要求导出的 Markdown。传 exports 目录下的单个 .md 文件名。"""
        if not _FILENAME.fullmatch(filename) or ntpath.isreserved(filename):
            return {"ok": False, "error": "请提供单个有效的 .md 文件名。"}

        command = shlex.join(
            ["python3", "-I", "-c", _READ_EXPORT, str(EXPORTS), filename, str(_MAX_BYTES)]
        )
        try:
            response = await proxy.aexecute(command, timeout=10)
            if response.exit_code != 0:
                return {"ok": False, "error": "文件不存在、不是普通导出文件或超过 128 KiB。"}
            data = base64.b64decode(response.output.strip(), validate=True)
            body = data.decode("utf-8")
            if len(data) > _MAX_BYTES or any(ord(char) < 32 and char not in "\t\n\r" for char in body):
                return {"ok": False, "error": "文件须为不超过 128 KiB 的 UTF-8 Markdown。"}
            artifact_id = uuid4().hex
            target = destination / artifact_id / filename
            await asyncio.to_thread(_save_file, target, data)
        except (UnicodeError, binascii.Error):
            return {"ok": False, "error": "文件内容无法按 UTF-8 Markdown 读取。"}
        except Exception as exc:
            logger.warning("sandbox markdown download failed error_type=%s", type(exc).__name__)
            return {"ok": False, "error": "无法下载 Markdown，请检查沙箱和本机输出目录。"}

        logger.info("sandbox markdown downloaded artifact_id=%s bytes=%d", artifact_id, len(data))
        return {"ok": True, "artifact_id": artifact_id, "filename": filename, "path": str(target.absolute())}

    return download_markdown


def _save_file(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=False)
    temporary = target.parent / ".download"
    try:
        temporary.write_bytes(data)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
