#!/usr/bin/env python3
# doctor: все ветки с моками, план, регистрация команды.
import io
import os
import socket
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_doc_")

from modules import doctor, config, smooth, prefix, vulkan_probe, netcheck  # noqa: E402
from modules import ui  # noqa: E402
import modules.download as dl_mod  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="doc_"))


def env_mocks(wine_ok=True, dxvk_ok=True, dns_ok=True, vk_api=(1, 2), soft=False):
    wine = tmp / "wine"
    if wine_ok:
        wine.write_bytes(b"0" * (51 * 1024 * 1024))
        wine.chmod(0o755)
    elif wine.exists():
        wine.unlink()
    dxvk = tmp / "dxvk"
    if dxvk_ok:
        (dxvk / "x64").mkdir(parents=True, exist_ok=True)
    elif dxvk.exists():
        import shutil as _sh
        _sh.rmtree(dxvk)
    ms = [mock.patch.object(doctor.shutil, "disk_usage",
                            return_value=mock.Mock(free=10 * 1024 ** 3)),
          mock.patch.object(config, "WINE_BIN", wine),
          mock.patch.object(config, "DXVK_DIR", dxvk),
          mock.patch.object(config, "VKD3D_DIR", tmp / "vkd3d"),
          mock.patch.object(config, "ARIA2C_BIN", tmp / "aria2c"),
          mock.patch.object(config, "WINE_DIR", tmp),
          mock.patch.object(smooth, "detect_gpus", return_value=[("nvidia", "GTX 1660")]),
          mock.patch.object(prefix, "nvidia_driver_version", return_value="470.256.02"),
          mock.patch.object(vulkan_probe, "vulkan_env_prepare", return_value=({}, {})),
          mock.patch.object(vulkan_probe, "vulkan_probe", return_value={"ok": True, "loader": "x"}),
          mock.patch.object(vulkan_probe, "probe_best_api", return_value=vk_api),
          mock.patch.object(vulkan_probe, "software_vulkan_names",
                            return_value=["llvmpipe"] if soft else []),
          mock.patch.object(netcheck, "_endpoints", return_value=[("m", "http://x", None)]),
          mock.patch.object(netcheck, "_probe", return_value=(True, 0.1, "HTTP 200")),
          mock.patch.object(dl_mod, "github_asset_sha256", return_value=None)]
    if dns_ok:
        ms.append(mock.patch.object(doctor.socket, "getaddrinfo", return_value=[1]))
    else:
        ms.append(mock.patch.object(doctor.socket, "getaddrinfo",
                                    side_effect=socket.gaierror(-2, "nx")))
    return ms


print("== 1. всё здорово ==")
ms = env_mocks()
for m in ms:
    m.start()
buf = io.StringIO()
with redirect_stdout(buf):
    probs = doctor.run_doctor()
for m in ms:
    m.stop()
out = buf.getvalue()
check("проблем нет", probs == [])
check("итог: можно играть", "можно играть" in out)
check("драйвер показан", "470.256.02" in out)
check("Vulkan 1.2 -> ветка 1.10.3 объяснена", "1.10.3" in out)
check("компактный вывод (<= 7 строк)", len([l for l in out.splitlines() if l.strip()]) <= 7)

print("== 2. нет Wine/DXVK, мёртвый DNS -> план ==")
ms = env_mocks(wine_ok=False, dxvk_ok=False, dns_ok=False)
for m in ms:
    m.start()
buf = io.StringIO()
with redirect_stdout(buf):
    probs = doctor.run_doctor()
for m in ms:
    m.stop()
out = buf.getvalue()
cmds = [c for _, c in probs]
check("план: bootstrap", "bootstrap" in cmds)
check("план: fix dxvk", "fix dxvk" in cmds)
check("план: netcheck", "netcheck" in cmds)
check("План напечатан", "План:" in out)

print("== 3. софтверный Vulkan -> предупреждение ==")
ms = env_mocks(soft=True)
for m in ms:
    m.start()
buf = io.StringIO()
with redirect_stdout(buf):
    probs = doctor.run_doctor()
for m in ms:
    m.stop()
check("llvmpipe в плане", any("CPU" in p for p, _ in probs))

print("== 4. регистрация ==")
check("doctor в EXPECTED_COMMANDS", "doctor" in config.EXPECTED_COMMANDS)
from modules import help as hm
check("doctor в COMMAND_HELP", "doctor" in hm.COMMAND_HELP)
check("алиас здоровье", hm.ALIASES.get("здоровье") == "doctor")
h, a = ui.resolve_command("doctor")
check("resolve doctor", h is ui.cmd_doctor)
h2, a2 = ui.resolve_command("здоровье")
check("resolve здоровье", h2 is ui.cmd_doctor)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ DOCTOR ПРОЙДЕНЫ")
