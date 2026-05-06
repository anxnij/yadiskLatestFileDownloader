import json
import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs, unquote

import requests
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import truststore
truststore.inject_into_ssl()
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"

def load_config() -> Dict[str, Any]:
    default_config = {
        "API_BASE": "https://cloud-api.yandex.net/v1/disk"
    }

    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_config = json.load(f)
            default_config.update(user_config)
        except Exception:
            pass

    return default_config


CONFIG = load_config()

APP_NAME = "Yandex Disk Fresh Downloader"
TASK_NAME = "YandexDiskFreshDownloaderDaily"
SETTINGS_FILE = "settings.json"
API_BASE = CONFIG["API_BASE"]
TIMEOUT = 60
CHUNK_SIZE = 1024 * 1024


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def settings_path() -> str:
    return os.path.join(app_dir(), SETTINGS_FILE)


def load_settings() -> Dict[str, str]:
    path = settings_path()
    if not os.path.exists(path):
        return {
            "disk_link": "",
            "save_dir": "",
            "token": "",
            "run_time": "09:00",
            "output_name": "",
        }
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "disk_link": str(data.get("disk_link", "")),
            "save_dir": str(data.get("save_dir", "")),
            "token": str(data.get("token", "")),
            "run_time": str(data.get("run_time", "09:00")),
            "output_name": str(data.get("output_name", "")),
        }
    except Exception:
        return {
            "disk_link": "",
            "save_dir": "",
            "token": "",
            "run_time": "09:00",
            "output_name": "",
        }


def save_settings(data: Dict[str, str]) -> None:
    with open(settings_path(), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def build_headers(token: str) -> Dict[str, str]:
    headers = {"Accept": "application/json"}
    if token.strip():
        headers["Authorization"] = f"OAuth {token.strip()}"
    return headers


class YandexDiskError(Exception):
    pass


def request_json(method: str, url: str, token: str = "", **kwargs) -> Dict[str, Any]:
    headers = build_headers(token)
    extra_headers = kwargs.pop("headers", {})
    headers.update(extra_headers)

    response = requests.request(method, url, headers=headers, timeout=TIMEOUT, **kwargs)
    if response.status_code >= 400:
        text = response.text.strip()
        raise YandexDiskError(f"HTTP {response.status_code}: {text}")
    try:
        return response.json()
    except Exception as e:
        raise YandexDiskError(f"Не удалось прочитать ответ API как JSON: {e}")



def extract_public_key(link: str) -> str:
    link = link.strip()
    if not link:
        raise YandexDiskError("Не указана ссылка на Яндекс Диск.")

    if link.startswith("http://") or link.startswith("https://"):
        parsed = urlparse(link)
        qs = parse_qs(parsed.query)
        if "public_key" in qs and qs["public_key"]:
            return unquote(qs["public_key"][0])
        return link

    return link



def list_public_files(public_key: str, token: str = "") -> List[Dict[str, Any]]:
    url = f"{API_BASE}/public/resources"
    offset = 0
    limit = 200
    collected: List[Dict[str, Any]] = []

    while True:
        params = {
            "public_key": public_key,
            "limit": limit,
            "offset": offset,
            "sort": "modified",
            "preview_size": "M",
        }
        data = request_json("GET", url, token=token, params=params)
        embedded = data.get("_embedded", {}) or {}
        items = embedded.get("items", []) or []

        if not items:
            break

        for item in items:
            if item.get("type") == "file":
                collected.append(item)

        if len(items) < limit:
            break
        offset += limit

    return collected



def get_public_download_href(public_key: str, file_path: str, token: str = "") -> str:
    url = f"{API_BASE}/public/resources/download"
    params = {
        "public_key": public_key,
        "path": file_path,
    }
    data = request_json("GET", url, token=token, params=params)
    href = data.get("href")
    if not href:
        raise YandexDiskError("API не вернул ссылку на скачивание файла.")
    return href



def parse_modified(item: Dict[str, Any]) -> datetime:
    value = str(item.get("modified", "")).strip()
    if not value:
        return datetime.min

    value = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return datetime.min



def choose_latest_file(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not items:
        raise YandexDiskError("В указанной папке нет файлов.")

    latest = max(
        items,
        key=lambda x: (
            parse_modified(x),
            str(x.get("name", "")).lower(),
        ),
    )
    return latest



def safe_filename(name: str) -> str:
    bad = '<>:"/\\|?*'
    result = "".join("_" if c in bad else c for c in name).strip()
    return result or "downloaded_file"



def ensure_dir(path: str) -> None:
    if not path.strip():
        raise YandexDiskError("Не указана папка для сохранения.")
    Path(path).mkdir(parents=True, exist_ok=True)



def download_stream(url: str, output_path: str) -> None:
    tmp_path = output_path + ".part"
    with requests.get(url, stream=True, timeout=TIMEOUT) as response:
        if response.status_code >= 400:
            raise YandexDiskError(f"Ошибка скачивания: HTTP {response.status_code}")
        with open(tmp_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if chunk:
                    f.write(chunk)

    if os.path.exists(output_path):
        os.remove(output_path)
    os.replace(tmp_path, output_path)



def build_output_filename(source_name: str, custom_name: str = "") -> str:
    source_name = safe_filename(source_name)
    custom_name = safe_filename(custom_name)

    if not custom_name.strip():
        return source_name

    source_suffix = Path(source_name).suffix
    custom_suffix = Path(custom_name).suffix

    if custom_suffix:
        return custom_name
    if source_suffix:
        return f"{custom_name}{source_suffix}"
    return custom_name



def download_latest_file(disk_link: str, save_dir: str, token: str = "", output_name: str = "") -> Tuple[str, str, str]:
    ensure_dir(save_dir)
    public_key = extract_public_key(disk_link)

    items = list_public_files(public_key, token=token)
    latest = choose_latest_file(items)

    source_file_name = safe_filename(str(latest.get("name", "downloaded_file")))
    file_name = build_output_filename(source_file_name, output_name)
    modified = str(latest.get("modified", ""))
    file_path = str(latest.get("path", ""))
    if not file_path:
        raise YandexDiskError("У выбранного файла отсутствует путь path в ответе API.")

    href = get_public_download_href(public_key, file_path, token=token)
    output_path = os.path.join(save_dir, file_name)
    download_stream(href, output_path)

    return file_name, modified, output_path

def validate_time_str(value: str) -> str:
    value = value.strip()
    try:
        dt = datetime.strptime(value, "%H:%M")
        return dt.strftime("%H:%M")
    except Exception:
        raise YandexDiskError("Время должно быть в формате ЧЧ:ММ, например 09:30")



def build_scheduler_command() -> List[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-silent"]

    pythonw = sys.executable
    if pythonw.lower().endswith("python.exe"):
        maybe_pythonw = pythonw[:-10] + "pythonw.exe"
        if os.path.exists(maybe_pythonw):
            pythonw = maybe_pythonw

    script_path = os.path.abspath(sys.argv[0])
    return [pythonw, script_path, "--run-silent"]



def install_scheduler(run_time: str) -> None:
    run_time = validate_time_str(run_time)
    command_parts = build_scheduler_command()
    tr_value = " ".join(f'"{part}"' for part in command_parts)

    cmd = [
        "schtasks",
        "/Create",
        "/F",
        "/SC",
        "DAILY",
        "/TN",
        TASK_NAME,
        "/TR",
        tr_value,
        "/ST",
        run_time,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True, shell=False)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise YandexDiskError(f"Не удалось создать задачу в планировщике. {err}")


def run_silent_job() -> int:
    try:
        data = load_settings()
        disk_link = data.get("disk_link", "").strip()
        save_dir = data.get("save_dir", "").strip()
        token = data.get("token", "").strip()

        if not disk_link or not save_dir:
            return 1

        download_latest_file(disk_link, save_dir, token, data.get("output_name", ""))
        return 0
    except Exception:
        return 1


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        self.geometry("760x430")
        self.resizable(False, False)

        data = load_settings()

        self.var_link = tk.StringVar(value=data.get("disk_link", ""))
        self.var_save_dir = tk.StringVar(value=data.get("save_dir", ""))
        self.var_token = tk.StringVar(value=data.get("token", ""))
        self.var_time = tk.StringVar(value=data.get("run_time", "09:00"))
        self.var_output_name = tk.StringVar(value=data.get("output_name", ""))
        self.var_status = tk.StringVar(value="Готово")

        self._build_ui()

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 8}

        frm = ttk.Frame(self)
        frm.pack(fill="both", expand=True, padx=14, pady=14)

        ttk.Label(frm, text="Ссылка на папку Яндекс Диска:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.var_link, width=82).grid(row=1, column=0, columnspan=2, sticky="we", **pad)

        ttk.Label(frm, text="Токен OAuth (если нужен доступ):").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.var_token, width=82, show="*").grid(row=3, column=0, columnspan=2, sticky="we", **pad)

        ttk.Label(frm, text="Папка для сохранения:").grid(row=4, column=0, sticky="w", **pad)
        path_frame = ttk.Frame(frm)
        path_frame.grid(row=5, column=0, columnspan=2, sticky="we", **pad)
        path_frame.columnconfigure(0, weight=1)
        ttk.Entry(path_frame, textvariable=self.var_save_dir, width=68).grid(row=0, column=0, sticky="we")
        ttk.Button(path_frame, text="Выбрать", command=self.choose_folder).grid(row=0, column=1, padx=(8, 0))

        ttk.Label(frm, text="Имя выходного файла (необязательно):").grid(row=6, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.var_output_name, width=82).grid(row=7, column=0, columnspan=2, sticky="we", **pad)

        ttk.Label(frm, text="Время ежедневного запуска (ЧЧ:ММ):").grid(row=8, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.var_time, width=20).grid(row=9, column=0, sticky="w", **pad)

        btns = ttk.Frame(frm)
        btns.grid(row=10, column=0, columnspan=2, sticky="we", pady=(16, 8), padx=12)
        ttk.Button(btns, text="Сохранить настройки", command=self.on_save).pack(side="left", padx=(0, 10))
        ttk.Button(btns, text="Обновить сейчас", command=self.on_update_now).pack(side="left", padx=(0, 10))
        ttk.Button(btns, text="Установить автозапуск", command=self.on_install_autorun).pack(side="left")

        status_frame = ttk.LabelFrame(frm, text="Статус")
        status_frame.grid(row=11, column=0, columnspan=2, sticky="we", padx=12, pady=(8, 0))
        ttk.Label(status_frame, textvariable=self.var_status, wraplength=690, justify="left").pack(anchor="w", padx=10, pady=10)

        frm.columnconfigure(0, weight=1)

    def choose_folder(self) -> None:
        path = filedialog.askdirectory(title="Выберите папку для сохранения")
        if path:
            self.var_save_dir.set(path)

    def current_settings(self) -> Dict[str, str]:
        return {
            "disk_link": self.var_link.get().strip(),
            "save_dir": self.var_save_dir.get().strip(),
            "token": self.var_token.get().strip(),
            "run_time": self.var_time.get().strip(),
            "output_name": self.var_output_name.get().strip(),
        }

    def validate_inputs(self) -> Dict[str, str]:
        data = self.current_settings()
        if not data["disk_link"]:
            raise YandexDiskError("Укажите ссылку на папку Яндекс Диска.")
        if not data["save_dir"]:
            raise YandexDiskError("Укажите папку для сохранения.")
        data["run_time"] = validate_time_str(data["run_time"])
        return data

    def on_save(self) -> None:
        try:
            data = self.validate_inputs()
            save_settings(data)
            self.var_time.set(data["run_time"])
            self.var_status.set("Настройки сохранены.")
            messagebox.showinfo(APP_NAME, "Настройки сохранены.")
        except Exception as e:
            self.var_status.set(str(e))
            messagebox.showerror(APP_NAME, str(e))

    def on_update_now(self) -> None:
        try:
            data = self.validate_inputs()
            save_settings(data)
            self.var_status.set("Идет скачивание самого свежего файла...")
            self.update_idletasks()

            file_name, modified, output_path = download_latest_file(
                data["disk_link"],
                data["save_dir"],
                data["token"],
                data.get("output_name", ""),
            )

            msg = (
                f"Готово. Скачан самый свежий файл:\n"
                f"Имя: {file_name}\n"
                f"Дата изменения: {modified}\n"
                f"Сохранен в: {output_path}"
            )
            self.var_status.set(msg)
            messagebox.showinfo(APP_NAME, msg)
        except Exception as e:
            self.var_status.set(str(e))
            messagebox.showerror(APP_NAME, str(e))

    def on_install_autorun(self) -> None:
        try:
            data = self.validate_inputs()
            save_settings(data)
            install_scheduler(data["run_time"])
            self.var_status.set(
                f"Автозапуск установлен. Каждый день в {data['run_time']} будет выполняться фоновое обновление."
            )
            messagebox.showinfo(
                APP_NAME,
                f"Автозапуск установлен на {data['run_time']}.\nПрограмма будет запускаться в фоне через Планировщик задач.",
            )
        except Exception as e:
            self.var_status.set(str(e))
            messagebox.showerror(APP_NAME, str(e))


if __name__ == "__main__":
    if "--run-silent" in sys.argv:
        raise SystemExit(run_silent_job())

    app = App()
    app.mainloop()
