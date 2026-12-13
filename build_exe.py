"""Build the versioned Windows executable from the repository root."""
from pathlib import Path

from PyInstaller.__main__ import run
from PyInstaller.utils.win32 import versioninfo as vi

from roblox_alt_manager import APP_NAME, __version__


if __name__ == "__main__":
    name = f"RobloxAltManager-v{__version__}"
    version = (*map(int, __version__.split(".")), 0)
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            vi.StringFileInfo([vi.StringTable("040904B0", [
                vi.StringStruct("FileDescription", APP_NAME),
                vi.StringStruct("FileVersion", __version__),
                vi.StringStruct("OriginalFilename", f"{name}.exe"),
                vi.StringStruct("ProductName", APP_NAME),
                vi.StringStruct("ProductVersion", __version__),
            ])]),
            vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
        ],
    )
    version_file = Path("build/version.txt")
    version_file.parent.mkdir(exist_ok=True)
    version_file.write_text(str(info), encoding="utf-8")
    run([
        "--noconfirm", "--clean", "--onefile", "--noconsole", "--uac-admin",
        "--name", name, "--version-file", str(version_file),
        "--icon", "roblox_alt_manager/app_icon.ico",
        "--add-data", "roblox_alt_manager/ui.html;roblox_alt_manager",
        "--add-data", "roblox_alt_manager/app_icon.ico;roblox_alt_manager",
        "--hidden-import", "webview.platforms.winforms",
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "clr", "--hidden-import", "pythonnet",
        "--collect-submodules", "clr_loader",
        "roblox_alt_manager/__main__.py",
    ])
