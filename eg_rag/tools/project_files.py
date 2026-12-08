"""Text file operations confined to the folder selected for a project."""

import hashlib
import os
from pathlib import Path
from uuid import uuid4

from ..memory.conversations import session_lock


MAX_TEXT_BYTES = 1024 * 1024


class ProjectFiles:
    def __init__(self, knowledge):
        directory = knowledge.config.get("project_directory")
        if not directory:
            raise ValueError("请先选择绑定了操作文件夹的项目。")
        self.root = Path(directory).resolve()
        if not self.root.is_dir():
            raise ValueError("绑定的项目文件夹不存在，请检查路径。")
        self.lock_directory = knowledge.config_directory / "runtime" / "project_file_locks"

    def resolve(self, relative):
        if not isinstance(relative, str) or not relative.strip() or Path(relative).is_absolute():
            raise ValueError("请提供项目内的相对路径。")
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("文件路径超出绑定的项目文件夹。")
        return path

    def list(self, path="."):
        directory = self.resolve(path)
        if not directory.is_dir():
            raise ValueError("该路径不是文件夹。")
        entries = []
        children = sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
        for item in children[:200]:
            kind = "directory" if item.is_dir() else "file"
            if not item.resolve().is_relative_to(self.root):
                kind = "external_link"
            entries.append({"path": item.relative_to(self.root).as_posix(), "kind": kind})
        return {"directory": str(self.root), "entries": entries, "truncated": len(children) > 200}

    def read(self, path):
        source = self.resolve(path)
        if not source.is_file():
            raise ValueError("项目文件不存在。")
        with source.open("rb") as handle:
            data = handle.read(MAX_TEXT_BYTES + 1)
        if len(data) > MAX_TEXT_BYTES:
            raise ValueError("单个文本文件最多读取 1 MiB。")
        try:
            content = data.decode("utf-8-sig")
        except UnicodeError:
            raise ValueError("该文件不是 UTF-8 文本。") from None
        return {"path": source.relative_to(self.root).as_posix(), "content": content,
                "sha256": hashlib.sha256(data).hexdigest()}

    def write(self, path, content, expected_sha256=None):
        target = self.resolve(path)
        if target.suffix.lower() in {'.kicad_sch', '.kicad_pcb', '.kicad_pro', '.kicad_dru'}:
            raise ValueError('KiCad 工程使用专用导入与修改工具，修改后会产生带检查结果的修订。')
        if not isinstance(content, str) or (expected_sha256 is not None and not isinstance(expected_sha256, str)):
            raise ValueError("content 和 expected_sha256 需要为字符串。")
        data = content.encode("utf-8")
        if len(data) > MAX_TEXT_BYTES:
            raise ValueError("单个文本文件最多写入 1 MiB。")
        desired_hash = hashlib.sha256(data).hexdigest()
        lock_id = hashlib.sha256(str(target).encode()).hexdigest()
        with session_lock(self.lock_directory, lock_id):
            exists = target.exists()
            if exists:
                if not target.is_file():
                    raise ValueError("目标不是普通文件。")
                if target.stat().st_size > MAX_TEXT_BYTES:
                    raise ValueError("已有文件超过 1 MiB，请使用适合该文件的编辑工具。")
                current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
                if current_hash == desired_hash:
                    return {"path": target.relative_to(self.root).as_posix(), "sha256": current_hash, "status": "unchanged"}
                if current_hash != expected_sha256:
                    raise ValueError("文件已存在或已发生变化，请先读取最新内容并提供对应 SHA256。")
            elif expected_sha256 is not None:
                raise ValueError("原文件已不存在，请核对用户要求后重新创建。")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name("." + uuid4().hex + ".tmp")
            try:
                temporary.write_bytes(data)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        return {"path": target.relative_to(self.root).as_posix(), "sha256": desired_hash,
                "status": "updated" if exists else "created"}
