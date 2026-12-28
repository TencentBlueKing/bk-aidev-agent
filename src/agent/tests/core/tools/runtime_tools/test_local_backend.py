# -*- coding: utf-8 -*-
"""
Test module for FilesystemBackend.

This module contains tests for the FilesystemBackend class which provides
direct file system read/write operations.
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from unittest.mock import patch

import pytest

from aidev_agent.core.tools.runtime_tools.local_backend import FilesystemBackend
from aidev_agent.core.tools.runtime_tools.types import EditResult, ExecuteResult, ReadResult, WriteResult
from aidev_agent.core.tools.runtime_tools.utils import LINE_NUMBER_WIDTH, format_content_with_line_numbers


class TestFilesystemBackendInitialization:
    """Test FilesystemBackend initialization."""

    def test_init_default(self):
        """Test initialization with default parameters."""
        backend = FilesystemBackend()
        assert backend.virtual_mode is False
        assert backend.max_file_size_bytes == 10 * 1024 * 1024  # 10 MB
        assert backend.cwd.exists()

    def test_init_with_root_dir(self):
        """Test initialization with custom root directory."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            assert backend.cwd == Path(tmpdir).resolve()

    def test_init_with_virtual_mode(self):
        """Test initialization with virtual mode enabled."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            assert backend.virtual_mode is True

    def test_init_with_custom_max_file_size(self):
        """Test initialization with custom max file size."""
        backend = FilesystemBackend(max_file_size_mb=5)
        assert backend.max_file_size_bytes == 5 * 1024 * 1024


class TestFilesystemBackendResolvePath:
    """Test path resolution in FilesystemBackend."""

    def test_resolve_path_absolute_non_virtual(self):
        """Test resolving absolute path in non-virtual mode."""
        backend = FilesystemBackend()
        # 使用 gettempdir() 获取系统临时目录，提高可移植性
        temp_dir = gettempdir()
        path = backend._resolve_path(temp_dir)
        assert path.exists() or path == Path(temp_dir)

    def test_resolve_path_relative_non_virtual(self):
        """Test resolving relative path in non-virtual mode."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            (Path(tmpdir) / "test_file.txt").write_text("test")
            path = backend._resolve_path("test_file.txt")
            assert path == (Path(tmpdir) / "test_file.txt").resolve()

    def test_resolve_path_virtual_mode_simple(self):
        """Test resolving simple path in virtual mode."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            path = backend._resolve_path("test.txt")
            assert path == (Path(tmpdir) / "test.txt").resolve()
            assert path.parent == backend.cwd

    def test_resolve_path_virtual_mode_with_leading_slash(self):
        """Test resolving path with leading slash in virtual mode."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            path = backend._resolve_path("/test.txt")
            assert path == (Path(tmpdir) / "test.txt").resolve()

    def test_resolve_path_virtual_mode_prevents_traversal(self):
        """Test that virtual mode prevents path traversal."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            with pytest.raises(ValueError, match="不允许路径遍历"):
                backend._resolve_path("../etc/passwd")

    def test_resolve_path_virtual_mode_prevents_escape(self):
        """Test that virtual mode prevents escaping root directory."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            with pytest.raises(ValueError, match="不允许路径遍历"):
                backend._resolve_path("../../../etc/passwd")


class TestFilesystemBackendDenyList:
    """Test sensitive-path deny list integration in FilesystemBackend."""

    def test_resolve_path_denies_ssh_dir(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / ".ssh").mkdir()
            backend = FilesystemBackend(root_dir=tmpdir)
            with pytest.raises(ValueError, match="拒绝访问敏感路径"):
                backend._resolve_path(".ssh/id_rsa")

    def test_read_denies_env_file(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / ".env").write_text("SECRET=123")
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read(".env")
            assert "拒绝访问敏感路径" in result

    def test_write_denies_pem_file(self):
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.write("server.pem", "key")
            assert isinstance(result, WriteResult)
            assert "拒绝访问敏感路径" in result.error

    def test_edit_denies_aws_credentials(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / ".aws").mkdir()
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.edit(".aws/credentials", "old", "new")
            assert isinstance(result, EditResult)
            assert "拒绝访问敏感路径" in result.error

    def test_deny_list_always_enforced(self):
        """拒绝清单无条件生效：配置字段已删除，环境变量不再能关闭它。"""
        from aidev_agent.pydantic_models import SecuritySettings

        assert "file_deny_list" not in SecuritySettings.model_fields
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / ".env").write_text("SECRET=123")
            backend = FilesystemBackend(root_dir=tmpdir)
            with patch.dict(os.environ, {"AIDEV_FILE_DENY_LIST": "false"}):
                result = backend.read(".env")
        assert "拒绝访问敏感路径" in result


class TestFilesystemBackendLsInfo:
    """Test ls_info method."""

    def test_ls_info_non_existent_directory(self):
        """Test ls_info on non-existent directory."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.ls_info("/nonexistent")
            assert result == []

    def test_ls_info_empty_directory(self):
        """Test ls_info on empty directory."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            # 空目录应该返回空列表
            result = backend.ls_info(".")
            assert len(result) == 0

    def test_ls_info_with_files(self):
        """Test ls_info with files and directories."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "file1.txt").write_text("content1")
            (tmppath / "file2.py").write_text("content2")
            (tmppath / "subdir").mkdir()
            (tmppath / "subdir" / "nested.txt").write_text("nested")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.ls_info(".")

            paths = [r["path"] for r in results]
            assert len(results) == 3
            assert any("file1.txt" in p for p in paths)
            assert any("file2.py" in p for p in paths)
            assert any("subdir" in p for p in paths)

    def test_ls_info_shows_sensitive_names_and_links_without_granting_access(self, tmp_path):
        (tmp_path / ".env").write_text("example")
        (tmp_path / ".ssh").mkdir()
        (tmp_path / ".ssh" / "config").write_text("example")
        (tmp_path / "alias").symlink_to(tmp_path / ".env")
        backend = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)

        assert {entry["path"] for entry in backend.ls_info("/")} == {"/.env", "/.ssh/", "/alias"}
        assert backend.ls_info("/.ssh") == []
        for path in ("/.env", "/alias"):
            assert "拒绝访问敏感路径" in backend.read(path)

    def test_ls_info_virtual_mode(self):
        """Test ls_info in virtual mode returns virtual paths."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "test.txt").write_text("content")

            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            results = backend.ls_info("/")

            assert len(results) == 1
            assert results[0]["path"] == "/test.txt"


class TestFilesystemBackendRead:
    """Test read method.

    read 的契约（见 ``types.ReadResult``）：成功时返回**原始行数据**
    （``lines`` + 原文件 1-based ``start_line``），**不带任何行号 / 展示修饰**；
    缺文件、偏移越界、空文件仍是 ``str`` 返回型诊断。
    """

    @staticmethod
    def _render(result: ReadResult) -> str:
        """模拟 provider 的展示步骤：先脱敏（此处无）再加行号。"""
        return format_content_with_line_numbers(result.lines, start_line=result.start_line)

    def test_read_non_existent_file(self):
        """Test reading non-existent file."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read("/nonexistent.txt")
            assert isinstance(result, str)
            assert "not found" in result.lower()

    def test_read_file_success_returns_raw_lines(self):
        """成功读取返回 ReadResult：lines 是原文，不含行号。"""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("line1\nline2\nline3")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read("test.txt")

            assert isinstance(result, ReadResult)
            assert result.lines == ["line1", "line2", "line3"]
            assert result.start_line == 1
            # 后端不得越权添加行号
            assert "\t" not in "".join(result.lines)
            assert self._render(result) == "     1\tline1\n     2\tline2\n     3\tline3"

    def test_read_with_offset(self):
        """offset 为非零时，start_line 是原文件中的真实行号。"""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("line1\nline2\nline3\nline4")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read("test.txt", offset=2, limit=2)

            assert isinstance(result, ReadResult)
            assert result.lines == ["line3", "line4"]
            assert result.start_line == 3
            assert "line1" not in "".join(result.lines)

    def test_read_with_limit(self):
        """limit 只截取前 N 行。"""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("line1\nline2\nline3\nline4\nline5")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read("test.txt", limit=3)

            assert isinstance(result, ReadResult)
            assert result.lines == ["line1", "line2", "line3"]
            assert result.start_line == 1

    def test_read_empty_file(self):
        """Test reading empty file."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "empty.txt"
            test_file.write_text("")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read("empty.txt")

            assert isinstance(result, str)
            assert "文件存在但内容为空" in result

    def test_read_offset_exceeds_is_diagnostic_string(self):
        """偏移越界是返回型诊断（str），不抛异常。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "f.txt").write_text("only\n")
            backend = FilesystemBackend(root_dir=tmpdir)

            result = backend.read("f.txt", offset=99)

            assert isinstance(result, str)
            assert "exceeds file length" in result

    def test_read_denied_path_returns_diagnostic_string(self):
        """敏感路径拒绝是返回型诊断（str），不抛异常。"""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.read(".env")
            assert isinstance(result, str)
            assert "拒绝访问敏感路径" in result

    def test_read_decode_error_returns_message(self):
        """(OSError, UnicodeDecodeError) 分支仍是返回型诊断，不抛异常。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "bin.txt").write_bytes(b"\xff\xfe\x00bad")
            backend = FilesystemBackend(root_dir=tmpdir)

            result = backend.read("bin.txt")

            assert isinstance(result, str)
            assert result.startswith("Error reading")

    def test_read_has_no_transform_parameter(self):
        """第一版的 transform 回调参数已移除，且不保留兼容路径。"""
        import inspect

        params = inspect.signature(FilesystemBackend.read).parameters
        assert "transform" not in params

    def test_read_round_trips_through_split_newline(self):
        """``"\\n".join(lines)`` 必须能无损还原片段（含末尾空行）。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "f.txt").write_text("x\n\n", encoding="utf-8")
            backend = FilesystemBackend(root_dir=tmpdir)

            result = backend.read("f.txt")

            assert isinstance(result, ReadResult)
            # splitlines("x\n\n") == ["x"]（丢尾空行）；split("\n") == ["x", "", ""]（正确，
            # 2 个 LF ⇒ 3 个元素 ⇒ 文件共 3 行，最后一行是空行）
            assert result.lines == ["x", "", ""]
            assert "\n".join(result.lines) == "x\n\n"
            assert self._render(result) == (
                f"{1:>{LINE_NUMBER_WIDTH}}\tx\n{2:>{LINE_NUMBER_WIDTH}}\t\n{3:>{LINE_NUMBER_WIDTH}}\t"
            )

    def test_read_segment_is_single_empty_line(self):
        """片段为单个空串时，lines == [""]，行号仍按 start_line 输出。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "f.txt").write_text("a\n\nb", encoding="utf-8")
            backend = FilesystemBackend(root_dir=tmpdir)

            result = backend.read("f.txt", offset=1, limit=1)

            assert isinstance(result, ReadResult)
            assert result.lines == [""]
            assert result.start_line == 2
            assert self._render(result) == f"{2:>{LINE_NUMBER_WIDTH}}\t"

    def test_read_round_trip_non_zero_offset(self):
        """非零 offset 下往返同样无损。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "f.txt").write_text("1\n2\n3\n", encoding="utf-8")
            backend = FilesystemBackend(root_dir=tmpdir)

            result = backend.read("f.txt", offset=2)

            assert isinstance(result, ReadResult)
            # "1\n2\n3\n".split("\n") == ["1","2","3",""] ⇒ 从 idx=2 起是 ["3", ""]
            assert result.lines == ["3", ""]
            assert result.start_line == 3
            assert "\n".join(result.lines).split("\n") == result.lines


class TestFilesystemBackendWrite:
    """Test write method."""

    def test_write_new_file(self):
        """Test writing to a new file."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.write("new_file.txt", "test content")

            assert isinstance(result, WriteResult)
            assert result.error is None
            assert result.path == "new_file.txt"
            assert (Path(tmpdir) / "new_file.txt").read_text() == "test content"

    def test_write_existing_file_fails(self):
        """Test that writing to existing file fails."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "existing.txt").write_text("old content")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.write("existing.txt", "new content")

            assert isinstance(result, WriteResult)
            assert result.error is not None
            assert "already exists" in result.error

    def test_write_creates_parent_directories(self):
        """Test that write creates parent directories."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.write("subdir/nested/file.txt", "content")

            assert result.error is None
            assert (Path(tmpdir) / "subdir" / "nested" / "file.txt").exists()

    def test_write_virtual_mode_path_traversal(self):
        """Test that write in virtual mode prevents path traversal."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            result = backend.write("../escape.txt", "content")

            assert result.error is not None


class TestFilesystemBackendEdit:
    """Test edit method."""

    def test_edit_non_existent_file(self):
        """Test editing non-existent file."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.edit("nonexistent.txt", "old", "new")

            assert isinstance(result, EditResult)
            assert result.error is not None
            assert "not found" in result.error.lower()

    def test_edit_single_occurrence(self):
        """Test editing single occurrence."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("hello world\nhello python")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.edit("test.txt", "world", "universe")

            assert isinstance(result, EditResult)
            assert result.error is None
            assert result.occurrences == 1
            assert test_file.read_text() == "hello universe\nhello python"

    def test_edit_replace_all(self):
        """Test editing with replace_all=True."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("hello world\nhello python\nhello there")

            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.edit("test.txt", "hello", "hi", replace_all=True)

            assert isinstance(result, EditResult)
            assert result.error is None
            assert result.occurrences == 3
            assert test_file.read_text() == "hi world\nhi python\nhi there"

    def test_edit_multiple_occurrences_without_replace_all(self):
        """Test that editing multiple occurrences without replace_all raises ValueError."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            test_file = tmppath / "test.txt"
            test_file.write_text("hello world\nhello python")

            backend = FilesystemBackend(root_dir=tmpdir)
            with pytest.raises(ValueError, match="匹配"):
                backend.edit("test.txt", "hello", "hi", replace_all=False)


class TestFilesystemBackendGrep:
    """Test grep methods."""

    def test_grep_raw_simple_pattern(self):
        """Test grep with simple pattern."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "file1.txt").write_text("hello world\nhello python")
            (tmppath / "file2.txt").write_text("goodbye world")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.grep_raw("hello")

            assert len(results) > 0
            assert any(r["text"] == "hello world" for r in results)
            assert any(r["text"] == "hello python" for r in results)

    def test_grep_raw_invalid_regex(self):
        """Test grep with invalid regex pattern."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.grep_raw("[invalid(regex")

            assert isinstance(result, str)
            assert "Invalid regex" in result

    def test_grep_raw_with_glob(self):
        """Test grep with glob filter."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "test.py").write_text("import os")
            (tmppath / "test.txt").write_text("import os")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.grep_raw("import", glob="*.py")

            assert len(results) == 1
            assert ".py" in results[0]["path"]


class TestFilesystemBackendGlob:
    """Test glob_info method."""

    def test_glob_info_simple_pattern(self):
        """Test glob with simple pattern."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "file1.txt").write_text("content1")
            (tmppath / "file2.txt").write_text("content2")
            (tmppath / "script.py").write_text("content3")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.glob_info("*.txt")

            assert len(results) == 2
            assert all(".txt" in r["path"] for r in results)

    def test_glob_info_recursive_pattern(self):
        """Test glob with recursive pattern."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "file1.txt").write_text("content1")
            (tmppath / "subdir").mkdir()
            (tmppath / "subdir" / "file2.txt").write_text("content2")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.glob_info("**/*.txt")

            assert len(results) == 2

    def test_glob_info_virtual_mode(self):
        """Test glob in virtual mode returns virtual paths."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "test.txt").write_text("content")

            backend = FilesystemBackend(root_dir=tmpdir, virtual_mode=True)
            results = backend.glob_info("*.txt")

            assert len(results) == 1
            assert results[0]["path"] == "/test.txt"


class TestFilesystemBackendUploadDownload:
    """Test upload_files and download_files methods."""

    def test_upload_files_single(self):
        """Test uploading a single file."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            files = [("test.txt", b"test content")]

            results = backend.upload_files(files)

            assert len(results) == 1
            assert results[0]["path"] == "test.txt"
            assert results[0]["error"] is None
            assert (Path(tmpdir) / "test.txt").read_bytes() == b"test content"

    def test_upload_files_multiple(self):
        """Test uploading multiple files."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            files = [
                ("file1.txt", b"content1"),
                ("file2.txt", b"content2"),
                ("subdir/file3.txt", b"content3"),
            ]

            results = backend.upload_files(files)

            assert len(results) == 3
            assert all(r["error"] is None for r in results)

    def test_download_files_single(self):
        """Test downloading a single file."""
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir)
            (tmppath / "test.txt").write_bytes(b"test content")

            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.download_files(["test.txt"])

            assert len(results) == 1
            assert results[0]["path"] == "test.txt"
            assert results[0]["error"] is None
            assert results[0]["content"] == b"test content"

    def test_download_files_non_existent(self):
        """Test downloading non-existent file."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            results = backend.download_files(["nonexistent.txt"])

            assert len(results) == 1
            assert results[0]["error"] == "file_not_found"

    @pytest.mark.parametrize("extra", [{}, {"state": None}, {"state": {"runtime_paas_sbx_pv": []}}])
    def test_upload_files_accepts_state_kwarg(self, extra):
        """upload_files 接受 state 关键字（与 PaasSandboxBackend 签名对齐），行为不变。"""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)

            results = backend.upload_files([("test.txt", b"test content")], **extra)

            assert results[0]["error"] is None
            assert (Path(tmpdir) / "test.txt").read_bytes() == b"test content"

    @pytest.mark.parametrize("extra", [{}, {"state": None}, {"state": {"runtime_paas_sbx_pv": []}}])
    def test_download_files_accepts_state_kwarg(self, extra):
        """download_files 接受 state 关键字（与 PaasSandboxBackend 签名对齐），行为不变。"""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "test.txt").write_bytes(b"test content")
            backend = FilesystemBackend(root_dir=tmpdir)

            results = backend.download_files(["test.txt"], **extra)

            assert results[0]["content"] == b"test content"
            assert results[0]["error"] is None


class TestFilesystemBackendExecute:
    """Test execute method."""

    def test_execute_simple_command(self):
        """Test executing a simple command."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.execute("echo hello")

            assert isinstance(result, ExecuteResult)
            assert "hello" in result.output
            assert result.exit_code == 0

    def test_execute_with_timeout(self):
        """Test executing a command with timeout."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.execute("echo test", timeout=10)

            assert result.exit_code == 0

    def test_execute_non_existent_command(self):
        """Test executing a non-existent command."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = backend.execute("nonexistentcommand12345")

            assert isinstance(result, ExecuteResult)
            assert result.exit_code is not None
            assert result.exit_code != 0


class TestFilesystemBackendAexecute:
    """Test aexecute (async execute) method."""

    @pytest.mark.asyncio
    async def test_aexecute_simple_command(self):
        """Test async execution of a simple command."""
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            result = await backend.aexecute("echo hello")

            assert isinstance(result, ExecuteResult)
            assert "hello" in result.output
            assert result.exit_code == 0


class TestFilesystemBackendEnvs:
    """Test envs parameter in __init__."""

    def test_envs_with_skill_dir_scripts_exists(self):
        """envs with SKILL_DIR should set cwd to scripts/ when it exists."""
        with TemporaryDirectory() as tmpdir:
            skill_dir = Path(tmpdir) / "my-skill"
            skill_dir.mkdir()
            scripts_dir = skill_dir / "scripts"
            scripts_dir.mkdir()
            (scripts_dir / "run.sh").write_text("echo hello\n")

            backend = FilesystemBackend(envs={"SKILL_DIR": str(skill_dir), "SKILL_NAME": "my-skill"})
            assert backend.cwd == scripts_dir.resolve()

    def test_envs_with_skill_dir_no_scripts(self):
        """envs with SKILL_DIR should set cwd to skill_dir when scripts/ doesn't exist."""
        with TemporaryDirectory() as tmpdir:
            skill_dir = Path(tmpdir) / "my-skill"
            skill_dir.mkdir()

            backend = FilesystemBackend(envs={"SKILL_DIR": str(skill_dir), "SKILL_NAME": "my-skill"})
            assert backend.cwd == skill_dir.resolve()

    def test_envs_without_skill_dir(self):
        """envs without SKILL_DIR should not affect cwd."""
        backend = FilesystemBackend(envs={"OTHER": "value"})
        assert backend.cwd == Path.cwd()

    def test_no_envs(self):
        """No envs should use default cwd."""
        backend = FilesystemBackend()
        assert backend.cwd == Path.cwd()


class TestDataClasses:
    """Test data classes (WriteResult, EditResult, ExecuteResult, etc.)."""

    def test_write_result_success(self):
        """Test WriteResult on success."""
        result = WriteResult(path="test.txt")
        assert result.path == "test.txt"
        assert result.error is None
        assert result.files_update is None

    def test_write_result_error(self):
        """Test WriteResult on error."""
        result = WriteResult(error="File exists")
        assert result.path is None
        assert result.error == "File exists"

    def test_edit_result_success(self):
        """Test EditResult on success."""
        result = EditResult(path="test.txt", occurrences=5)
        assert result.path == "test.txt"
        assert result.occurrences == 5
        assert result.error is None

    def test_edit_result_error(self):
        """Test EditResult on error."""
        result = EditResult(error="File not found")
        assert result.error == "File not found"
        assert result.occurrences is None

    def test_execute_result(self):
        """Test ExecuteResult."""
        result = ExecuteResult(output="test output", exit_code=0, truncated=False)
        assert result.output == "test output"
        assert result.exit_code == 0
        assert result.truncated is False


class TestConfigStatePassThrough:
    """测试 FilesystemBackend 接收 config/state 参数。"""

    def test_ls_info_accepts_config_state(self):
        """ls_info 应接受 keyword-only config/state 参数。"""

        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            # 不传 config/state — 默认 None，向后兼容
            result = backend.ls_info(tmpdir)
            assert isinstance(result, list)

    def test_ls_info_with_config_state(self):
        """ls_info 应接受显式传入的 config/state。"""
        from langchain_core.runnables import RunnableConfig

        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            config = RunnableConfig(configurable={"thread_id": "test-123"})
            state = {"user": "alice"}
            result = backend.ls_info(tmpdir, config=config, state=state)
            assert isinstance(result, list)

    def test_execute_accepts_config_state(self):
        """execute 应接受 keyword-only config/state 参数。"""
        from langchain_core.runnables import RunnableConfig

        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            config = RunnableConfig(configurable={"thread_id": "t-456"})
            state = {"user": "bob"}
            result = backend.execute("echo hello", config=config, state=state)
            assert isinstance(result, ExecuteResult)


class TestLocalBackendHasNoBubblewrapDependency:
    """``local_backend`` 必须是零 bubblewrap 依赖的纯同进程后端。

    内核沙箱能力已独立为 ``bubblewrap_backend.BubblewrapFilesystemBackend``；
    此护栏钉住模块源码中不残留任何 bwrap 符号（import / 方法 / 构造参数），
    防止同进程后端再次被沙箱细节渗入。
    """

    def test_module_source_has_no_bwrap_symbols(self):
        import re

        import aidev_agent.core.tools.runtime_tools.local_backend as module

        source = Path(module.__file__).read_text(encoding="utf-8")
        hits = re.findall(r".*\b(?:bwrap|Bubblewrap|SandboxPolicy)\b.*", source, flags=re.IGNORECASE)
        assert hits == [], f"local_backend.py 不应含 bubblewrap 符号，命中 {len(hits)} 处: {hits[:3]}"

    def test_no_bwrap_attributes_on_instance(self):
        with TemporaryDirectory() as tmpdir:
            backend = FilesystemBackend(root_dir=tmpdir)
            assert not hasattr(backend, "_bwrap")
            assert not hasattr(backend, "_bwrap_ready")
            assert not hasattr(backend, "_sandbox")


def test_local_search_and_glob_skip_denied_files(tmp_path, monkeypatch):
    backend = FilesystemBackend(root_dir=tmp_path)
    (tmp_path / "visible.txt").write_text("example")
    (tmp_path / "credentials").write_text("example")
    (tmp_path / "alias").symlink_to(tmp_path / "credentials")
    monkeypatch.setattr(backend, "_ripgrep_search", lambda *args: None)
    for matches in (backend.grep_raw("example"), backend.glob_info("*")):
        assert [Path(match["path"]).name for match in matches] == ["visible.txt"]
