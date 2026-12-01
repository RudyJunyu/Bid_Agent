"""Optional LibreOffice DOCX→PDF conversion (B14 draft; sync helper, not a queue worker)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def _soffice_binary() -> str | None:
    found = shutil.which('soffice') or shutil.which('libreoffice')
    if found:
        return found
    candidates = []
    for root in (os.environ.get('PROGRAMFILES', ''), os.environ.get('PROGRAMFILES(X86)', '')):
        if root:
            candidates.append(Path(root) / 'LibreOffice' / 'program' / 'soffice.exe')
    candidates.append(Path('/usr/bin/soffice'))
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def libreoffice_available() -> bool:
    return _soffice_binary() is not None


def libreoffice_env(root: Path) -> dict[str, str]:
    """Keep the profile on a writable directory. Compose roots are read-only except /tmp."""
    env = os.environ.copy()
    env['HOME'] = str(root)
    env['XDG_CONFIG_HOME'] = str(root / 'config')
    env['XDG_CACHE_HOME'] = str(root / 'cache')
    return env


def libreoffice_args(binary: str, root: Path, source: Path) -> list[str]:
    profile = (root / 'lo-profile').as_uri()
    return [
        binary,
        '--headless',
        '--nologo',
        '--nofirststartwizard',
        f'-env:UserInstallation={profile}',
        '--convert-to',
        'pdf',
        '--outdir',
        str(root),
        str(source),
    ]


def convert_docx_to_pdf(docx_bytes: bytes, *, timeout_seconds: int = 120) -> dict:
    """
    Convert DOCX bytes to PDF via LibreOffice when installed.
    Returns {'ok': True, 'pdf_bytes': ...} or {'ok': False, 'reason': ...}.
    """
    binary = _soffice_binary()
    if not binary:
        return {
            'ok': False,
            'reason': '未安装 LibreOffice（soffice／libreoffice），跳过 PDF 转换',
        }
    with tempfile.TemporaryDirectory(prefix='bid-export-pdf-') as tmp:
        root = Path(tmp)
        source = root / 'input.docx'
        source.write_bytes(docx_bytes)
        try:
            completed = subprocess.run(
                libreoffice_args(binary, root, source),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=libreoffice_env(root),
            )
        except subprocess.TimeoutExpired:
            return {'ok': False, 'reason': f'LibreOffice 转换超时（>{timeout_seconds}s）'}
        except OSError as exc:
            return {'ok': False, 'reason': f'无法启动 LibreOffice：{exc}'}
        pdf_path = root / 'input.pdf'
        if completed.returncode != 0 or not pdf_path.is_file():
            detail = (completed.stderr or completed.stdout or '').strip()[:500]
            return {
                'ok': False,
                'reason': detail or f'LibreOffice 转换失败（exit={completed.returncode}）',
            }
        return {'ok': True, 'pdf_bytes': pdf_path.read_bytes()}
