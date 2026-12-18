"""啟動環境、CUDA、套件安裝與語音辨識環境檢查。"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from workbench.common import EnvReport, JobStopped, _check_stop, _emit, ffmpeg_exe
from workbench.config import _NO_WINDOW
from workbench.names import is_cohere_transcribe


def runtime_dir() -> Path:
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_path(name: str) -> Path:
    import sys

    bases = [Path(__file__).resolve().parent.parent, runtime_dir()]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.insert(0, Path(meipass))
    for base in bases:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return bases[0] / name


def local_packages_dir() -> Path | None:
    import sys

    if not getattr(sys, "frozen", False):
        return None
    return runtime_dir() / "py_packages"


def _activate_local_packages() -> None:
    import sys

    folder = local_packages_dir()
    if folder is None or not folder.is_dir():
        return
    text = str(folder)
    if text not in sys.path:
        sys.path.insert(0, text)


_DLL_DIR_HANDLES: dict[str, object] = {}


def _register_dll_dir(folder_s: str) -> None:
    key = folder_s.lower()
    if key in _DLL_DIR_HANDLES:
        return
    try:
        handle = os.add_dll_directory(folder_s)
        _DLL_DIR_HANDLES[key] = handle
    except (OSError, AttributeError):
        pass


def _enable_cuda_dlls() -> None:
    """把安裝的 CUDA 程式庫加進搜尋路徑，否則 ctranslate2 找不到 cublas。"""
    import sys

    _activate_local_packages()
    path = os.environ.get("PATH", "")
    known = {item.lower() for item in path.split(os.pathsep) if item}
    for entry in list(sys.path):
        nvidia = Path(entry) / "nvidia"
        if not nvidia.is_dir():
            continue
        for folder in nvidia.glob("*/bin"):
            if not folder.is_dir() or not any(folder.glob("*.dll")):
                continue
            folder_s = str(folder)
            _register_dll_dir(folder_s)
            if folder_s.lower() not in known:
                path = folder_s + os.pathsep + path
                known.add(folder_s.lower())
    os.environ["PATH"] = path


def _enable_torch_dlls() -> None:
    """打包後用 pip --target 安裝的 PyTorch，要先把 torch\\lib 加進 DLL 搜尋路徑。"""
    import sys

    _activate_local_packages()
    path = os.environ.get("PATH", "")
    known = {item.lower() for item in path.split(os.pathsep) if item}
    for entry in list(sys.path):
        folder = Path(entry) / "torch" / "lib"
        if not folder.is_dir():
            continue
        folder_s = str(folder)
        _register_dll_dir(folder_s)
        if folder_s.lower() not in known:
            path = folder_s + os.pathsep + path
            known.add(folder_s.lower())
    os.environ["PATH"] = path


def _whisper_runtime(*, force_cpu: bool = False) -> tuple[str, str]:
    if force_cpu:
        return "cpu", "int8"
    _enable_cuda_dlls()
    if _missing_cuda_libraries():
        return "cpu", "int8"
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0 and ctranslate2.get_supported_compute_types("cuda"):
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def _patch_pyav_open() -> None:
    """faster-whisper 會把 metadata_errors 傳進 av.open；PyAV 19 不收這個參數。"""
    try:
        import av
    except Exception:
        return
    if getattr(av.open, "_yt_metadata_compat", False):
        return
    original = av.open

    def open_compat(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except TypeError as exc:
            if "metadata_errors" not in kwargs or "metadata_errors" not in str(exc):
                raise
            kwargs.pop("metadata_errors", None)
            return original(*args, **kwargs)

    open_compat._yt_metadata_compat = True
    av.open = open_compat


def _missing_cuda_libraries() -> list[str]:
    import ctypes
    import sys

    if sys.platform != "win32":
        return []
    missing = []
    for name in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"):
        try:
            ctypes.WinDLL(name)
        except OSError:
            missing.append(name)
    return missing


def _probe_pip_command(cmd: list[str]) -> bool:
    """實際執行 `--version`，排除 Windows 內建的 Microsoft Store 假捷徑（結束代碼 9009）。"""
    try:
        proc = subprocess.run(
            [*cmd, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and "pip " in (proc.stdout or "").lower()


def _iter_path_executables(name: str) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = Path(folder.strip('"')) / name
        key = str(candidate).lower()
        if key in seen or not candidate.is_file():
            continue
        seen.add(key)
        found.append(candidate)
    return found


def _pip_command() -> list[str]:
    import sys

    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "pip"]

    self_exe = Path(sys.executable).resolve()
    major, minor = sys.version_info[:2]
    candidates: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def add(cmd: list[str]) -> None:
        try:
            if Path(cmd[0]).resolve() == self_exe:
                return
        except OSError:
            pass
        key = tuple(part.lower() for part in cmd)
        if key not in seen:
            seen.add(key)
            candidates.append(cmd)

    # 優先找與打包版同次版本的 Python，避免 C 擴充套件（.pyd）版本不合
    for py_exe in _iter_path_executables("py.exe"):
        add([str(py_exe), f"-{major}.{minor}", "-m", "pip"])

    local_roots = [
        Path(base) / sub
        for base, sub in (
            (os.environ.get("LOCALAPPDATA", ""), Path("Programs") / "Python"),
            (os.environ.get("ProgramFiles", ""), Path(".")),
        )
        if base
    ]
    preferred_dir = f"Python{major}{minor}"
    for root in local_roots:
        exact = root / preferred_dir / "python.exe"
        if exact.is_file():
            add([str(exact), "-m", "pip"])

    for py_exe in _iter_path_executables("py.exe"):
        add([str(py_exe), "-3", "-m", "pip"])

    for exe_name in ("python.exe", "python3.exe"):
        for py_exe in _iter_path_executables(exe_name):
            add([str(py_exe), "-m", "pip"])

    for root in local_roots:
        if not root.is_dir():
            continue
        for folder in sorted(root.glob("Python3*"), reverse=True):
            exe = folder / "python.exe"
            if exe.is_file():
                add([str(exe), "-m", "pip"])

    for cmd in candidates:
        if _probe_pip_command(cmd):
            return cmd

    raise RuntimeError(
        f"找不到可用的 Python（Windows 內建的 Microsoft Store 假捷徑無法使用）。\n"
        f"請先從 python.org 安裝 Python {major}.{minor}（安裝時勾選 Add python.exe to PATH），重開程式後再試。"
    )


def _parse_release_version(text: str) -> tuple[int, ...] | None:
    """只接受純數字正式版號（例如 12.9.2.10），略過 pre-release。"""
    raw = (text or "").strip()
    if not raw:
        return None
    parts: list[int] = []
    for piece in raw.split("."):
        if not piece.isdigit():
            return None
        parts.append(int(piece))
    return tuple(parts)


def _version_ge(found: tuple[int, ...], minimum: tuple[int, ...]) -> bool:
    width = max(len(found), len(minimum))
    return found + (0,) * (width - len(found)) >= minimum + (0,) * (width - len(minimum))


def _resolve_pypi_wheel(package: str, minimum: tuple[int, ...]) -> tuple[str, str, str, int, str]:
    """從 PyPI 挑選符合最低版本需求的最新 Windows 64-bit wheel。"""
    import requests

    url = f"https://pypi.org/pypi/{package}/json"
    try:
        resp = requests.get(url, timeout=(15, 30), headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(f"無法連線到 PyPI 查詢 {package}：{exc}") from exc

    releases = data.get("releases") or {}
    best: tuple[tuple[int, ...], str, dict] | None = None
    for ver_str, files in releases.items():
        ver_tuple = _parse_release_version(ver_str)
        if ver_tuple is None or not _version_ge(ver_tuple, minimum):
            continue
        for item in files or ():
            if item.get("yanked"):
                continue
            if item.get("packagetype") != "bdist_wheel":
                continue
            filename = str(item.get("filename") or "")
            if not filename.lower().endswith("win_amd64.whl"):
                continue
            if best is None or ver_tuple > best[0]:
                best = (ver_tuple, ver_str, item)
            break

    if best is None:
        min_text = ".".join(str(part) for part in minimum)
        raise RuntimeError(f"在 PyPI 找不到 {package} >= {min_text} 的 Windows 程式庫。")

    _, ver_str, item = best
    filename = str(item["filename"])
    dl_url = str(item["url"])
    size = int(item.get("size") or 0)
    sha256 = str((item.get("digests") or {}).get("sha256") or "").lower()
    return ver_str, filename, dl_url, size, sha256


def _extract_wheel(wheel_path: Path, target: Path, stop_event: threading.Event | None = None) -> None:
    import shutil
    import zipfile

    target_root = target.resolve()
    with zipfile.ZipFile(wheel_path, "r") as zf:
        for info in zf.infolist():
            _check_stop(stop_event)
            if info.is_dir():
                continue
            dest = (target_root / info.filename).resolve()
            try:
                dest.relative_to(target_root)
            except ValueError as exc:
                raise RuntimeError(f"套件檔案路徑異常：{info.filename}") from exc
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info, "r") as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
            except PermissionError:
                # 若該 DLL 剛好已被載入且檔案存在，沿用既有檔案
                if not dest.exists():
                    raise


def _download_and_install_wheel(
    package: str,
    minimum: tuple[int, ...],
    target: Path,
    on_progress,
    stop_event: threading.Event | None = None,
) -> None:
    import hashlib
    import requests

    _check_stop(stop_event)
    _emit(on_progress, f"正在查詢 {package} ...")
    ver_str, filename, dl_url, expected_size, expected_sha256 = _resolve_pypi_wheel(package, minimum)
    size_mb = expected_size / (1024 * 1024) if expected_size > 0 else 0.0
    if size_mb > 0:
        _emit(on_progress, f"開始下載 {package} {ver_str}（約 {size_mb:.0f} MB）...")
    else:
        _emit(on_progress, f"開始下載 {package} {ver_str}...")

    target.mkdir(parents=True, exist_ok=True)
    part = target / f".{filename}.part"
    hasher = hashlib.sha256()
    downloaded = 0
    last_report = 0.0
    try:
        with requests.get(dl_url, stream=True, timeout=(15, 60)) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or expected_size or 0)
            with open(part, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    _check_stop(stop_event)
                    if not chunk:
                        continue
                    handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if now - last_report >= 1.0:
                        last_report = now
                        done_mb = downloaded / (1024 * 1024)
                        if total > 0:
                            total_mb = total / (1024 * 1024)
                            pct = min(100, int(downloaded * 100 / total))
                            _emit(on_progress, f"下載 {package}：{done_mb:.0f} / {total_mb:.0f} MB（{pct}%）", False)
                        else:
                            _emit(on_progress, f"下載 {package}：{done_mb:.0f} MB", False)

        _check_stop(stop_event)
        if expected_sha256 and hasher.hexdigest().lower() != expected_sha256:
            raise RuntimeError(f"{filename} 檔案驗證失敗，下載可能不完整，請重試。")

        _emit(on_progress, f"正在解壓縮 {package} {ver_str} ...")
        _extract_wheel(part, target, stop_event)
        _emit(on_progress, f"已完成 {package} {ver_str}。")
    except JobStopped:
        raise
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"下載或安裝 {package} 失敗：{exc}") from exc
    finally:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass


def _cuda_wheel_specs() -> list[tuple[str, tuple[int, ...]]]:
    missing = set(_missing_cuda_libraries())
    specs: list[tuple[str, tuple[int, ...]]] = []
    need_cublas = not missing or "cublas64_12.dll" in missing or "cublasLt64_12.dll" in missing
    need_cudnn = not missing or "cudnn64_9.dll" in missing
    if need_cublas:
        specs.append(("nvidia-cublas-cu12", (12, 4)))
        specs.append(("nvidia-cuda-nvrtc-cu12", (12, 0)))
    if need_cudnn:
        specs.append(("nvidia-cudnn-cu12", (9, 1)))
    return specs


def _install_cuda_wheels(target: Path, on_progress, stop_event: threading.Event | None = None) -> None:
    """打包版專用：直接從 PyPI 下載 CUDA DLL wheel 解壓到 py_packages，免安裝 Python。"""
    specs = _cuda_wheel_specs()
    names = "、".join(pkg for pkg, _ in specs)
    _emit(on_progress, f"直接下載顯示卡程式庫（免安裝 Python）：{names}")
    for package, minimum in specs:
        _download_and_install_wheel(package, minimum, target, on_progress, stop_event)
    _activate_local_packages()
    _enable_cuda_dlls()


def ensure_runtime() -> int:
    """啟動器使用。缺套件或顯示卡程式庫時直接安裝，成功回傳 0。"""

    def log(message: str, to_log: bool = True):
        print(message, flush=True)

    try:
        for _ in range(2):
            ready = check_whisper_environment()
            for line in ready.lines:
                print(line, flush=True)
            if ready.ok:
                print("環境已就緒。", flush=True)
                return 0
            if not ready.requirement:
                if ready.fix:
                    print(ready.fix, flush=True)
                return 1
            print(f"需要安裝 {ready.requirement}", flush=True)
            install_requirements(ready.requirement, log)
        ready = check_whisper_environment()
        for line in ready.lines:
            print(line, flush=True)
        if ready.ok:
            print("環境已就緒。", flush=True)
            return 0
        if ready.fix:
            print(ready.fix, flush=True)
        return 1
    except Exception as exc:
        print(f"安裝失敗：{exc}", flush=True)
        return 1


def _run_pip(arguments: list[str], on_progress, stop_event: threading.Event | None = None) -> None:
    _check_stop(stop_event)
    cmd = _pip_command() + ["install", "--disable-pip-version-check", *arguments]
    target = local_packages_dir()
    if target is not None:
        target.mkdir(parents=True, exist_ok=True)
        insert_at = cmd.index("install") + 1
        cmd[insert_at:insert_at] = ["--target", str(target)]
    _emit(on_progress, "開始安裝：" + " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    keep = ("collecting", "downloading", "installing", "successfully", "error", "requirement already")
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            _check_stop(stop_event)
            text = line.strip()
            if not text:
                continue
            _emit(on_progress, text, text.lower().startswith(keep) or "error" in text.lower())
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    if stop_event is not None and stop_event.is_set():
        raise JobStopped("已停止")
    if code != 0:
        raise RuntimeError(f"安裝沒有完成（結束代碼 {code}）。請看上面的訊息。")
    _activate_local_packages()
    _enable_cuda_dlls()
    _enable_torch_dlls()


def _install_transcribe_torch(on_progress, stop_event: threading.Event | None = None) -> None:
    """Windows 上 PyPI 的 PyTorch 是 CPU 版。有 NVIDIA 顯示卡時改從 CUDA 12.8 的套件庫安裝。"""
    if _has_nvidia_gpu():
        _emit(on_progress, "偵測到 NVIDIA 顯示卡，安裝可使用顯示卡的 PyTorch。檔案約數 GB。")
        try:
            _run_pip(
                ["--upgrade", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cu128"],
                on_progress,
                stop_event,
            )
            return
        except RuntimeError as exc:
            _emit(on_progress, f"顯示卡版 PyTorch 沒裝成，改裝 CPU 版。辨識會慢很多。（{exc}）")
    else:
        _emit(on_progress, "沒有偵測到 NVIDIA 顯示卡，安裝 CPU 版 PyTorch。")
    _run_pip(["torch", "torchaudio"], on_progress, stop_event)


def install_requirements(filename: str, on_progress, stop_event: threading.Event | None = None) -> None:
    """安裝 requirements.txt、requirements-gpu.txt 或 requirements-transcribe.txt。打包後的程式會裝到執行檔旁邊的 py_packages。"""
    import sys

    if filename not in {"requirements.txt", "requirements-gpu.txt", "requirements-transcribe.txt"}:
        raise RuntimeError(f"無法安裝這個檔案：{filename}")
    target = local_packages_dir()
    if filename == "requirements-gpu.txt" and target is not None and sys.platform == "win32":
        _install_cuda_wheels(target, on_progress, stop_event)
        _emit(on_progress, "安裝完成。")
        return
    req = resource_path(filename)
    if not req.is_file():
        raise RuntimeError(f"找不到 {filename}")
    _run_pip(["-r", str(req)], on_progress, stop_event)
    if filename == "requirements-transcribe.txt":
        _install_transcribe_torch(on_progress, stop_event)
    _emit(on_progress, "安裝完成。")


def check_whisper_environment() -> EnvReport:
    """辨識開始前確認套件、聲音解碼和顯示卡程式庫。不下載模型。"""
    _activate_local_packages()
    lines: list[str] = []
    missing_packages: list[str] = []
    for module, pip_name in (
        ("faster_whisper", "faster-whisper"),
        ("ctranslate2", "ctranslate2"),
        ("av", "av"),
        ("imageio_ffmpeg", "imageio-ffmpeg"),
    ):
        try:
            __import__(module)
        except ImportError:
            missing_packages.append(pip_name)
    if missing_packages:
        names = "、".join(missing_packages)
        return EnvReport(
            False,
            [f"缺少套件：{names}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    _patch_pyav_open()
    import av

    try:
        av.open("__yt_env_check_missing__.wav", mode="r", metadata_errors="ignore")
    except TypeError as exc:
        if "metadata_errors" in str(exc):
            return EnvReport(
                False,
                ["PyAV 無法開啟聲音檔。"],
                "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -U faster-whisper av",
                "requirements.txt",
            )
    except Exception:
        pass
    lines.append("聲音解碼：可用")

    try:
        ffmpeg_exe()
        lines.append("ffmpeg：可用")
    except Exception as exc:
        return EnvReport(
            False,
            lines + [f"找不到 ffmpeg：{exc}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    import ctranslate2

    _enable_cuda_dlls()
    try:
        gpu_count = int(ctranslate2.get_cuda_device_count() or 0)
    except Exception as exc:
        gpu_count = 0
        lines.append(f"無法確認顯示卡（{exc}），辨識會改用 CPU。")

    if gpu_count <= 0:
        lines.append("沒有 NVIDIA 顯示卡，辨識會使用 CPU，長影片會慢很多。")
        lines.append("環境檢查通過。第一次辨識才會下載你選的模型。")
        return EnvReport(True, lines)

    lines.append(f"NVIDIA 顯示卡：{gpu_count} 張")
    missing_dll = _missing_cuda_libraries()
    if missing_dll:
        names = "、".join(missing_dll)
        lines.append(f"顯示卡程式庫缺少：{names}")
        return EnvReport(
            False,
            lines,
            "這台電腦有 NVIDIA 顯示卡，但 CUDA 程式庫還沒裝好，辨識一開始就會失敗。\n"
            "開始轉字幕時可以選擇現在安裝。顯示卡程式庫約 1GB，需要一些時間。",
            "requirements-gpu.txt",
            can_fallback_cpu=True,
        )
    try:
        kinds = ctranslate2.get_supported_compute_types("cuda")
        lines.append("顯示卡計算：" + "、".join(sorted(kinds)))
    except Exception as exc:
        lines.append(f"顯示卡無法使用：{exc}")
        return EnvReport(
            False,
            lines,
            "開始轉字幕時可以選擇現在安裝顯示卡程式庫。",
            "requirements-gpu.txt",
            can_fallback_cpu=True,
        )
    lines.append("環境檢查通過。第一次辨識才會下載你選的模型。")
    return EnvReport(True, lines)


def _package_version(name: str) -> tuple[int, ...]:
    from importlib.metadata import PackageNotFoundError, version

    try:
        raw = version(name)
    except PackageNotFoundError:
        return ()
    parts: list[int] = []
    for piece in raw.split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _version_at_least(name: str, minimum: tuple[int, ...]) -> bool:
    found = _package_version(name)
    if not found:
        return False
    width = max(len(found), len(minimum))
    padded = found + (0,) * (width - len(found))
    needed = minimum + (0,) * (width - len(minimum))
    return padded >= needed


def _has_nvidia_gpu() -> bool:
    try:
        import ctranslate2

        if int(ctranslate2.get_cuda_device_count() or 0) > 0:
            return True
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["nvidia-smi", "-L"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and "GPU" in (proc.stdout or "")


_TRANSCRIBE_FIX = (
    "Transcribe 2 需要 PyTorch、torchaudio，以及 transformers 5.27.0 以上。\n"
    "開始轉字幕時可以選擇現在安裝。有 NVIDIA 顯示卡時會安裝顯示卡版 PyTorch，檔案約數 GB。"
)


def check_transcribe_environment() -> EnvReport:
    """Transcribe 2 開始前確認 PyTorch 與 transformers。不下載模型。"""
    _activate_local_packages()
    _enable_torch_dlls()
    missing: list[str] = []
    for module, pip_name in (
        ("torch", "torch"),
        ("torchaudio", "torchaudio"),
        ("transformers", "transformers"),
        ("imageio_ffmpeg", "imageio-ffmpeg"),
    ):
        try:
            __import__(module)
        except (ImportError, OSError):
            missing.append(pip_name)
    if missing:
        return EnvReport(
            False,
            [f"缺少套件：{'、'.join(missing)}"],
            _TRANSCRIBE_FIX,
            "requirements-transcribe.txt",
        )
    if not _version_at_least("transformers", (5, 27)):
        found = ".".join(str(part) for part in _package_version("transformers")) or "未知"
        return EnvReport(
            False,
            [f"transformers 版本為 {found}，Transcribe 2 需要 5.27.0 以上。"],
            _TRANSCRIBE_FIX,
            "requirements-transcribe.txt",
        )

    lines: list[str] = []
    try:
        ffmpeg_exe()
        lines.append("ffmpeg：可用")
    except Exception as exc:
        return EnvReport(
            False,
            [f"找不到 ffmpeg：{exc}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    import torch

    if torch.cuda.is_available():
        try:
            gpu_name = torch.cuda.get_device_name(0)
        except Exception:
            gpu_name = ""
        lines.append("PyTorch 顯示卡：" + (gpu_name or "可用"))
    else:
        lines.append("PyTorch 會使用 CPU。長影片會慢很多，可優先選 Transcribe 2 Nano。")
        if _has_nvidia_gpu():
            lines.append("這台電腦有 NVIDIA 顯示卡，但目前的 PyTorch 用不到它。")
    lines.append("環境檢查通過。第一次辨識才會下載你選的 Transcribe 2 模型。")
    return EnvReport(True, lines)


def check_speech_environment(model_size: str) -> EnvReport:
    if is_cohere_transcribe(model_size):
        return check_transcribe_environment()
    return check_whisper_environment()
