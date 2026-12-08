#!/usr/bin/env python3
"""Build the Bloodborne-Android frontend APK natively on Windows by reusing the
prebuilt native runtime/assets/libs from an official Release APK.

Usage:
    python tools/android/windows/build_frontend_win.py ^
        --official-apk path/to/Bloodborne-2.4.1.apk ^
        --jars-dir path/to/steam-libs/jars ^
        --keystore path/to/release.keystore ^
        --ks-pass pass:YOUR_PASS ^
        --ks-alias bloodborne-cn ^
        [--icon path/to/icon0.dds] ^
        [--out out/Bloodborne-2.4.1-cn.apk] ^
        [--debuggable]
"""
import argparse
import os
import shutil
import subprocess
import zipfile
from pathlib import Path


def run(cmd):
    print(">>", " ".join(str(c) for c in cmd[:8]), ("..." if len(cmd) > 8 else ""))
    subprocess.run([str(c) for c in cmd], check=True)


def find_sdk(explicit):
    if explicit:
        return Path(explicit)
    for env in ("BB_ANDROID_SDK", "ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(env)
        if val and Path(val).is_dir():
            return Path(val)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        cand = Path(local_app) / "Android" / "Sdk"
        if cand.is_dir():
            return cand
    raise SystemExit("Android SDK not found; set ANDROID_HOME or pass --sdk")


def find_keytool():
    kt = shutil.which("keytool")
    if kt:
        return kt
    javac = shutil.which("javac")
    if javac:
        cand = Path(javac).resolve().parent / "keytool.exe"
        if cand.is_file():
            return str(cand)
    java_root = Path(r"C:\Program Files\Java")
    if java_root.is_dir():
        for cand in sorted(java_root.glob("*/bin/keytool.exe"), reverse=True):
            return str(cand)
    raise SystemExit("keytool.exe not found; ensure JDK bin/ is on PATH")


def main():
    repo_root = Path(__file__).resolve().parents[3]
    frontend = repo_root / "tools" / "android" / "frontend"

    ap = argparse.ArgumentParser(description="Build Bloodborne-Android frontend APK on Windows.")
    ap.add_argument("--official-apk", required=True, help="Official Release APK to reuse prebuilt assets/ and lib/ from")
    ap.add_argument("--jars-dir", required=True, help="Directory of resolved frontend dependency JARs (JavaSteam, ZXing, etc.)")
    ap.add_argument("--sdk", default=None, help="Android SDK root (defaults to ANDROID_HOME / LOCALAPPDATA\\Android\\Sdk)")
    ap.add_argument("--build-tools", default="35.0.0", help="Android SDK build-tools version (default: 35.0.0)")
    ap.add_argument("--platform", default="android-35", help="Android SDK platform (default: android-35)")
    ap.add_argument("--icon", default=None, help="Optional user-owned icon0.dds or PNG for launcher icon")
    ap.add_argument("--keystore", required=True, help="Path to signing keystore (auto-created if missing)")
    ap.add_argument("--ks-pass", default="pass:android", help="apksigner --ks-pass value (e.g. pass:xxx or file:xxx)")
    ap.add_argument("--ks-alias", default="bloodborne-cn", help="Key alias inside the keystore")
    ap.add_argument("--out", default=str(repo_root / "out" / "Bloodborne-custom.apk"), help="Output APK path")
    ap.add_argument("--debuggable", action="store_true", help="Build with aapt --debug-mode (enables adb run-as)")
    args = ap.parse_args()

    sdk = find_sdk(args.sdk)
    build_tools = sdk / "build-tools" / args.build_tools
    android_jar = sdk / "platforms" / args.platform / "android.jar"
    if not android_jar.is_file():
        raise SystemExit(f"Missing {android_jar}")

    official_apk = Path(args.official_apk)
    if not official_apk.is_file():
        raise SystemExit(f"Missing official APK: {official_apk}")

    jars = sorted(Path(args.jars_dir).glob("*.jar"))
    if not jars:
        raise SystemExit(f"No JAR files found in {args.jars_dir}")

    out_apk = Path(args.out)
    out_apk.parent.mkdir(parents=True, exist_ok=True)
    stage = out_apk.parent / "stage-win"
    if stage.exists():
        shutil.rmtree(stage)
    for sub in ("classes", "dex", "res", "assets", "lib"):
        (stage / sub).mkdir(parents=True, exist_ok=True)

    # 1. Resources + optional user-owned icon
    shutil.copytree(frontend / "res", stage / "res", dirs_exist_ok=True)
    if args.icon:
        from PIL import Image
        icon_path = Path(args.icon)
        if not icon_path.is_file():
            raise SystemExit(f"Missing icon: {icon_path}")
        (stage / "res" / "drawable" / "icon.xml").unlink(missing_ok=True)
        Image.open(icon_path).save(stage / "res" / "drawable" / "icon.png")

    # 2. Extract prebuilt assets/ and lib/ from official Release APK
    with zipfile.ZipFile(official_apk) as z:
        for info in z.infolist():
            if info.filename.startswith(("assets/", "lib/")):
                z.extract(info, stage)

    # 3. Compile Java sources (--release 8)
    sources = sorted((frontend / "src").rglob("*.java"))
    classpath = os.pathsep.join([str(android_jar)] + [str(j) for j in jars])
    javac_args = stage / "javac_args.txt"
    javac_args.write_text("\n".join(f'"{s.as_posix()}"' for s in sources), encoding="utf-8")
    run(["javac", "--release", "8", "-encoding", "UTF-8", "-classpath", classpath,
         "-d", stage / "classes", f"@{javac_args}"])

    # 4. Dex with d8
    classes = sorted((stage / "classes").rglob("*.class"))
    d8_args = stage / "d8_args.txt"
    d8_args.write_text(
        "\n".join([c.as_posix() for c in classes] + [j.as_posix() for j in jars]),
        encoding="utf-8",
    )
    run([build_tools / "d8.bat", "--release", "--min-api", "28",
         "--lib", android_jar, "--output", stage / "dex", f"@{d8_args}"])

    # 5. Package resources & assets with aapt (-0 payload -0 zip)
    unsigned_apk = stage / "unsigned.apk"
    aapt_cmd = [build_tools / "aapt.exe", "package", "-f"]
    if args.debuggable:
        aapt_cmd.append("--debug-mode")
    aapt_cmd += [
        "-M", frontend / "AndroidManifest.xml",
        "-S", stage / "res", "-A", stage / "assets",
        "-I", android_jar, "-0", "payload", "-0", "zip",
        "-F", unsigned_apk,
    ]
    run(aapt_cmd)

    # 6. Append dex and native .so libraries
    with zipfile.ZipFile(unsigned_apk, "a", compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted((stage / "dex").glob("*.dex")):
            z.write(p, p.name)
        for p in sorted((stage / "lib").rglob("*.so")):
            z.write(p, p.relative_to(stage).as_posix())

    # 7. zipalign
    aligned_apk = stage / "aligned.apk"
    run([build_tools / "zipalign.exe", "-f", "4", unsigned_apk, aligned_apk])

    # 8. Sign & verify
    ks = Path(args.keystore)
    if not ks.is_file():
        ks.parent.mkdir(parents=True, exist_ok=True)
        raw_pass = args.ks_pass[5:] if args.ks_pass.startswith("pass:") else None
        if raw_pass is None:
            raise SystemExit(f"Keystore {ks} does not exist; create it first or use --ks-pass pass:<password>")
        run([find_keytool(), "-genkeypair", "-keystore", ks,
             "-storepass", raw_pass, "-keypass", raw_pass,
             "-alias", args.ks_alias,
             "-dname", "CN=Bloodborne-Android Custom Build",
             "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000"])
    run([build_tools / "apksigner.bat", "sign",
         "--ks", ks, "--ks-pass", args.ks_pass, "--ks-key-alias", args.ks_alias,
         "--out", out_apk, aligned_apk])
    run([build_tools / "apksigner.bat", "verify", "--verbose", out_apk])
    print(f"\nBuilt: {out_apk} ({out_apk.stat().st_size / 1024 / 1024:.2f} MB)")


if __name__ == "__main__":
    main()
