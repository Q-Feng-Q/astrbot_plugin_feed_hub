"""在仓库上级目录生成只含插件文件的 AstrBot 安装包。"""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_feed_hub"
FILES = (
    "main.py",
    "metadata.yaml",
    "_conf_schema.json",
    "requirements.txt",
    "README.md",
    "LICENSE",
    "logo.png",
    "docker-compose.yml",
    "pages/settings/index.html",
    "pages/settings/style.css",
    "pages/settings/sessions.js",
    "pages/settings/history.js",
    "pages/settings/schedule.js",
    "pages/settings/setup.js",
    "pages/settings/management.js",
    "pages/settings/organize.js",
    "pages/settings/games.js",
    "pages/settings/app.js",
)


def build():
    version = next(
        line.split(":", 1)[1].strip()
        for line in (ROOT / "metadata.yaml").read_text("utf-8").splitlines()
        if line.startswith("version:")
    )
    out = ROOT.parent / f"{NAME}-{version}.zip"
    files = [ROOT / name for name in FILES] + sorted((ROOT / "dailyhub").glob("*.py"))
    with ZipFile(out.with_suffix(".zip.tmp"), "w", ZIP_DEFLATED) as archive:
        for path in files:
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(f"请检查文件路径 {path.name}")
            archive.write(path, f"{NAME}/{path.relative_to(ROOT).as_posix()}")
    out.with_suffix(".zip.tmp").replace(out)
    print(f"已生成 {out}，共 {len(files)} 个文件，{out.stat().st_size} 字节")


if __name__ == "__main__":
    build()
