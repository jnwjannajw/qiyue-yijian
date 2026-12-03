from pathlib import Path
import sys
import zipfile

source, destination = (p.resolve() for p in map(Path, sys.argv[1:]))
directories = {"app", "assets", "runtime", "site-packages", "source", "licenses", "术语表模板"}
files = {"七月译笺.exe", "backend.py", "data-directory.txt", "使用说明.txt", "release-manifest.json",
         "vc_redist.x64.exe", "Microsoft.Web.WebView2.Core.dll",
         "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll"}
if (source / "data-directory.txt").read_text(encoding="utf-8-sig").strip() != "data":
    raise RuntimeError("发布包的数据路径必须是相对路径 data，不能包含个人路径")
temporary = destination.with_suffix(".zip.partial")
try:
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source)
            if relative.parts[0] not in directories and str(relative) not in files:
                continue  # Never publish data, browser profiles, settings or runtime logs.
            if path.is_file():
                if not path.resolve().is_relative_to(source):
                    raise RuntimeError("发布目录中不能包含指向外部文件的链接")
                archive.write(path, path.relative_to(source.parent))
    temporary.replace(destination)
except BaseException:
    temporary.unlink(missing_ok=True)
    raise
print(f"ZIP: {destination.stat().st_size / 1024**2:.1f} MiB")
