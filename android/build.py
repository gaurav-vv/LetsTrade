"""Build the LetsTrade APK with the plain Android SDK tools (no Gradle).

    uv run python android/build.py --host your-server.example.com

Output: android/out/LetsTrade.apk. The signing key (android/letstrade.keystore) is created once and
must be kept: Android only installs updates signed with the same key.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "out"
BUILD = HERE / "build"


def rrect(x, y, w, h, r):
    return (f"M{x + r},{y} h{w - 2 * r} a{r},{r} 0 0 1 {r},{r} v{h - 2 * r} a{r},{r} 0 0 1 -{r},{r} "
            f"h-{w - 2 * r} a{r},{r} 0 0 1 -{r},-{r} v-{h - 2 * r} a{r},{r} 0 0 1 {r},-{r} z")


def icons(res: Path) -> None:
    """Adaptive launcher icon drawn from logo.svg (gradient background + white candles and arrow)."""
    (res / "drawable").mkdir(parents=True, exist_ok=True)
    (res / "mipmap-anydpi-v26").mkdir(parents=True, exist_ok=True)
    (res / "drawable" / "ic_bg.xml").write_text(
        '<vector xmlns:android="http://schemas.android.com/apk/res/android" xmlns:aapt="http://schemas.android.com/aapt" '
        'android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">'
        '<path android:pathData="M0,0h108v108h-108z"><aapt:attr name="android:fillColor">'
        '<gradient android:type="linear" android:startX="0" android:startY="0" android:endX="108" android:endY="108">'
        '<item android:offset="0" android:color="#FF00C896"/><item android:offset="1" android:color="#FF5367FF"/></gradient>'
        '</aapt:attr></path></vector>', encoding="utf-8")
    shapes = [(rrect(14, 34, 7, 14, 2), ".55"), (rrect(17, 30, 1.6, 22, 0.8), ".55"),
              (rrect(28.5, 26, 7, 16, 2), ".8"), (rrect(31.2, 22, 1.6, 24, 0.8), ".8")]
    fills = "".join(f'<path android:fillColor="#FFFFFFFF" android:fillAlpha="{a}" android:pathData="{d}"/>' for d, a in shapes)
    strokes = "".join(f'<path android:strokeColor="#FFFFFFFF" android:strokeWidth="4.5" android:strokeLineCap="round" '
                      f'android:strokeLineJoin="round" android:pathData="{d}"/>' for d in ("M12,44 L27,31 L35,37 L50,20", "M41,19 H51 V29"))
    (res / "drawable" / "ic_fg.xml").write_text(
        '<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="108dp" android:height="108dp" '
        'android:viewportWidth="108" android:viewportHeight="108"><group android:translateX="22" android:translateY="22">'
        f'{fills}{strokes}</group></vector>', encoding="utf-8")
    (res / "mipmap-anydpi-v26" / "ic_launcher.xml").write_text(
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">'
        '<background android:drawable="@drawable/ic_bg"/><foreground android:drawable="@drawable/ic_fg"/></adaptive-icon>', encoding="utf-8")


def run(*cmd) -> None:
    subprocess.run([str(c) for c in cmd], check=True, shell=os.name == "nt" and str(cmd[0]).endswith(".bat"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="server name, e.g. your-server.example.com")
    ap.add_argument("--version", type=int, default=1)
    a = ap.parse_args()
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")
    bt = sorted((sdk / "build-tools").iterdir())[-1]
    jar = sorted((sdk / "platforms").glob("android-3[4-6]"))[-1] / "android.jar"
    ext = ".exe" if os.name == "nt" else ""
    bat = ".bat" if os.name == "nt" else ""
    shutil.rmtree(BUILD, ignore_errors=True)
    OUT.mkdir(exist_ok=True)
    res, gen, cls, dex = BUILD / "res", BUILD / "gen", BUILD / "classes", BUILD / "dex"
    for d in (gen, cls, dex):
        d.mkdir(parents=True)
    icons(res)
    # BuildConfig with the server name
    (gen / "com/letstrade/app").mkdir(parents=True)
    (gen / "com/letstrade/app/BuildConfig.java").write_text(
        f'package com.letstrade.app;\npublic final class BuildConfig {{ public static final String HOST = "{a.host}"; '
        f'public static final String VERSION = "1.{a.version}"; }}\n', encoding="utf-8")
    run(bt / f"aapt2{ext}", "compile", "--dir", res, "-o", BUILD / "res.zip")
    base = BUILD / "base.apk"
    run(bt / f"aapt2{ext}", "link", "-o", base, "-I", jar, "--manifest", HERE / "AndroidManifest.xml", "--java", gen,
        "--min-sdk-version", "26", "--target-sdk-version", "34", "--version-code", a.version, "--version-name", f"1.{a.version}",
        BUILD / "res.zip")
    srcs = [*(HERE / "src").rglob("*.java"), *gen.rglob("*.java")]
    run("javac", "-nowarn", "-Xlint:-options", "-source", "11", "-target", "11", "-classpath", jar, "-d", cls, *srcs)
    run(bt / f"d8{bat}", "--release", "--min-api", "26", "--lib", jar, "--output", dex, *cls.rglob("*.class"))
    with zipfile.ZipFile(base, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(dex / "classes.dex", "classes.dex")
    aligned = BUILD / "aligned.apk"
    run(bt / f"zipalign{ext}", "-p", "-f", "4", base, aligned)
    ks = HERE / "letstrade.keystore"
    pw = os.environ.get("LT_KEYSTORE_PASS", "letstrade-local")
    if not ks.exists():
        run("keytool", "-genkeypair", "-keystore", ks, "-alias", "letstrade", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
            "-storepass", pw, "-keypass", pw, "-dname", "CN=LetsTrade")
    apk = OUT / "LetsTrade.apk"
    run(bt / f"apksigner{bat}", "sign", "--ks", ks, "--ks-pass", f"pass:{pw}", "--key-pass", f"pass:{pw}", "--out", apk, aligned)
    run(bt / f"apksigner{bat}", "verify", apk)
    print(f"APK: {apk} ({apk.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
