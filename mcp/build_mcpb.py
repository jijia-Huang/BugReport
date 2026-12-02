"""
打包 Claude Desktop 擴充套件：mcp/dist/bugreport.mcpb

.mcpb 就是一個 zip，根目錄放 manifest.json。伺服器程式只有一份（plugin/server/index.mjs），
Claude Code plugin 與 Desktop 擴充套件共用，這裡打包時才複製進去，不要另外維護第二份。

用法：python mcp/build_mcpb.py
"""
import json
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "mcpb" / "manifest.json"
SERVER = HERE / "plugin" / "server" / "index.mjs"
PLUGIN_JSON = HERE / "plugin" / ".claude-plugin" / "plugin.json"
OUT = HERE / "dist" / "bugreport.mcpb"


def main() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    # 兩種包裝的版本號要一起動，不然使用者回報問題時對不上是哪一版
    if manifest["version"] != plugin["version"]:
        raise SystemExit(f"版本不一致：manifest {manifest['version']} / plugin {plugin['version']}")
    for key in ("manifest_version", "name", "version", "description", "author", "server"):
        if key not in manifest:
            raise SystemExit(f"manifest.json 缺少必要欄位 {key}")
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.write(MANIFEST, "manifest.json")
        z.write(SERVER, "server/index.mjs")
    print(f"built {OUT} ({OUT.stat().st_size} bytes, version {manifest['version']})")


if __name__ == "__main__":
    main()
