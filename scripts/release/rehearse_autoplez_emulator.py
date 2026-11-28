#!/usr/bin/env python3
"""Runner-only autoPlez Android upgrade rehearsal; not a publisher."""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

APP = "io.github.maikelj.sundock"
REPO = "Maikel-J/sundock-media"
ASSET = "autoplez-android-x86_64.apk"
SERIAL = "emulator-5554"
 
PORT = 18776
VERSION = {"A": ("2.26.0", 4161), "B": ("2.26.1", 4162)}
INSTALLER = {"com.android.packageinstaller", "com.google.android.packageinstaller",
             "com.android.permissioncontroller", "com.google.android.permissioncontroller"}

TRANSPORT = """import 'package:http/http.dart' as http;

class RehearsalUpdateHttpClient extends http.BaseClient {
  RehearsalUpdateHttpClient.metadata() : _metadata = true;
  RehearsalUpdateHttpClient.apk() : _metadata = false;

  final bool _metadata;
  final http.Client _http = http.Client();

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) {
    const repo = 'Maikel-J/sundock-media';
    final canonical = _metadata
        ? 'https://api.github.com/repos/$repo/releases/latest'
        : 'https://github.com/$repo/releases/download/v2.26.1/autoplez-android-x86_64.apk';
    if (request.method != 'GET' || request.url.toString() != canonical || request.headers.containsKey('range')) {
      throw StateError('Unexpected rehearsal update request');
    }
    final path = _metadata ? '/latest' : '/apk';
    final fixture = http.Request('GET', Uri.parse('http://127.0.0.1:18776$path'))..followRedirects = false;
    return _http.send(fixture);
  }

  @override
  void close() => _http.close();
}
"""

ENTRY = """import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:package_info_plus/package_info_plus.dart';

import 'i18n/strings.g.dart';
import 'services/settings_service.dart';
import 'services/update_service.dart';
import 'utils/update_dialog.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  SemanticsBinding.instance.ensureSemantics();
  LocaleSettings.setLocaleSync(AppLocale.en);
  final settings = await SettingsService.getInstance();
  final version = (await PackageInfo.fromPlatform()).version;
  runApp(TranslationProvider(child: MaterialApp(
    home: Scaffold(
      body: Center(child: _Probe(settings: settings, version: version)),
    ),
  )));
}

class _Probe extends StatefulWidget {
  const _Probe({required this.settings, required this.version});

  final SettingsService settings;
  final String version;

  @override
  State<_Probe> createState() => _ProbeState();
}

class _ProbeState extends State<_Probe> {
  String? _error;
  bool _checking = false;

  Future<void> _check() async {
    setState(() {
      _error = null;
      _checking = true;
    });
    try {
      final update = await UpdateService.checkForUpdates();
      if (!mounted) return;
      if (update == null) {
        setState(() => _error = 'No update returned');
      } else {
        await showUpdateAvailableDialog(context, update, title: 'Rehearsal update available', dismissLabel: 'Close');
      }
    } catch (error) {
      if (mounted) setState(() => _error = 'Update check failed: ${error.runtimeType}');
    } finally {
      if (mounted) setState(() => _checking = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final on = widget.settings.read(SettingsService.enableDebugLogging);
    return Column(mainAxisSize: MainAxisSize.min, children: [
      Text('Rehearsal version ${widget.version}'),
      Text(on ? 'Debug logging is ON' : 'Debug logging is OFF'),
      FilledButton(
        onPressed: () async {
          await widget.settings.write(SettingsService.enableDebugLogging, !on);
          if (mounted) setState(() {});
        },
        child: const Text('Toggle saved setting'),
      ),
      FilledButton(onPressed: _checking ? null : _check, child: const Text('Check for Updates')),
      if (_error != null) Text(_error!),
    ]);
  }
}
"""


def edit(path: str, old: str, new: str) -> None:
    target = Path(path)
    source = target.read_text()
    if source.count(old) != 1:
        raise RuntimeError(f"Unexpected rehearsal source at {path}")
    target.write_text(source.replace(old, new))


def prepare() -> None:
    for path, source in (("lib/rehearsal_update_entry.dart", ENTRY),
                         ("lib/services/rehearsal_update_http.dart", TRANSPORT)):
        with Path(path).open("x") as out:
            out.write(source)
    edit("lib/services/update_service.dart", "import 'android_update_service.dart';",
         "import 'android_update_service.dart';\nimport 'rehearsal_update_http.dart';")
    edit("lib/services/update_service.dart", """      final response = await (client ?? httpClient).get(
        'https://api.github.com/repos/$githubRepo/releases/latest',
        headers: {'Accept': 'application/vnd.github+json'},
      );""", """      final fixture = client == null ? MediaServerHttpClient(client: RehearsalUpdateHttpClient.metadata()) : null;
      final response = await (client ?? fixture!).get(
        'https://api.github.com/repos/$githubRepo/releases/latest',
        headers: {'Accept': 'application/vnd.github+json'},
      ).whenComplete(() => fixture?.close());""")
    edit("lib/services/android_update_service.dart", "import 'package:http/http.dart' as http;",
         "import 'package:http/http.dart' as http;\n\nimport 'rehearsal_update_http.dart';")
    edit("lib/services/android_update_service.dart", "_client = client ?? http.Client();",
         "_client = client ?? RehearsalUpdateHttpClient.apk();")


def capture(*args: str, timeout: int = 30) -> str:
    return subprocess.check_output(args, text=True, timeout=timeout, stderr=subprocess.STDOUT).strip()


def sdk_adb() -> str:
    return str(Path(os.environ["ANDROID_HOME"]) / "platform-tools/adb")


def shell(*args: str, timeout: int = 30) -> str:
    return capture(sdk_adb(), "-s", SERIAL, "shell", *args, timeout=timeout)


def run(*args: str, timeout: int = 900, **kwargs) -> None:
    subprocess.run(args, check=True, timeout=timeout, **kwargs)


def poll(label, check, timeout=100):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
        except (subprocess.SubprocessError, ET.ParseError):
            result = None
        # An XML leaf node is a match even though ElementTree makes it falsey.
        if result is not None and result is not False:
            return result
        time.sleep(1)
    raise RuntimeError(f"Timed out: {label}")


def nodes():
    shell("uiautomator", "dump", "/sdcard/autoplez-ui.xml", timeout=8)
    return list(ET.fromstring(shell("cat", "/sdcard/autoplez-ui.xml", timeout=5)).iter("node"))


def node(labels, packages):
    labels = {x.casefold() for x in labels}
    def locate():
        for n in nodes():
            if n.get("package") not in packages:
                continue
            if any((n.get(k) or "").casefold() in labels for k in ("text", "content-desc")):
                if re.fullmatch(r"\[\d+,\d+\]\[\d+,\d+\]", n.get("bounds", "")):
                    return n
        return None
    return locate


def visible(labels, packages=(APP,), timeout=90):
    return poll(f"screen {labels}", node(labels, packages), timeout)


def tap(labels, packages=(APP,), timeout=90):
    n = visible(labels, packages, timeout)
    x0, y0, x1, y1 = map(int, re.findall(r"\d+", n.attrib["bounds"]))
    if x0 >= x1 or y0 >= y1:
        raise RuntimeError(f"Insufficient touch bounds for {labels}")
    shell("input", "tap", str((x0+x1)//2), str((y0+y1)//2))


def installed(version, code):
    output = shell("dumpsys", "package", APP)
    return (bool(re.search(rf"^\s*versionName={re.escape(version)}\s*$", output, re.M))
            and bool(re.search(rf"^\s*versionCode={code}(?:\s|$)", output, re.M)))


def current(which):
    version, code = VERSION[which]
    poll(f"installed package {which} is {version} ({code})", lambda: installed(version, code))
    print(f"Package manager verified {APP}: {version}, versionCode {code}", flush=True)


def launch():
    args = ("-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", APP)
    resolved = shell("cmd", "package", "resolve-activity", "--brief", *args)
    component = resolved.splitlines()[-1].strip()
    if not re.fullmatch(re.escape(APP) + r"/[.\w$]+", component):
        raise RuntimeError(f"Unexpected rehearsal launcher: {component}")
    result = shell("am", "start", "-W", *args, "-n", component, timeout=35)
    print(result, flush=True)
    if not re.search(r"^Status: ok\s*$", result, re.M):
        raise RuntimeError("Android did not confirm the launch")


@contextlib.contextmanager
def fixture(apk: Path):
    with apk.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    size = apk.stat().st_size
    url = f"https://github.com/{REPO}/releases/tag/v2.26.1"
    payload = json.dumps(dict(
        tag_name="v2.26.1", html_url=url, published_at="2026-11-28T00:00:00Z",
        name="autoPlez private test release", draft=False, prerelease=False,
        assets=[dict(name=ASSET, state="uploaded", size=size, digest="sha256:" + digest,
                     browser_download_url=f"https://github.com/{REPO}/releases/download/v2.26.1/{ASSET}")],
    )).encode()
    hits = {"latest": 0, "apk": 0}
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path not in ("/latest", "/apk") or self.headers.get("Range"):
                self.send_error(404)
                return
            is_apk = self.path == "/apk"
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive" if is_apk else "application/json")
            self.send_header("Content-Length", str(size if is_apk else len(payload)))
            self.end_headers()
            if is_apk:
                with apk.open("rb") as stream:
                    shutil.copyfileobj(stream, self.wfile, 512 * 1024)
            else:
                self.wfile.write(payload)
            hits[self.path[1:]] += 1

    print(f"Fixture B bytes={size}, sha256={digest}", flush=True)
    with http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield hits
        finally:
            server.shutdown()
            thread.join()


def build_pair(tmp: Path):
    sdk = Path(os.environ["ANDROID_HOME"])
    tools = sorted((sdk / "build-tools").glob("*/apksigner"),
                   key=lambda p: tuple(map(int, re.findall(r"\d+", p.parent.name))))
    if not tools:
        raise RuntimeError("Android apksigner unavailable")
    signer = str(tools[-1])
    align = str(tools[-1].with_name("zipalign"))
    analyzer = str(sdk / "cmdline-tools/latest/bin/apkanalyzer")
    key = tmp / "temporary-rehearsal.p12"
    # These credentials unlock only this disposable, freshly generated key.
    password = "local-emulator-only"
    run("keytool", "-genkeypair", "-keystore", str(key), "-storetype", "PKCS12",
        "-storepass", password, "-keypass", password, "-alias", "emulator",
        "-keyalg", "RSA", "-keysize", "2048", "-validity", "2", "-dname", "CN=autoPlez emulator only",
        capture_output=True)
    assert not Path("android/key.properties").exists()
    expected_der = subprocess.check_output((
        "keytool", "-exportcert", "-keystore", str(key), "-storepass", password, "-alias", "emulator",
    ), stderr=subprocess.DEVNULL)
    fingerprint = hashlib.sha256(expected_der).hexdigest()
    for label, (version, code) in VERSION.items():
        run("flutter", "build", "apk", "--release", "--split-per-abi", "--target-platform=android-x64",
            "--target=lib/rehearsal_update_entry.dart", "--build-name=" + version, "--build-number=" + str(code - 4000),
            "--dart-define=ENABLE_UPDATE_CHECK=true")
        unsigned = Path("build/app/outputs/flutter-apk/app-x86_64-release.apk")
        expected = (APP, version, str(code))
        actual = tuple(capture(analyzer, "manifest", cmd, str(unsigned)) for cmd in
                       ("application-id", "version-name", "version-code"))
        if actual != expected:
            raise RuntimeError(f"Unexpected built package: {actual!r} != {expected!r}")
        target = str(tmp / f"{label}.apk")
        aligned = str(tmp / "aligned.apk")
        run(align, "-f", "-P", "16", "4", str(unsigned), aligned)
        run(signer, "sign", "--ks", str(key), "--ks-key-alias", "emulator", "--ks-pass", "pass:" + password,
            "--key-pass", "pass:" + password, "--out", target, aligned)
        report = capture(signer, "verify", "--verbose", "--print-certs-pem", target)
        pem_bodies = re.findall(r"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)-----END CERTIFICATE-----", report)
        verified = {hashlib.sha256(base64.b64decode("".join(pem.split()), validate=True)).hexdigest()
                    for pem in pem_bodies}
        if verified != {fingerprint}:
            raise RuntimeError(f"APK {label} verifier found {len(verified)} distinct certificates; expected the disposable certificate")
        print(f"APK {label}: package, version, and disposable certificate verified", flush=True)
    print(f"Actual signed APKs verified; shared throwaway fingerprint {fingerprint}", flush=True)


def test_device(tmp: Path, emulator):
    adb = (sdk_adb(), "-s", SERIAL)

    def booted():
        if emulator.poll() is not None:
            raise RuntimeError(f"Android emulator exited at startup ({emulator.returncode})")
        return shell("getprop", "sys.boot_completed", timeout=10) == "1"

    poll("fresh Android emulator boot", booted, 240)
    print("Fresh x86_64 Android emulator booted", flush=True)
    shell("input", "keyevent", "82")
    for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
        shell("settings", "put", "global", setting, "0")
    if shell("getprop", "ro.product.cpu.abi") != "x86_64":
        raise RuntimeError("Unexpected emulator ABI")
    run(*adb, "reverse", f"tcp:{PORT}", f"tcp:{PORT}")
    # Only the baseline is installed by ADB. B must come through the in-app
    # updater and the real Android package installer.
    run(*adb, "install", str(tmp / "A.apk"), timeout=180)
    current("A")
    launch()
    visible(("Rehearsal version 2.26.0",))
    visible(("Debug logging is OFF",))
    tap(("Toggle saved setting",))
    visible(("Debug logging is ON",))

    def start_update():
        tap(("Check for Updates",))
        tap(("Download and Install", "Download & Install", "Download and install update"))

    with fixture(tmp / "B.apk") as hits:
        start_update()
        tap(("Allow from this source",), ("com.android.settings",), timeout=60)
        poll("Android grants installs from this app", lambda: "allow" in shell(
            "appops", "get", APP, "REQUEST_INSTALL_PACKAGES").lower(), 25)
        shell("input", "keyevent", "4")
        tap(("Cancel",), INSTALLER, timeout=150)
        visible(("Rehearsal version 2.26.0",))
        current("A")
        print("Android installer cancel kept A installed", flush=True)

        start_update()
        tap(("Update", "Install"), INSTALLER, timeout=150)
        current("B")
        # Leave the native installer entirely before resolving the newly
        # installed launcher; do not rely on the installer's cached Open intent.
        visible(("App installed.", "App installed"), INSTALLER)
        tap(("Done",), INSTALLER)
        poll("Android installer not foreground",
             lambda: not any(n.get("package") in INSTALLER for n in nodes()), 30)
        launch()
        visible(("Rehearsal version 2.26.1",))
        visible(("Debug logging is ON",))
        if hits != {"latest": 2, "apk": 2}:
            raise RuntimeError(f"Unexpected fixture transaction counts: {hits}")
        print("Native confirmation installed B; production debug logging setting survived normal relaunch", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path)
    args = parser.parse_args()
    if not os.environ.get("GITHUB_ACTIONS") or os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        raise RuntimeError("This rehearsal must run in its isolated PR worker")
    with tempfile.TemporaryDirectory(prefix="autoplez-private-", dir=args.workdir) as dirname:
        tmp = Path(dirname)
        prepare()
        build_pair(tmp)
        sdk = Path(os.environ["ANDROID_HOME"])
        avd_home = tmp / "avd"
        avd_home.mkdir()
        env = os.environ | {"ANDROID_AVD_HOME": str(avd_home)}
        bin_dir = sdk / "cmdline-tools/latest/bin"
        image = "system-images;android-34;google_apis;x86_64"
        packages = [image]
        if not Path(sdk_adb()).is_file():
            packages.append("platform-tools")
        if not (sdk / "emulator/emulator").is_file():
            packages.append("emulator")
        run(str(bin_dir / "sdkmanager"), *packages, "--channel=0")
        print(capture(sdk_adb(), "version"), flush=True)
        run(sdk_adb(), "start-server", timeout=30)
        run(str(bin_dir / "avdmanager"), "create", "avd", "--name", "autoplez-rehearsal", "--package", image,
            input="no\n", text=True, env=env)
        with (tmp / "emulator.log").open("w") as bootlog:
            emulator = subprocess.Popen([str(sdk / "emulator/emulator"), "-avd", "autoplez-rehearsal",
                                         "-port", "5554", "-no-window", "-no-audio", "-no-snapshot",
                                         "-no-boot-anim", "-gpu", "swiftshader_indirect", "-accel", "on"],
                                        stdout=bootlog, stderr=subprocess.STDOUT, env=env)
            try:
                test_device(tmp, emulator)
            except Exception:
                # Only ephemeral synthetic system/app details are useful here.
                print((tmp / "emulator.log").read_text()[-3000:], flush=True)
                try:
                    brief = [f"{n.get('package')}:{n.get('text') or n.get('content-desc')}" for n in nodes()]
                    print("\n".join(brief[-35:]), flush=True)
                except (OSError, subprocess.SubprocessError, ET.ParseError):
                    pass
                for args in (("logcat", "-b", "crash", "-d", "-t", "60"),
                             ("logcat", "-d", "-t", "180", "-s", "Flutter:E", "flutter:E", "AndroidRuntime:E")):
                    try:
                        print(shell(*args)[-6000:], flush=True)
                    except (OSError, subprocess.SubprocessError):
                        pass
                raise
            finally:
                emulator.terminate()
                try:
                    emulator.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    emulator.kill()
                    emulator.wait()


if __name__ == "__main__":
    main()
