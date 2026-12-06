"""Verify the bundled model and create the buyer's local Windows shortcut."""
import base64
import os
from pathlib import Path
import subprocess

from lesson_scribe.engine import DEFAULT_MODEL, load_model


def create_start_shortcut(root=None):
    """Generate the normal .lnk on this installed PC, never ship a dev path."""
    if os.name!="nt":
        raise OSError("Windows shortcut creation requires Windows")
    root=Path(root or Path(__file__).resolve().parent).resolve()
    pythonw=root/".venv"/"Scripts"/"pythonw.exe"
    entry=root/"run.py"
    icon=root/"assets"/"refresh"/"lesson-scribe-taskbar.ico"
    if not pythonw.is_file() or not entry.is_file():
        raise FileNotFoundError("安装环境缺少启动文件。")
    # Use the Windows shortcut API via a short noninteractive PowerShell
    # command. The resolved install folder is quoted as a literal, and only
    # a shortcut inside this same folder is written.
    literal=str(root).replace("'","''")
    script=f"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$root='{literal}'
$shell=New-Object -ComObject WScript.Shell
$link=$shell.CreateShortcut((Join-Path $root 'Lecside · 课畔.lnk'))
$link.TargetPath=(Join-Path $root '.venv\\Scripts\\pythonw.exe')
$link.Arguments='"'+(Join-Path $root 'run.py')+'"'
$link.WorkingDirectory=$root
$link.Description='Lecside · 课畔'
$icon=Join-Path $root 'assets\\refresh\\lesson-scribe-taskbar.ico'
if(Test-Path -LiteralPath $icon){{$link.IconLocation=$icon+',0'}}
$link.Save()
"""
    encoded=base64.b64encode(script.encode("utf-16le")).decode("ascii")
    subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-EncodedCommand",encoded],
                   check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    result=root/"Lecside · 课畔.lnk"
    if not result.is_file():
        raise OSError("未能创建Lecside · 课畔快捷方式。")
    return result


def main():
    print("正在检查内置英文识别模型……", flush=True)
    load_model(DEFAULT_MODEL)
    print("内置英文识别模型已就绪。", flush=True)
    create_start_shortcut()
    print("已创建「Lecside · 课畔」快捷方式，双击即可打开。", flush=True)


if __name__ == "__main__":
    main()
