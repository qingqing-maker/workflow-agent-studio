import argparse
import ctypes
import os
import sys
from ctypes import wintypes
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile


DEFAULT_MODEL = "doubao-seed-2-1-pro-260915"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class ModelConfigError(RuntimeError):
    pass


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def credential_path():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise ModelConfigError("本地密钥保存需要 Windows。可通过 ARK_API_KEY 环境变量提供密钥。")
    return Path(os.environ["LOCALAPPDATA"]) / "WorkflowAgentStudio" / "ark-key.dpapi"


def protect_data(data, *, decrypt=False):
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    operation.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    operation.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DataBlob()
    if not operation(ctypes.byref(source), None, None, None, None,
                     CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(output.data)


def save_key(key):
    key = key.strip()
    if not key:
        raise ModelConfigError("API Key 不能为空")
    path = credential_path()
    try:
        encrypted = protect_data(key.encode("utf-8"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            file.write(encrypted)
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    except OSError:
        raise ModelConfigError("无法保存方舟密钥，请检查 Windows 用户目录的访问权限") from None


def load_model_config():
    model = os.environ.get("ARK_MODEL", "").strip() or DEFAULT_MODEL
    key = os.environ.get("ARK_API_KEY", "").strip()
    if key:
        return model, key

    path = credential_path()
    try:
        key = protect_data(path.read_bytes(), decrypt=True).decode("utf-8").strip()
    except FileNotFoundError:
        raise ModelConfigError("尚未保存方舟密钥，请先运行 model_config.py setup") from None
    except (OSError, UnicodeError):
        raise ModelConfigError("无法读取已保存的方舟密钥，请运行 model_config.py setup 重新保存") from None
    if not key:
        raise ModelConfigError("已保存的方舟密钥为空，请运行 model_config.py setup")
    return model, key


def main():
    parser = argparse.ArgumentParser(description="一次性配置当前用户的火山方舟密钥")
    parser.add_argument("command", choices=("setup", "status"))
    args = parser.parse_args()
    try:
        if args.command == "setup":
            if not sys.stdin.isatty():
                raise ModelConfigError("请在交互式终端运行 setup，以隐藏方式输入密钥")
            save_key(getpass("请输入方舟 API Key（输入时隐藏）："))
            print(f"密钥已保存。默认模型：{DEFAULT_MODEL}")
        else:
            model, _ = load_model_config()
            print(f"模型配置可用：{model}")
    except (ModelConfigError, EOFError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
